"""The engine: turns strategy orders into fills, stops, funding and equity, and writes every step down.

It never looks at a clock or a network: the runner (live or replay) calls it with prices, closed candles and funding.

  price()     a price update: stops, targets, resting entries, pyramids, trailing
  close()     a candle closed: every due strategy plans, its orders are sized, checked and carried out
  funding()   a funding settlement
  mark()      mark prices: valuation and liquidation

Order of work inside one price update (the unkind one for us): stops, targets, new entries, pyramids, and an entry whose
stop is already beyond the update's last price is stopped at once.
"""
from __future__ import annotations

import json
import bisect
import threading
import traceback
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal as D

from .ctx import DAY
from .db import dumps
from . import VERSION
from .controls import DEFAULTS, clean
from .market import FEES
from .money import Account, ZERO, d, fee_amount, funding_amount, liquidation_price, net, q8, step_down, tick_round

MONEY = {"start", "open", "close", "funding", "stop", "target", "meta", "ladder"}
# How old a signal may be when its market entry is made (seconds). It is always filled at the price of that moment, never at
# the old one, and the delay is written on the trade. Older signals are recorded as missed.
LATE = {"15m": 240, "1h": 1200, "1d": 43200}


@dataclass
class Order:
    """What a strategy asks for. qty = share of the account's equity (1.0 = 100% notional)."""
    symbol: str
    action: str                       # enter | close | partial | set_stop | set_target | set_meta | weight
    side: int = 0                     # +1 long, -1 short
    type: str = "market"              # market | stop | limit
    price: float = None               # trigger or limit price
    qty: float = 0.0                  # enter: share of equity; partial: share of the position; weight: target share
    stop: float = None
    target: float = None
    tag: str = "main"
    ladder: dict = None
    meta: dict = field(default_factory=dict)
    why: str = ""
    target_type: str = "market"
    facts: dict = None                # the numbers behind the decision, shown on the trade page
    part: float = 1.0                 # share of one planned trade when an entry is split into parts
    beyond: bool = False              # the trigger is one tick beyond the price (a break, not a touch)
    ctl: dict = None                  # desk orders only: sizing controls for this one order


@dataclass
class Working:
    """A resting entry order."""
    o: Order
    qty: D
    price: D
    stop: D | None
    target: D | None
    lev: int
    info: dict
    created: int
    key: tuple = ()


class View:
    """What a strategy may see of its own account (floats, read only) plus its private memory."""

    def __init__(self, eng, aid):
        a = eng.acct[aid]
        self.equity = float(eng.equity(aid)); self.mem = eng.mem[aid]; self.closed = eng.closed[aid]
        self.pos = {s: PosView(p) for s, p in a.pos.items()}
        self.weight = lambda s, px: (a.pos[s].side * float(a.pos[s].qty) * px / self.equity) if s in a.pos else 0.0
        self.controls = eng.controls.get(aid)


class UnitView:
    __slots__ = ("tag", "qty", "price", "stop", "target", "t")

    def __init__(self, u):
        self.tag, self.qty, self.price, self.t = u.tag, float(u.qty), float(u.price), u.opened
        self.stop = None if u.stop is None else float(u.stop)
        self.target = None if u.target is None else float(u.target)


class PosView:
    def __init__(self, p):
        self.symbol, self.side, self.t, self.meta, self.units = p.symbol, p.side, p.opened, p.meta, [UnitView(u) for u in p.units]
        self.qty, self.entry, self.trade = float(p.qty), float(p.entry), p.trade


class Engine:
    def __init__(self, db, market, strategies, controls, start_amount=10000):
        self.db, self.market, self.controls, self.lock = db, market, controls, threading.RLock()
        self.strats = {s.id: s for s in strategies}
        self.acct = {s: Account(s) for s in self.strats}
        self.orders = {s: [] for s in self.strats}
        self.mem = {s: {} for s in self.strats}
        self.closed = {s: [] for s in self.strats}
        self.watch = {}
        self.last = {}                          # (market, symbol) -> (price, t)
        self.marks = {}                         # symbol -> (mark price, t)
        self.day = {}                           # sid -> [utc day, equity at its start]
        self.peak = {}
        self.n = defaultdict(int)
        self.now = 0
        self.extras = {}
        self._last_fault, self.filled = {}, {}
        self.out = {}                           # eliminated accounts: sid -> reason
        self.tr = {}                            # open trades: trade id -> running record
        self._hot, self._saved_orders, self._saved_mem = None, {}, {}
        self._restore(start_amount)

    # ------------------------------------------------------------------ start and restart
    def _restore(self, amount):
        """Everything money-related is rebuilt from the event list; only private notes and resting orders are read back."""
        self.start_amount = amount
        with self.lock:
            for e in self.db.events():
                self.now = max(self.now, e["t"])
                a = self.acct.get(e["acct"])
                if a is not None and e["kind"] in MONEY:
                    a.apply(e["kind"], e["data"])
            for k, (p, t) in (self.db.get("prices", {}) or {}).items():      # the last known prices, until the first live ones arrive
                self.last[tuple(k.split("|"))] = (D(p), t)
            self.out = self.db.get("out", {}) or {}
            self.day, self.peak = self.db.get("day", {}), {k: D(v) for k, v in self.db.get("peak", {}).items()}
            for sid in self.acct:
                self._load(sid)

    def add(self, strat):
        """A new account while the Arena runs (a coin to hold)."""
        with self.lock:
            k = strat.id
            if k in self.strats:
                return
            self.controls.base[k] = {**DEFAULTS, **strat.defaults}
            self.strats, self.acct = {**self.strats, k: strat}, {**self.acct, k: Account(k)}      # new dictionaries: a page may be reading the old ones
            self.orders[k], self.mem[k], self.closed[k] = [], {}, []
            self.begin(self.now)

    def eliminate(self, sid, why, t):
        """Final: no new entry or larger position, whatever the account does later. What is open is managed to its exit."""
        with self.lock, self.db:
            if sid not in self.out:
                self.out[sid] = why; self.db.set("out", self.out); self.db.event(int(t), sid, "eliminated", None, None, {"why": why})

    @staticmethod
    def _ek(u):
        return f"{u.tag}|{u.opened}"

    @staticmethod
    def _entry(u, best=None, worst=None, whole=False):
        x = float(u.price)
        return {"tag": u.tag, "t": u.opened, "entry": x, "stop": None if u.stop is None else float(u.stop), "best": best or x, "worst": worst or x, "best_t": None, "worst_t": None, "out": 0.0, "out_cost": 0.0, "out_t": None, "why": None, **({"whole": True} if whole else {})}

    def reload(self, sid):
        """After a failed step the database has rolled back: this account is rebuilt from what is stored."""
        with self.lock:
            a = self.acct[sid] = Account(sid); self.filled.pop(sid, None)
            for e in self.db.events(acct=sid):
                if e["kind"] in MONEY:
                    a.apply(e["kind"], e["data"])
            self.tr = {k: v for k, v in self.tr.items() if v["acct"] != sid}
            self.closed[sid], self.orders[sid], self.n[sid] = [], [], 0
            self._load(sid)
            self._hot = None; self._saved_orders.pop(sid, None); self._saved_mem.pop(sid, None)

    def _load(self, sid):
        a = self.acct[sid]
        for r in self.db.q("SELECT closed, data FROM trades WHERE acct=? ORDER BY closed, rowid", (sid,)):
            x = json.loads(r["data"]); self.n[sid] += 1
            if r["closed"] is None:
                self.tr[x["id"]] = x; p = a.pos.get(x["symbol"])
                if "entries" not in x and p:                       # opened by an older version: only the whole trade's high and low are known
                    x["entries"] = {self._ek(u): self._entry(u, x["best"], x["worst"], whole=True) for u in p.units}
                    for e in self.db.events(trade=x["id"], kinds=["open"]):                          # the first stop, not where it stands now
                        y = x["entries"].get(f"{e['data']['tag']}|{e['t']}")
                        if y:
                            y["stop"] = None if e["data"].get("stop") is None else float(e["data"]["stop"])
            else:
                self.closed[sid].append(x); a.trades.pop(x["id"], None)
        self.mem[sid] = self.db.get(f"mem:{sid}", {}) or {}
        f = lambda x: None if x is None else D(x)
        for w in self.db.get(f"orders:{sid}", []) or []:
            self.orders[sid].append(Working(Order(**w["o"]), D(w["qty"]), D(w["price"]), f(w["stop"]), f(w["target"]), w["lev"], w["info"], w["created"], tuple(w["key"])))

    def begin(self, t):
        """Opens every account that has no start event yet, all with the same amount."""
        with self.lock, self.db:
            self.now = max(self.now, t)
            for sid, a in self.acct.items():
                if a.start == 0:
                    self.emit(t, sid, "start", None, None, amount=d(self.start_amount))
            if self.db.get("version") != VERSION:
                self.db.event(int(t), None, "version", None, None, {"why": f"Arena version {VERSION} started", "version": VERSION, "before": self.db.get("version"), "false_points_removed": self.clean_equity()}); self.db.set("version", VERSION)
            # No snapshot here: before the first prices arrive an account would be written down at its entry prices.

    def clean_equity(self):
        """Version 1.0 wrote one false point per restart: every open position at its entry price, so the value equals the cash
        balance exactly. Those points are found again from the events and taken out of the curve; the events are not touched."""
        hist, run = {sid: ([], []) for sid in self.acct}, {sid: Account(sid) for sid in self.acct}
        for e in self.db.events():
            a = run.get(e["acct"])
            if a is not None and e["kind"] in MONEY:
                a.apply(e["kind"], e["data"]); hist[e["acct"]][0].append(max(e["t"], hist[e["acct"]][0][-1] if hist[e["acct"]][0] else 0)); hist[e["acct"]][1].append((float(a.wallet), bool(a.pos)))
        n = 0
        for sid, (ts, st) in hist.items():
            bad = []
            for r in self.db.q("SELECT t, equity FROM equity WHERE acct=?", (sid,)):
                i = bisect.bisect_right(ts, r["t"]) - 1
                if i >= 0 and st[i][1] and abs(r["equity"] - st[i][0]) < 1e-6:
                    bad.append((sid, r["t"]))
            if bad:
                self.db.many("DELETE FROM equity WHERE acct=? AND t=?", bad); n += len(bad)
                top = self.db.q("SELECT MAX(equity) m FROM equity WHERE acct=?", (sid,))[0]["m"]
                self.peak[sid] = max(self.acct[sid].start, d(top or 0))
        return n

    def save(self):
        self.db.set("prices", {f"{m}|{s}": [format(self.last[(m, s)][0], "f"), self.last[(m, s)][1]] for (m, s) in self.hot() if (m, s) in self.last})
        self.db.set("day", self.day); self.db.set("peak", {k: format(v, "f") for k, v in self.peak.items()})
        for r in self.tr.values():
            self._store(r)

    def save_orders(self, sid):
        rows = [{"o": {**x.o.__dict__}, "qty": x.qty, "price": x.price, "stop": x.stop, "target": x.target, "lev": x.lev, "info": x.info,
                 "created": x.created, "key": list(x.key)} for x in self.orders[sid]]
        s = dumps(rows)
        if s != self._saved_orders.get(sid):
            self.db.x("INSERT OR REPLACE INTO kv VALUES(?,?)", (f"orders:{sid}", s)); self._saved_orders[sid] = s
        self._hot = None

    # ------------------------------------------------------------------ small helpers
    def emit(self, t, sid, kind, symbol, trade, **data):
        if kind in MONEY:
            data = {**data, "t": t}
            if symbol:
                data["symbol"] = symbol
            if trade:
                data["trade"] = trade
        stored = self.db.event(t, sid, kind, symbol, trade, data)
        if kind in MONEY:
            self.acct[sid].apply(kind, stored)
            if kind in ("open", "close"):
                self._hot = None
        return stored

    def stamp(self, sid, t):
        """The time written on a fill: never before the account's previous fill. Prices and decisions arrive on different
        threads, so a price can be a few seconds older than the decision that was carried out before it."""
        if sid not in self.filled:
            self.filled[sid] = self.db.q("SELECT MAX(t) t FROM events WHERE acct=? AND kind IN ('open','close','closed')", (sid,))[0]["t"] or 0
        t = self.filled[sid] = max(int(t), self.filled[sid])
        return t

    def note(self, t, kind, why, **data):
        """A line in the event list that belongs to no account (start, gap in the data)."""
        with self.lock, self.db:
            self.db.event(int(t), None, kind, None, None, {"why": why, **data})

    def px_market(self, market, symbol):
        x = self.last.get((market, symbol))
        return x[0] if x else None

    def mkt(self, sid):
        return self.strats[sid].market

    def px(self, sid, symbol):
        """Valuation price: mark for perpetuals (last price until the first mark arrives), last price for spot."""
        m = self.mkt(sid)
        x, k = self.last.get((m, symbol)), self.marks.get(symbol) if m == "perp" else None
        if k and (not x or k[1] >= x[1] - 15):                     # a mark from an earlier position is too old to count
            return k[0]
        return x[0] if x else None

    def prices(self, sid):
        return {s: self.px(sid, s) for s in self.acct[sid].pos}

    def equity(self, sid) -> D:
        return self.acct[sid].equity(self.prices(sid))

    def hot(self):
        """(market, symbol) -> accounts with a position or a resting order there. The runner streams exactly these closely."""
        if self._hot is None:
            h = defaultdict(set)
            for sid, a in self.acct.items():
                for x in list(a.pos) + [w.o.symbol for w in self.orders[sid]]:
                    h[(self.mkt(sid), x)].add(sid)
            self._hot = h
        return self._hot

    # ------------------------------------------------------------------ guards and sizing
    def priced(self, sid):
        """False right after a restart, until the first price of every open position has arrived. Until then the account has no known value."""
        return None not in self.prices(sid).values()

    def roll_day(self, sid, t):
        eq, k = self.equity(sid), int(t // DAY)
        if sid in self.day and not self.priced(sid):
            return eq
        if self.day.get(sid, [None])[0] != k:
            self.day[sid] = [k, format(eq, "f")]
        self.peak[sid] = max(self.peak.get(sid, eq), eq)
        return eq

    def blocked(self, sid, t):
        """Why this account may not open anything new right now, or None."""
        c, eq = self.controls.get(sid), self.roll_day(sid, t)
        if sid in self.out:
            return "eliminated: " + self.out[sid]
        if not c["on"]:
            return "switched off on the Controls page"
        if eq <= 0:
            return "the account is empty"
        s0 = D(self.day[sid][1])
        if c["daily_loss_pct"] is not None and s0 > 0 and (s0 - eq) / s0 * 100 >= d(c["daily_loss_pct"]):
            return f"daily loss limit: down {float((s0 - eq) / s0 * 100):.2f}% today, limit {c['daily_loss_pct']:g}%"
        pk = self.peak[sid]
        if c["max_dd_pct"] is not None and pk > 0 and (pk - eq) / pk * 100 >= d(c["max_dd_pct"]):
            return f"drawdown limit: {float((pk - eq) / pk * 100):.2f}% below the peak, limit {c['max_dd_pct']:g}%"
        return None

    @staticmethod
    def pick_leverage(setting, entry, stop, mmr, perp, no_stop=1):
        """The highest whole leverage, up to the setting, that keeps liquidation at least 1.5x as far away as the stop.
        Without a stop: 1x (or the strategy's own small number), because nothing else limits the loss."""
        if not perp:
            return 1
        if stop is None:
            return max(1, min(int(setting), no_stop))
        s, m = abs(entry - stop) / entry, d(mmr)
        room = D("1.5") * s * (1 + m) + m
        return max(1, min(int(setting), int(1 / room)))

    def size(self, sid, o: Order, entry, stop, t):
        """-> (quantity, leverage, info) or (None, None, {'refused': why}). info holds every step for the trade page."""
        a, c, st, m = self.acct[sid], {**self.controls.get(sid), **(o.ctl or {})}, self.strats[sid], self.mkt(sid)
        entry, eq, perp = d(entry), self.equity(sid), m == "perp"
        stop = None if stop is None else d(stop)
        r = self.market.rules(m, o.symbol)
        no = lambda why: (None, None, {"refused": why})
        if stop is not None and (entry - stop) * o.side <= 0:
            return no("the stop is on the wrong side of the entry")
        dist = None if stop is None else abs(entry - stop) / entry
        lev = self.pick_leverage(c["leverage"], entry, stop, r.mmr, perp, getattr(st, "lev_no_stop", 1))
        mode, mult = c["size_mode"], d(c["size_mult"])
        if mode == "risk" and dist is None:
            mode = "rule"
        if mode == "risk":
            share = d(c["risk_pct"]) / 100 / dist * d(o.part)
            how = f"risk {c['risk_pct']:g}% / stop distance {float(dist) * 100:.2f}%"
        elif mode == "margin":
            share = d(c["margin_pct"]) / 100 * lev * d(o.part)
            how = f"margin {c['margin_pct']:g}% x leverage {lev}"
        else:
            share, how = d(o.qty) * mult, "the strategy's own size" + (f" x {c['size_mult']:g}" if mult != 1 else "")
        info = {"mode": mode, "how": how, "share_asked": share, "equity": eq, "cuts": [], "stop_distance_pct": None if dist is None else dist * 100}
        marks = self.prices(sid)
        held = a.pos.get(o.symbol)
        now_coin = held.qty * d(marks.get(o.symbol) or held.entry) if held else ZERO

        def cap(limit, why):
            nonlocal share
            limit = max(ZERO, limit)
            if share > limit:
                info["cuts"].append({"from": share, "to": limit, "why": why}); share = limit
        if held is None and c["max_positions"] is not None and len(a.pos) >= c["max_positions"]:
            return no(f"already {len(a.pos)} positions open, limit {c['max_positions']}")
        if c["max_coin_pct"] is not None:
            cap(d(c["max_coin_pct"]) / 100 - now_coin / eq, f"at most {c['max_coin_pct']:g}% of the account in one coin")
        cap(d(c["max_gross_pct"]) / 100 - a.notional(marks) / eq, f"total exposure at most {c['max_gross_pct']:g}%")
        if c["max_open_risk_pct"] is not None and dist:
            risks = [p.open_risk() for p in a.pos.values()]
            cap((d(c["max_open_risk_pct"]) / 100 - sum((x for x in risks if x is not None), ZERO) / eq) / dist,
                f"total open risk at most {c['max_open_risk_pct']:g}%")
        fee = FEES[m]["taker"]
        room = min(a.free, d(c["max_margin_pct"]) / 100 * eq - a.margin)
        cap(room / eq / (D(1) / lev + 2 * fee), f"free margin (at most {c['max_margin_pct']:g}% in use)")
        qty = step_down(share * eq / entry, r.step)
        if qty < r.min_qty or qty * entry < r.min_notional or qty <= 0:
            return no("too small: " + (info["cuts"][-1]["why"] if info["cuts"] else f"below the exchange minimum of {r.min_notional:f} USDT"))
        info.update(share=qty * entry / eq, leverage=lev, margin_share=qty * entry / eq / lev, risk_share=None if dist is None else qty * abs(entry - stop) / eq)
        return qty, lev, info

    # ------------------------------------------------------------------ fills
    def _open(self, sid, o: Order, qty, base, stop, target, lev, info, t, live, maker=False, first=None):
        """Buys or sells to open. Returns True when a position was opened or increased."""
        seen, t = int(t), self.stamp(sid, t)
        a, m, st = self.acct[sid], self.mkt(sid), self.strats[sid]
        r = self.market.rules(m, o.symbol)
        if maker:
            px = mid = q12(d(base)); src, lv, sp = "limit, traded through", 0, None
        else:
            x = self.market.execute(m, o.symbol, o.side > 0, qty, base, live)
            px, mid, src, lv, sp = q12(x.price), q12(x.mid), x.source, x.levels, x.spread_bp
        slip_bp = float((px - mid) * o.side / mid * 10000)
        c = self.controls.get(sid)
        why = None
        if slip_bp > c["max_slip_bp"]:
            why = f"slippage {slip_bp:.0f} bp is above the {c['max_slip_bp']:g} bp limit"
        elif stop is not None and (px - stop) * o.side <= 0:
            why = "price is already beyond the stop"
        elif target is not None and (target - px) * o.side <= 0:
            why = "price is already beyond the target"
        if why:
            self.emit(t, sid, "refused", o.symbol, None, side=o.side, why=why, plan=o.why)
            return False
        rate = FEES[m]["maker" if maker else "taker"]
        fee = fee_amount(qty, px, rate)
        p = a.pos.get(o.symbol)
        if p:
            trade = p.trade
        else:
            self.n[sid] += 1
            trade = f"{sid}-{self.n[sid]:05d}"
        meta = {**o.meta}
        if stop is not None:
            meta.setdefault("stop0", float(stop))
        self.emit(t, sid, "open", o.symbol, trade, side=o.side, qty=qty, price=px, mid=mid, fee=fee, fee_rate=rate,
                  stop=stop, target=target, target_type=o.target_type, tag=o.tag, lev=lev, mmr=r.mmr, perp=m == "perp",
                  ladder=o.ladder if p is None else None, meta=meta if p is None else {}, merge=o.action == "weight",
                  why=o.why, facts=o.facts, signal_price=first, source=src, levels=lv, spread_bp=sp, slip_bp=round(slip_bp, 4),
                  sizing=info, live=live, maker=maker, **({"price_time": seen} if seen != t else {}))
        self._track(sid, trade, o.symbol, t, px)
        st.on_open(self, sid, o.symbol, t)
        return True

    def _close(self, sid, symbol, u, qty, base, t, why, live, maker=False, at=None):
        a, m = self.acct[sid], self.mkt(sid)
        p = a.pos[symbol]
        qty = min(d(qty), u.qty)
        if qty <= 0:
            return
        seen, t = int(t), self.stamp(sid, t)
        if maker or at is not None:
            px = mid = q12(d(base if at is None else at)); src, lv, sp = ("limit, traded through" if maker else "liquidation"), 0, None
            if at is not None:
                mid = q12(d(base))
        else:
            x = self.market.execute(m, symbol, p.side < 0, qty, base, live)
            px, mid, src, lv, sp = q12(x.price), q12(x.mid), x.source, x.levels, x.spread_bp
        rate = ZERO if at is not None else FEES[m]["maker" if maker else "taker"]
        trade, side = p.trade, p.side
        self.emit(t, sid, "close", symbol, trade, side=side, qty=qty, price=px, mid=mid, fee=fee_amount(qty, px, rate), fee_rate=rate,
                  tag=u.tag, why=why, source=src, levels=lv, spread_bp=sp, slip_bp=round(float((mid - px) * side / mid * 10000), 4),
                  trigger=None if base is None else d(base), live=live, maker=maker, **({"price_time": seen} if seen != t else {}))
        x = self.tr[trade].setdefault("entries", {}).setdefault(self._ek(u), self._entry(u))
        x["out"] += float(qty); x["out_cost"] += float(qty * px); x["out_t"], x["why"] = t, why
        self._track(sid, trade, symbol, t, px)
        if symbol not in a.pos:
            self._finish(sid, trade, t, why)

    def _track(self, sid, trade, symbol, t, px):
        a = self.acct[sid]
        p, x = a.pos.get(symbol), a.trades[trade]
        r = self.tr.get(trade)
        if r is None:
            r = self.tr[trade] = {"id": trade, "acct": sid, "symbol": symbol, "side": p.side, "opened": t, "equity0": format(self.equity(sid), "f"),
                                  "best": float(px), "worst": float(px), "meta": {}, "entries": {}}
        for u in p.units if p else ():
            y = r.setdefault("entries", {}).setdefault(self._ek(u), self._entry(u)); y["entry"] = float(u.price)      # the average price when a holding was enlarged
        r.update({k: format(x[k], "f") for k in ("price", "slippage", "fees", "funding", "risk", "qty_in", "cost_in", "qty_out", "cost_out")},
                 norisk=x["norisk"], fills=x["fills"], closed=None)
        self._store(r)

    def _store(self, r):
        self.db.x("INSERT OR REPLACE INTO trades VALUES(?,?,?,?,?,?,?)", (r["id"], r["acct"], r["symbol"], r["side"], r["opened"], r.get("closed"), dumps(r)))

    def _finish(self, sid, trade, t, why):
        r = self.tr.pop(trade)
        x = self.acct[sid].trades.pop(trade)
        n = net(x)
        risk = None if x["norisk"] or x["risk"] <= 0 else x["risk"]
        r.update(closed=t, exit_why=why, net=format(n, "f"), net_pct=float(n / D(r["equity0"]) * 100),
                 R=None if risk is None else float(n / risk), entry=float(x["cost_in"] / x["qty_in"]), exit=float(x["cost_out"] / x["qty_out"]))
        r["r"] = r["R"] if r["R"] is not None else (1.0 if n > 0 else -1.0)
        self._store(r)
        self.closed[sid].append(r)
        self.emit(t, sid, "closed", r["symbol"], trade, side=r["side"], net=n, net_pct=r["net_pct"], R=r["R"], why=why, minutes=(t - r["opened"]) // 60,
                  price=x["price"], slippage=x["slippage"], fees=x["fees"], funding=x["funding"])
        self.strats[sid].on_closed(self, sid, r, t)

    def set_stop(self, sid, symbol, tag, stop, t, why, loosen=False):
        """Moves stops. A stop is only ever tightened unless the strategy's own rule says otherwise (loosen)."""
        p = self.acct[sid].pos.get(symbol)
        if not p:
            return
        r = self.market.rules(self.mkt(sid), symbol)
        new = tick_round(stop, r.tick)
        tags = {u.tag for u in p.units}
        for u in list(p.units):
            if tag in ("*", u.tag) or (tag == "main" and len(tags) == 1):
                if u.stop is None or loosen and new != u.stop or (new - u.stop) * p.side > 0:
                    self.emit(t, sid, "stop", symbol, p.trade, tag=u.tag, old=u.stop, stop=new, why=why, side=p.side)

    # ------------------------------------------------------------------ price updates
    def price(self, market, symbol, h, l, c, t, live=True, o=None, bar_start=None):
        """h/l = the highest and lowest price since the last update. o = open of the candle when a whole candle is replayed."""
        with self.lock:
            self.now = max(self.now, t)
            self.last[(market, symbol)] = (d(c), t)
            ids = self.hot().get((market, symbol))
            if not ids:
                return
            o, h, l, c = d(o if o is not None else c), d(h), d(l), d(c)
            for sid in sorted(ids):
                if self._touch(sid, symbol, h, l, c, t, o, bar_start):
                    try:
                        with self.db:
                            self._work(sid, symbol, o, h, l, c, t, live, bar_start)
                            self.save_orders(sid)
                    except Exception as e:
                        self.failed(sid, t, e)

    def failed(self, sid, t, e):
        """A fault in one strategy never touches the others: undo the step, rebuild the account, write the fault down."""
        self.reload(sid)
        msg = f"{type(e).__name__}: {e}"
        if self._last_fault.get(sid) != (msg, t // 3600):
            self._last_fault[sid] = (msg, t // 3600)
            self.emit(t, sid, "error", None, None, why=msg, where=traceback.format_exc()[-1500:])

    def _touch(self, sid, symbol, h, l, c, t, o=None, bar_start=None):
        """Cheap test: does this update reach anything? Also keeps the best and worst price of an open trade and of each of its entries."""
        p = self.acct[sid].pos.get(symbol)
        if p:
            s, away, toward = p.side, (l if p.side > 0 else h), (h if p.side > 0 else l)
            r = self.tr[p.trade]; top = bottom = None
            for u in p.units:
                hi, lo = float(toward), float(away)
                if bar_start is not None:                              # a whole candle
                    if u.opened > bar_start:
                        hi = lo = float(c)                             # part of it is older than this entry
                    elif u.stop is not None and (away - u.stop) * s <= 0:
                        hi, lo = float(o), float(u.stop if (o - u.stop) * s > 0 else o)      # the stop counts first: what came after it was not ours
                x = r["entries"].get(self._ek(u))
                if x:
                    if (hi - x["best"]) * s > 0:
                        x["best"], x["best_t"] = hi, t
                    if (lo - x["worst"]) * s < 0:
                        x["worst"], x["worst_t"] = lo, t
                top, bottom = hi if top is None else (max if s > 0 else min)(top, hi), lo if bottom is None else (min if s > 0 else max)(bottom, lo)
            if (top - r["best"]) * s > 0:
                r["best"] = top
            if (bottom - r["worst"]) * s < 0:
                r["worst"] = bottom
            if self.strats[sid].uses_price:
                return True
            for u in p.units:
                if u.stop is not None and (away - u.stop) * s <= 0 or u.target is not None and (toward - u.target) * s >= 0:
                    return True
            if p.ladder and p.ladder["left"] > 0 and (toward - self._next_step(p)) * s >= 0:
                return True
        for w in self.orders[sid]:
            if w.o.symbol == symbol:
                up = (w.o.side > 0) == (w.o.type == "stop")
                if (h >= w.price) if up else (l <= w.price):
                    return True
        return False

    def _work(self, sid, symbol, o, h, l, c, t, live, bar_start):
        a = self.acct[sid]
        p = a.pos.get(symbol)
        if p:
            # a replayed candle that began before the entry: its high and low may be older than the position
            hi, lo, op = (h, l, o) if bar_start is None or p.opened <= bar_start else (c, c, c)
            s, away, toward = p.side, (lo if p.side > 0 else hi), (hi if p.side > 0 else lo)
            for u in list(p.units):
                if u.stop is not None and (away - u.stop) * s <= 0:
                    self._close(sid, symbol, u, u.qty, u.stop if (op - u.stop) * s > 0 else op, t, self._stop_name(p, u), live)
                elif u.target is not None and ((toward - u.target) * s > 0 if u.target_type == "limit" else (toward - u.target) * s >= 0):
                    self._close(sid, symbol, u, u.qty, u.target, t, "target reached", live, maker=u.target_type == "limit")
            if symbol in a.pos:
                self.strats[sid].on_price(self, sid, symbol, float(toward), float(c), t, live)
        opened = False
        for w in [w for w in self.orders[sid] if w.o.symbol == symbol]:
            if w not in self.orders[sid]:
                continue
            hi, lo, op = (c, c, c) if bar_start is not None and w.created > bar_start else (h, l, o)
            s = w.o.side
            hit = ((hi if s > 0 else lo) - w.price) * s >= 0 if w.o.type == "stop" else ((lo if s > 0 else hi) - w.price) * s < 0
            if not hit:
                continue
            self.orders[sid].remove(w)
            held = a.pos.get(symbol)
            if held and (held.side != s or any(u.tag == w.o.tag for u in held.units)):
                continue
            why = self.blocked(sid, t) or self.strats[sid].allow(self, sid, symbol, s)
            q, lev, info = (None, None, {"refused": why}) if why else self._recheck(sid, w)
            if q is None:
                self.emit(t, sid, "refused", symbol, None, side=s, why=info["refused"], plan=w.o.why); continue
            base = w.price if w.o.type == "limit" or (op - w.price) * s < 0 else op
            if self._open(sid, w.o, q, base, w.stop, w.target, lev, info, t, live, maker=w.o.type == "limit", first=w.price):
                opened = True
                if self.strats[sid].oco:
                    self.orders[sid] = [x for x in self.orders[sid] if x.o.symbol != symbol or x.o.side == s]
        p = a.pos.get(symbol)
        while p and p.ladder and p.ladder["left"] > 0:
            lv = self._next_step(p)
            reach = c if bar_start is not None and p.opened > bar_start else (h if p.side > 0 else l)
            if (reach - lv) * p.side < 0 or not self._add(sid, p, lv if (o - lv) * p.side < 0 else o, t, live):
                break
            p = a.pos.get(symbol)
        if opened and symbol in a.pos:
            p = a.pos[symbol]
            for u in list(p.units):
                if u.stop is not None and (c - u.stop) * p.side <= 0:
                    self._close(sid, symbol, u, u.qty, u.stop, t, self._stop_name(p, u), live)

    def _stop_name(self, p, u):
        """'stop' = the first stop. A moved stop also says why it was where it was."""
        return "stop" if not u.stop_why else f"stop, {'in profit' if (u.stop - u.price) * p.side > 0 else 'moved'}: {u.stop_why}"

    def _recheck(self, sid, w):
        """At the trigger the resting quantity is kept unless margin or limits changed meanwhile: then it can only shrink."""
        q, lev, info = self.size(sid, w.o, w.price, w.stop, self.now)
        if q is None:
            return None, None, info
        return min(q, w.qty), lev, ({**w.info, "leverage": lev} if q >= w.qty else info)

    @staticmethod
    def _next_step(p):
        """The next pyramid level: one step from the last fill, or from the last level that a limit refused."""
        return d(p.ladder.get("ref") or p.units[-1].price) + p.side * d(p.ladder["step"])

    def _add(self, sid, p, base, t, live):
        """One pyramid step: same quantity as planned, all stops follow."""
        L = dict(p.ladder); L["left"] -= 1; L["ref"] = self._next_step(p)
        o = Order(p.symbol, "enter", p.side, qty=L["per_price"] * float(base), tag=f"u{len(p.units) + 1}", why=L.get("why", "price moved one step in favour"))
        stop = tick_round(d(base) - p.side * d(L["stop_dist"]), self.market.rules(self.mkt(sid), p.symbol).tick)
        q, lev, info = self.size(sid, o, base, stop, t)
        self.emit(t, sid, "ladder", p.symbol, p.trade, ladder=L)
        why = self.blocked(sid, t) or self.strats[sid].allow(self, sid, p.symbol, p.side)
        if q is None or why:
            self.emit(t, sid, "refused", p.symbol, p.trade, side=p.side, why=why or info["refused"], plan=o.why)
            return False
        if not self._open(sid, o, q, base, stop, None, lev, info, t, live, first=d(base)):
            return False
        self.emit(t, sid, "ladder", p.symbol, p.trade, ladder={**L, "ref": None})            # from now on measured from the actual fill
        new = p.units[-1]
        for u in list(p.units[:-1]):
            if u.stop is not None:
                self.set_stop(sid, p.symbol, u.tag, u.stop + p.side * d(L["raise_"]), t, "a unit was added: earlier stops follow by one step")
        self.set_stop(sid, p.symbol, new.tag, new.price - p.side * d(L["stop_dist"]), t, "measured from the actual fill")
        return True

    def mark(self, marks: dict, t):
        """Mark prices of perpetuals. Liquidation is judged on these, as on Binance."""
        with self.lock:
            self.now = max(self.now, t)
            for s, m in marks.items():
                self.marks[s] = (d(m), t)
            for sid, a in self.acct.items():
                if self.mkt(sid) != "perp":
                    continue
                for s in [x for x in a.pos if x in marks]:
                    p, m = a.pos[s], self.marks[s][0]
                    lq = p.liq()
                    if lq is not None and (m - lq) * p.side <= 0:
                        with self.db:
                            for u in list(p.units):         # isolated margin: the whole margin is lost, nothing more
                                self._close(sid, s, u, u.qty, m, t, "liquidated", False, at=u.price * (1 - p.side / u.lev))

    # ------------------------------------------------------------------ funding
    def funding(self, symbol, t, rate, mark):
        """One settlement. Each open perpetual position pays or receives exactly once per (symbol, time)."""
        with self.lock:
            for sid, a in self.acct.items():
                p = a.pos.get(symbol)
                if not p or not p.perp or p.opened >= t or t <= p.funded:
                    continue
                with self.db:
                    amt = funding_amount(p.side, p.qty, mark, rate)
                    self.emit(max(t, 0), sid, "funding", symbol, p.trade, rate=d(rate), mark=d(mark), qty=p.qty, side=p.side, amount=amt)
                    r = self.tr[p.trade]; r["funding"] = format(a.trades[p.trade]["funding"], "f"); self._store(r)

    # ------------------------------------------------------------------ candle close
    def close(self, sid, ctx, t, now=None, live=True):
        """t = the candle's close time. now = when we act on it (later when the app was busy or off)."""
        now = now or t
        s = self.strats[sid]
        with self.lock, self.db:
            self.now = now = max(self.now, now)
            late = now - t > getattr(s, "late", LATE[s.every])
            self.db.set(f"last:{sid}", t)
            orders = s.plan(ctx, View(self, sid))
            self.apply_orders(sid, orders, ctx, t, now, late, live)
            self.save_orders(sid)
            m = dumps(self.mem[sid])
            if m != self._saved_mem.get(sid):
                self.db.x("INSERT OR REPLACE INTO kv VALUES(?,?)", (f"mem:{sid}", m)); self._saved_mem[sid] = m
        return True

    def observe(self, sid, ctx, t):
        """The strategy's own checklist per coin, for the watch pages."""
        with self.lock:
            self.watch[sid] = {"t": t, "rows": self.strats[sid].watch(ctx, View(self, sid))}

    def apply_orders(self, sid, orders, ctx, t, now, late=False, live=True):
        a, m = self.acct[sid], self.mkt(sid)
        ref = lambda s: self.px(sid, s) if (self.last.get((m, s)) or self.marks.get(s)) else d(ctx.s[s].price)
        last = lambda s: self.last[(m, s)][0] if (m, s) in self.last else d(ctx.s[s].price)
        for o in orders:                                                     # 1. manage what is open
            p = a.pos.get(o.symbol)
            if not p:
                continue
            if o.action == "close":
                for u in list(p.units):
                    if o.tag in ("main", "*", u.tag):
                        self._close(sid, o.symbol, u, u.qty, last(o.symbol), now, o.why, live)
            elif o.action == "partial":
                step = self.market.rules(m, o.symbol).step
                for u in list(p.units):
                    if o.tag in ("main", "*", u.tag):
                        self._close(sid, o.symbol, u, step_down(u.qty * d(o.qty), step), last(o.symbol), now, o.why, live)
                if o.meta and o.symbol in a.pos:
                    self.emit(now, sid, "meta", o.symbol, p.trade, meta=o.meta)
            elif o.action == "set_stop":
                self.set_stop(sid, o.symbol, o.tag, o.stop, now, o.why)
                p = a.pos.get(o.symbol)
                for u in list(p.units) if p else []:                         # moved past the price: leave now
                    if u.stop is not None and (last(o.symbol) - u.stop) * p.side <= 0:
                        self._close(sid, o.symbol, u, u.qty, last(o.symbol), now, "stop, moved past the price", live)
            elif o.action == "set_meta":
                if any(p.meta.get(k) != v for k, v in o.meta.items()):
                    self.emit(now, sid, "meta", o.symbol, p.trade, meta=o.meta)
            elif o.action == "set_target":
                for u in p.units:
                    if o.tag in ("*", u.tag) and (None if o.target is None else d(o.target)) != u.target:
                        self.emit(now, sid, "target", o.symbol, p.trade, tag=u.tag, old=u.target, target=o.target, why=o.why)
        w = [o for o in orders if o.action == "weight"]
        if w:
            self._weights(sid, w, last, now, late, live)
        block = self.blocked(sid, now)                                       # 2. new entries
        old, self.orders[sid] = {x.key: x for x in self.orders[sid]}, []
        for o in orders:
            if o.action != "enter":
                continue
            px = last(o.symbol)
            if o.type == "market":
                if late:
                    self.emit(now, sid, "missed", o.symbol, None, side=o.side, why=f"the signal was {int((now - t) // 60)} minutes old when it could be acted on", plan=o.why)
                    continue
                if block:
                    self.emit(now, sid, "refused", o.symbol, None, side=o.side, why=block, plan=o.why); continue
                self._market_entry(sid, o, px, now, live, d(ctx.s[o.symbol].price) if ctx and o.symbol in ctx.s else px)
                continue
            r = self.market.rules(m, o.symbol)
            price = tick_round(o.price, r.tick, up=o.side > 0 if o.type == "stop" else o.side < 0) + (o.side * r.tick if o.beyond else 0)
            passed = (px - price) * o.side >= 0 if o.type == "stop" else (px - price) * o.side < 0
            if passed and o.type == "stop":
                self.emit(now, sid, "missed", o.symbol, None, side=o.side, why=f"price {float(px):g} is already beyond the trigger {float(price):g}", plan=o.why)
                continue
            if passed:
                continue
            stop = None if o.stop is None else tick_round(o.stop, r.tick)
            key = (o.symbol, o.side, o.type, o.tag, str(price), str(stop))
            if block:
                continue
            q, lev, info = self.size(sid, o, price, stop, now)
            if key in old:                                                   # the same order: only its size follows the account
                w = old[key]
                if q is not None:
                    w.o, w.qty, w.lev, w.info = o, q, lev, info
                self.orders[sid].append(w); continue
            if q is None:
                self.emit(now, sid, "refused", o.symbol, None, side=o.side, why=info["refused"], plan=o.why); continue
            tg = None if o.target is None else tick_round(o.target, r.tick)
            self.orders[sid].append(Working(o, q, price, stop, tg, lev, info, now, key))
        if self.strats[sid].log_orders:
            for k, x in ((x.key, x) for x in self.orders[sid] if x.key not in old):
                self.emit(now, sid, "order", x.o.symbol, None, side=x.o.side, type=x.o.type, price=x.price, stop=x.stop, target=x.target, qty=x.qty,
                          share=x.info.get("share"), tag=x.o.tag, why=x.o.why)

    def _market_entry(self, sid, o, px, now, live, signal_price):
        a, r = self.acct[sid], self.market.rules(self.mkt(sid), o.symbol)
        p = a.pos.get(o.symbol)
        if p and (p.side != o.side or any(u.tag == o.tag for u in p.units)):
            return False
        stop = None if o.stop is None else tick_round(o.stop, r.tick)
        tg = None if o.target is None else tick_round(o.target, r.tick)
        first = d(signal_price)
        if getattr(self.strats[sid], "risk_sized", False) and stop is not None and (first - stop) * o.side > 0 and (d(px) - first) * o.side > 0:
            o.qty = float(d(o.qty) * (abs(first - stop) / first) / (abs(d(px) - stop) / d(px)))      # price ran since the signal: smaller, so that the planned risk stays the same
        q, lev, info = self.size(sid, o, px, stop, now)
        if q is None:
            self.emit(now, sid, "refused", o.symbol, None, side=o.side, why=info["refused"], plan=o.why)
            return False
        return self._open(sid, o, q, px, stop, tg, lev, info, now, live, first=signal_price)

    def _weights(self, sid, orders, last, now, late, live):
        """Portfolio strategies: move each coin to its target share of equity. Reductions first."""
        a, m = self.acct[sid], self.mkt(sid)
        eq, block, c = self.equity(sid), self.blocked(sid, now), self.controls.get(sid)
        plan = []
        for o in orders:
            p, px, r = a.pos.get(o.symbol), last(o.symbol), self.market.rules(m, o.symbol)
            have = p.side * p.qty if p else ZERO
            want = o.side * step_down(d(o.qty) * d(c["size_mult"]) * eq / px, r.step)
            plan.append((o, have, want, px, r))
        for o, have, want, px, r in plan:                                    # reductions and exits
            p = a.pos.get(o.symbol)
            if not p:
                continue
            cut = abs(have) if have * want <= 0 else max(ZERO, abs(have) - abs(want))
            if want != 0 and have * want > 0 and cut * px < r.min_notional:
                continue
            for u in list(p.units):
                x = min(cut, u.qty)
                if x > 0:
                    self._close(sid, o.symbol, u, x, px, now, o.why, live); cut -= x
        for o, have, want, px, r in plan:                                    # increases and new positions
            p = a.pos.get(o.symbol)
            have = p.side * p.qty if p else ZERO
            more = abs(want) - abs(have) if have * want >= 0 else ZERO
            if want == 0 or more * px < r.min_notional:
                continue
            if late or block:
                self.emit(now, sid, "missed" if late else "refused", o.symbol, None, side=o.side, why="the app was off or busy at the close" if late else block, plan=o.why)
                continue
            x = Order(o.symbol, "weight", o.side, qty=float(more * px / eq), tag="main", why=o.why, meta=o.meta, facts=o.facts)
            q, lev, info = self.size_weight(sid, x, px, now)
            if q is None:
                self.emit(now, sid, "refused", o.symbol, None, side=o.side, why=info["refused"], plan=o.why); continue
            self._open(sid, x, q, px, None, None, lev, info, now, live, first=px)

    def size_weight(self, sid, o, px, now):
        """Portfolio weights are already final shares: only the limits apply, not size_mode or size_mult again."""
        c = self.controls.get(sid)
        keep = self.controls.user.get(sid, {})
        self.controls.user[sid] = {**keep, "size_mode": "rule", "size_mult": 1.0}
        try:
            return self.size(sid, o, px, None, now)
        finally:
            if keep:
                self.controls.user[sid] = keep
            else:
                self.controls.user.pop(sid, None)

    # ------------------------------------------------------------------ desks: trades placed by hand
    def desk_check(self, sid, x: dict, t):
        """Turns a ticket into (order, entry price, stop, target) or raises ValueError with a plain reason."""
        sym, m = str(x.get("symbol", "")).upper(), self.mkt(sid)
        last = self.last.get((m, sym))
        if not last:
            raise ValueError(f"no live price for {sym or 'an empty symbol'}")
        side, typ = {"long": 1, "short": -1}.get(x.get("side")), x.get("type", "market")
        if side is None or typ not in ("market", "limit", "stop"):
            raise ValueError("side must be long or short, type must be market, limit or stop")
        r = self.market.rules(m, sym)
        num = lambda k: None if x.get(k) in (None, "") else tick_round(d(float(x[k])), r.tick)
        price, stop, target = num("price"), num("stop"), num("target")
        if typ != "market" and not price:
            raise ValueError("this order type needs a price")
        entry = price if typ != "market" else last[0]
        if typ != "market" and ((last[0] - price) * side >= 0 if typ == "stop" else (last[0] - price) * side <= 0):
            raise ValueError("a stop order must be beyond the current price, a limit order must be better than it")
        for v, n, s in ((stop, "stop", -1), (target, "target", 1)):
            if v is not None and (v <= 0 or (v - entry) * side * s <= 0):
                raise ValueError(f"the {n} is on the wrong side of the entry")
        ctl = clean({k: x[k] for k in ("size_mode", "risk_pct", "margin_pct", "leverage") if x.get(k) not in (None, "")})
        if ctl.get("size_mode", "risk") == "rule":
            raise ValueError("choose risk % or margin %")
        ctl.setdefault("size_mode", "risk")
        if ctl["size_mode"] == "risk" and stop is None:
            raise ValueError("sizing by risk needs a stop")
        if sid == "claude-desk" and (stop is None or float(ctl.get("risk_pct", 1)) > 2):
            raise ValueError("Claude's desk needs a stop and at most 2% risk")
        why = str(x.get("why") or "").strip()[:600]
        if sid == "claude-desk" and not why:
            raise ValueError("Claude's desk needs a reason")
        p = self.acct[sid].pos.get(sym)
        if p and p.side != side:
            raise ValueError("there is an open position the other way: close it first")
        o = Order(sym, "enter", side, typ, None if price is None else float(price), stop=None if stop is None else float(stop), target=None if target is None else float(target),
                  tag=f"d{t}", why=why or "placed by hand", ctl=ctl, target_type="limit" if x.get("target_type") == "limit" else "market")
        return o, entry, stop, target

    def desk_preview(self, sid, x, t):
        with self.lock:
            o, entry, stop, target = self.desk_check(sid, x, t)
            why = self.blocked(sid, t)
            q, lev, info = self.size(sid, o, entry, stop, t)
            if q is None or why:
                raise ValueError(why or info["refused"])
            eq, m = self.equity(sid), self.mkt(sid); mmr = self.market.rules(m, o.symbol).mmr; fee = FEES[m]["taker"]
            marg = q * entry / lev; pc = lambda v: float(v / eq * 100)
            lq = liquidation_price(o.side, q, entry, marg, mmr) if m == "perp" else None
            return {"symbol": o.symbol, "side": o.side, "entry": entry, "stop": stop, "target": target, "qty": q, "leverage": lev, "how": info["how"], "cuts": info["cuts"], "notional_pct": pc(q * entry), "margin_pct": pc(marg),
                    "risk_pct": None if stop is None else pc(q * abs(entry - stop)), "reward_pct": None if target is None else pc(q * abs(target - entry)), "fees_pct": pc(2 * fee * q * entry),
                    "rr": None if stop is None or target is None else float(abs(target - entry) / abs(entry - stop)), "liquidation": lq, "ladder_note": "leverage was lowered to keep liquidation well beyond the stop" if lev < int(o.ctl.get("leverage", self.controls.get(sid)["leverage"])) else ""}

    def desk_order(self, sid, x, t, live=True):
        with self.lock:
            o, entry, stop, target = self.desk_check(sid, x, t)
            n0 = self.db.last_id
            with self.db:
                self.now = max(self.now, t)
                why = self.blocked(sid, t)
                if why:
                    raise ValueError(why)
                if o.type == "market":
                    self._market_entry(sid, o, entry, t, live, entry)
                else:
                    q, lev, info = self.size(sid, o, entry, stop, t)
                    if q is None:
                        raise ValueError(info["refused"])
                    self.orders[sid].append(Working(o, q, entry, stop, target, lev, info, t, (o.tag,)))
                    self.emit(t, sid, "order", o.symbol, None, side=o.side, type=o.type, price=entry, stop=stop, target=target, qty=q, share=info["share"], tag=o.tag, why=o.why)
                self.save_orders(sid)
            e = self.db.events(acct=sid, after=n0, kinds=["open", "order", "refused"])[-1]
            if e["kind"] == "refused":
                raise ValueError(e["data"]["why"])
            return e

    def desk_change(self, sid, x, t, live=True):
        """cancel | close | stop | target on a desk's order or position."""
        with self.lock:
            act, sym, tag = x.get("action"), str(x.get("symbol", "")).upper(), x.get("tag", "*")
            if act == "cancel":
                w = next((w for w in self.orders[sid] if w.o.tag == tag), None)
                if not w:
                    raise ValueError("this order no longer exists")
                with self.db:
                    self.orders[sid].remove(w); self.emit(t, sid, "cancelled", w.o.symbol, None, side=w.o.side, price=w.price, why="cancelled by hand"); self.save_orders(sid)
                return
            p = self.acct[sid].pos.get(sym)
            if not p:
                raise ValueError("there is no open position in this coin")
            last, r = self.last[(self.mkt(sid), sym)][0], self.market.rules(self.mkt(sid), sym)
            us = [u for u in p.units if tag in ("*", u.tag)]
            with self.db:
                if act == "close":
                    share = d(float(x.get("share", 100))) / 100
                    if not 0 < share <= 1:
                        raise ValueError("the part to close must be between 0 and 100%")
                    done = False
                    for u in us:
                        q = u.qty if share == 1 else step_down(u.qty * share, r.step)
                        if q > 0:
                            self._close(sid, sym, u, q, last, t, "closed by hand", live); done = True
                    if not done:
                        raise ValueError("this part is smaller than the exchange minimum")
                elif act in ("stop", "target"):
                    v = None if x.get("price") in (None, "") else tick_round(d(float(x["price"])), r.tick)
                    if v is None and act == "stop" and sid == "claude-desk":
                        raise ValueError("Claude's desk always needs a stop")
                    if v is not None and (v <= 0 or (last - v) * p.side * (1 if act == "stop" else -1) <= 0):
                        raise ValueError(f"the {act} must be on the {'losing' if act == 'stop' else 'winning'} side of the current price")
                    for u in us:
                        self.emit(t, sid, act, sym, p.trade, tag=u.tag, old=getattr(u, act), why="moved by hand", side=p.side, manual=True, **{act: v})
                else:
                    raise ValueError("unknown action")

    # ------------------------------------------------------------------ equity record
    def snap(self, t):
        """Stores every account's equity (for the charts, drawdown and the daily statistics)."""
        with self.lock, self.db:
            rows = []
            for sid in self.acct:
                eq = self.roll_day(sid, t)
                if self.priced(sid):
                    rows.append((sid, int(t), float(eq)))
            self.db.many("INSERT OR REPLACE INTO equity VALUES(?,?,?)", rows)
            self.save()


def q12(x: D) -> D:
    """Average fill prices are kept to 16 decimals, and fees are taken on that stored price, so anyone can recompute them."""
    return d(x).quantize(D("0.0000000000000001"))
