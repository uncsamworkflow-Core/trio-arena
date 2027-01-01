"""The money engine. Every amount is an exact Decimal, every change is one event, nothing is stored twice.

One account per strategy. An account is only ever changed by apply(event), so replaying the stored events rebuilds it.

  price result   what the trade earned between mid prices: sum of side x qty x (mid out - mid in)
  slippage       what we lost against the mid price, at every fill
  fees           qty x price x fee rate, at every fill
  funding        - side x qty x mark price x funding rate, at every funding time while the position is open
  NET RESULT     price result - slippage - fees + funding                    (exact, checked on every trade)

  wallet         start + realised results - fees + funding
  equity         wallet + unrealised result at the mark price (perpetuals) or last price (spot)
  margin used    sum of qty x entry price / leverage                          (isolated margin)
  free margin    wallet - margin used
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal as D, ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, getcontext

getcontext().prec = 40
ZERO = D(0)
CENT8 = D("0.00000001")


def d(x) -> D:
    return x if isinstance(x, D) else D(float.__repr__(x) if isinstance(x, float) else str(x))


def q8(x: D) -> D:
    return x.quantize(CENT8, rounding=ROUND_HALF_EVEN)


def step_down(x, step) -> D:
    """Quantity rounded DOWN to the exchange step, so an order never exceeds its budget."""
    x, s = d(x), d(step)
    return x if s <= 0 else (x / s).to_integral_value(ROUND_DOWN) * s


def tick_round(x, tick, up=None) -> D:
    x, t = d(x), d(tick)
    if t <= 0:
        return x
    mode = ROUND_HALF_EVEN if up is None else ROUND_UP if up else ROUND_DOWN
    return (x / t).to_integral_value(mode) * t


def liquidation_price(side: int, qty, entry, margin, mmr) -> D | None:
    """Binance's formula for one isolated USD-M position (maintenance amount 0 = first tier):
    (margin - side x qty x entry) / (qty x mmr - side x qty). None when no price can liquidate it."""
    qty, entry, margin, mmr = d(qty), d(entry), d(margin), d(mmr)
    p = (margin - side * qty * entry) / (qty * mmr - side * qty)
    return p if p > 0 else None


@dataclass
class Unit:
    """One entry of a position. A position can hold several (parts, pyramids, grid lots), each with its own stop."""
    tag: str
    qty: D
    price: D
    mid: D
    stop: D | None = None
    target: D | None = None
    target_type: str = "market"        # market = taker when touched, limit = maker when traded through
    opened: int = 0
    lev: D = D(1)
    stop_why: str = ""                 # the reason of the last stop move ("" = still the first stop)

    @property
    def margin(self) -> D:
        return self.qty * self.price / self.lev


@dataclass
class Position:
    symbol: str
    side: int
    trade: str
    opened: int
    units: list = field(default_factory=list)
    ladder: dict | None = None
    meta: dict = field(default_factory=dict)
    mmr: D = D("0.025")
    perp: bool = True
    funded: int = 0                    # time of the last funding settlement booked

    @property
    def qty(self) -> D:
        return sum((u.qty for u in self.units), ZERO)

    @property
    def entry(self) -> D:
        return sum((u.qty * u.price for u in self.units), ZERO) / self.qty

    @property
    def margin(self) -> D:
        return sum((u.margin for u in self.units), ZERO)

    def pnl(self, price) -> D:
        return sum((self.side * u.qty * (d(price) - u.price) for u in self.units), ZERO)

    def liq(self) -> D | None:
        if not self.perp:
            return None
        return liquidation_price(self.side, self.qty, self.entry, self.margin, self.mmr)

    def open_risk(self) -> D | None:
        """What is lost, before costs, if every stop fills at its price. None when a unit has no stop."""
        if any(u.stop is None for u in self.units):
            return None
        return sum((max(ZERO, self.side * u.qty * (u.price - u.stop)) for u in self.units), ZERO)


PARTS = ("price", "slippage", "fees", "funding")


def empty_parts() -> dict:
    return {k: ZERO for k in PARTS}


def net(p: dict) -> D:
    return p["price"] - p["slippage"] - p["fees"] + p["funding"]


class Account:
    """State built only from events. kinds that change money: start, open, close, funding."""

    def __init__(self, aid: str):
        self.id, self.start, self.wallet = aid, ZERO, ZERO
        self.pos: dict[str, Position] = {}
        self.parts = empty_parts()                 # realised, whole account
        self.trades: dict[str, dict] = {}          # running totals per trade id
        self.traded = ZERO                         # total notional traded

    # ------------------------------------------------------------------ events
    def apply(self, kind: str, e: dict):
        f = getattr(self, "_" + kind, None)
        if f:
            f(e)

    def _start(self, e):
        self.start = self.wallet = d(e["amount"])

    def _t(self, e) -> dict:
        return self.trades[e["trade"]]

    def _open(self, e):
        s, qty, px, mid, fee = int(e["side"]), d(e["qty"]), d(e["price"]), d(e["mid"]), d(e["fee"])
        p = self.pos.get(e["symbol"])
        if p is None:
            p = self.pos[e["symbol"]] = Position(e["symbol"], s, e["trade"], e["t"], ladder=e.get("ladder"),
                                                 meta=dict(e.get("meta") or {}), mmr=d(e.get("mmr", "0.025")), perp=e.get("perp", True))
            self.trades[e["trade"]] = {**empty_parts(), "risk": ZERO, "norisk": False, "qty_in": ZERO, "cost_in": ZERO,
                                       "qty_out": ZERO, "cost_out": ZERO, "fills": 0}
        if p.side != s:
            raise ValueError("an open fill on the other side of a position")
        stop = None if e.get("stop") is None else d(e["stop"])
        u = next((x for x in p.units if x.tag == e["tag"] and e.get("merge")), None)
        if u:                                       # same tag, merged at the average price (weight-based strategies)
            tot, margin = u.qty + qty, u.margin + qty * px / d(e["lev"])
            u.price, u.mid, u.qty = (u.qty * u.price + qty * px) / tot, (u.qty * u.mid + qty * mid) / tot, tot
            u.lev = tot * u.price / margin
        else:
            p.units.append(Unit(e["tag"], qty, px, mid, stop, None if e.get("target") is None else d(e["target"]),
                                e.get("target_type", "market"), e["t"], d(e["lev"])))
        t = self._t(e)
        t["qty_in"] += qty; t["cost_in"] += qty * px; t["fills"] += 1
        if stop is None:
            t["norisk"] = True
        else:
            t["risk"] += max(ZERO, s * qty * (px - stop))
        # the entry's slippage is booked when its quantity is closed, so realised parts always add up to the wallet
        for x in (t, self.parts):
            x["fees"] += fee
        self.wallet -= fee
        self.traded += qty * px

    def _close(self, e):
        p, qty, px, mid, fee = self.pos[e["symbol"]], d(e["qty"]), d(e["price"]), d(e["mid"]), d(e["fee"])
        u = next(x for x in p.units if x.tag == e["tag"])
        if qty > u.qty:
            raise ValueError(f"closing {qty} of a {u.qty} unit")
        s, t = p.side, self._t(e)
        gross = s * qty * (mid - u.mid)
        slip = s * qty * (u.price - u.mid) + s * qty * (mid - px)
        for x in (t, self.parts):
            x["price"] += gross; x["slippage"] += slip; x["fees"] += fee
        t["qty_out"] += qty; t["cost_out"] += qty * px; t["fills"] += 1
        self.wallet += s * qty * (px - u.price) - fee
        self.traded += qty * px
        u.qty -= qty
        if u.qty == 0:
            p.units.remove(u)
        if not p.units:
            del self.pos[e["symbol"]]

    def _funding(self, e):
        amt = d(e["amount"])
        for x in (self._t(e), self.parts):
            x["funding"] += amt
        self.wallet += amt
        self.pos[e["symbol"]].funded = int(e["t"])

    def _stop(self, e):
        for u in self.pos[e["symbol"]].units:
            if u.tag == e["tag"]:
                u.stop = None if e["stop"] is None else d(e["stop"]); u.stop_why = e.get("why", "")

    def _target(self, e):
        for u in self.pos[e["symbol"]].units:
            if u.tag == e["tag"]:
                u.target = None if e["target"] is None else d(e["target"])

    def _meta(self, e):
        self.pos[e["symbol"]].meta.update(e["meta"])

    def _ladder(self, e):
        self.pos[e["symbol"]].ladder = e["ladder"]

    # ------------------------------------------------------------------ values
    def unrealised(self, marks) -> D:
        """marks: symbol -> price. A symbol without a price counts at its entry (0 result) and is reported by the engine."""
        return sum((p.pnl(marks[s]) for s, p in self.pos.items() if marks.get(s) is not None), ZERO)

    def equity(self, marks) -> D:
        return self.wallet + self.unrealised(marks)

    @property
    def margin(self) -> D:
        return sum((p.margin for p in self.pos.values()), ZERO)

    @property
    def free(self) -> D:
        return self.wallet - self.margin

    def notional(self, marks) -> D:
        return sum((p.qty * d(marks.get(s) or p.entry) for s, p in self.pos.items()), ZERO)

    def check(self) -> D:
        """0 when the realised parts and the wallet agree exactly."""
        return self.wallet - self.start - net(self.parts)


def funding_amount(side: int, qty, mark, rate) -> D:
    """Longs pay when the rate is positive, shorts receive."""
    return q8(-side * d(qty) * d(mark) * d(rate))


def fee_amount(qty, price, rate) -> D:
    return q8(d(qty) * d(price) * d(rate))


def walk_book(levels, qty) -> tuple[D | None, D, int]:
    """Average price for qty taken from book levels [[price, qty], ...], best first. (price, filled, levels used)"""
    left, cost, used = d(qty), ZERO, 0
    for p, q in levels:
        take = min(left, d(q))
        if take > 0:
            cost += take * d(p); left -= take; used += 1
        if left <= 0:
            break
    done = d(qty) - left
    return (cost / done if done > 0 else None), done, used
