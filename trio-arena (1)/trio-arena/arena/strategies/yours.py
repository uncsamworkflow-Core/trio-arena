"""The user's strategies. Rule files that already existed are used unchanged (vendor/); the others follow TRIO's playbook."""
from __future__ import annotations

import itertools
import math

import numpy as np

from .base import DAY, Order, Strategy, YOURS, atr_sma, row, sma
from ..money import tick_round
from .vendor import flowta, layered, rotation, signals

pct = lambda x, n=1: f"{100 * x:.{n}f}%"
TRIO = {"size_mode": "risk", "risk_pct": 0.5, "max_positions": 3, "max_open_risk_pct": 1.5, "daily_loss_pct": 1.5, "max_dd_pct": 15.0, "max_coin_pct": 25.0}


class Yours(Strategy):
    ready = (None, None)
    group, label, owner = YOURS, "Yours", "You"


# ------------------------------------------------------------------------------------------------ TRIO's four
class KK(Yours):
    id, name, short = "kk-1d", "King Keltner, daily", "King Keltner"
    defaults = TRIO
    params = dict(band=40, atr=14, mult=2.0)
    need = {"1d": 80}
    card = dict(idea="A close outside a volatility band means a move has started. Take it in either direction.",
                signal="The daily close is above the 40-day average price plus one average range (long), or below it minus one average range (short).",
                entry="Market order right after the daily close.", stop="2 average ranges (14 days) from the entry.", manage="None. The stop stays where it is.",
                exit="A daily close back through the 40-day average.", size="0.5% of the account at risk, at most 3 positions and 25% of the account per coin.",
                open="Nothing.", sources=[("Your TRIO playbook v0.5, KK-1d", ""), ("Keltner channel, the original idea", "https://en.wikipedia.org/wiki/Keltner_channel")],
                note="Inspired by Chester Keltner. His own system used 10 days; the 40-day form is yours.")

    def band(self, s):
        n = self.p["band"]
        m = float(((s.H[-n:] + s.L[-n:] + s.C[-n:]) / 3).mean()); a = atr_sma(s, n)
        return m, m + a, m - a

    def plan(self, ctx, me):
        out, new = [], []
        for k, s in ctx.s.items():
            if s.n < self.p["band"] + 2:
                continue
            m, up, dn = self.band(s); p, c = me.pos.get(k), s.C[-1]
            if p:
                if (c - m) * p.side < 0:
                    out.append(Order(k, "close", why="daily close back through the 40-day average"))
                continue
            d = 1 if c > up else -1 if c < dn else 0
            if d:
                a = atr_sma(s, self.p["atr"])
                new.append((abs(s.C[-1] / s.C[-29] - 1), Order(k, "enter", d, qty=.05, stop=float(c - d * self.p["mult"] * a), why=f"close {'above the upper' if d > 0 else 'below the lower'} band",
                            facts={"40-day average": m, "upper band": up, "lower band": dn, "average range (14 days)": float(a)})))
        return out + [o for _, o in sorted(new, key=lambda x: -x[0])]

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n >= self.p["band"] + 2:
                m, up, dn = self.band(s); c = s.C[-1]; d = 1 if c >= m else -1
                gap = (c / (up if d > 0 else dn) - 1) * 100
                out.append(row(k, [("Close vs the " + ("upper" if d > 0 else "lower") + " band", f"{gap:+.1f}%", "above 0%" if d > 0 else "below 0%", gap * d > 0)], "long" if d > 0 else "short",
                               "in a trade" if k in me.pos else "", up if d > 0 else dn))
        return out


class S1(Yours):
    id, name, short, market, side = "s1-v21", "20-day breakout, 14 coins", "S1 Breakout", "spot", "long only"
    defaults = TRIO
    params = dict(sma=100, enter=20, leave=10, atr=14, mult=2.0)
    need = {"1d": 140}
    card = dict(idea="Buy new 20-day highs, but only in coins that are already above their long-term average.",
                signal="The daily close is above the highest close of the 20 days before, and above the 100-day average.", entry="Market order right after the daily close. The strongest coin over 28 days goes first.",
                stop="2 average ranges (14 days) below the entry.", manage="None. The stop stays where it is.", exit="A daily close below the lowest close of the 10 days before.",
                size="0.5% of the account at risk, at most 3 positions and 25% of the account per coin.", open="Nothing.", sources=[("Your TRIO playbook, S1-v2.1", "")],
                note="Inspired by Donchian and the Turtles.")

    def plan(self, ctx, me):
        out, new, P = [], [], self.p
        for k, s in ctx.s.items():
            if s.n < P["sma"] + 2:
                continue
            c = s.C[-1]
            if k in me.pos:
                if c < s.C[-1 - P["leave"]:-1].min():
                    out.append(Order(k, "close", why="close below the 10-day low close"))
                continue
            hi, m = s.C[-1 - P["enter"]:-1].max(), sma(s.C, P["sma"])
            if c > hi and c > m:
                a = atr_sma(s, P["atr"]); r = s.C[-1] / s.C[-29] - 1
                new.append((r, Order(k, "enter", 1, qty=.05, stop=float(c - P["mult"] * a), why="new 20-day high above the 100-day average",
                                     facts={"20-day high close": float(hi), "100-day average": m, "28-day return": pct(r)})))
        return out + [o for _, o in sorted(new, key=lambda x: -x[0])]

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n >= self.p["sma"] + 2:
                hi, m, c = s.C[-1 - self.p["enter"]:-1].max(), sma(s.C, self.p["sma"]), s.C[-1]
                out.append(row(k, [("Close vs the 20-day high close", f"{100 * (c / hi - 1):+.1f}%", "above 0%", c > hi), ("Close vs the 100-day average", f"{100 * (c / m - 1):+.1f}%", "above 0%", c > m)], "long",
                               "in a trade" if k in me.pos else "", hi))
        return sorted(out, key=lambda r: -r["passed"])


class AS4(Yours):
    id, name, short, market, side = "a-s4", "Weekly rotation, top 3", "Weekly Rotation", "spot", "long only"
    params = dict(look=28, top=3, sma=100, rel=.20, abs=.02)
    portfolio = True
    late = 86400                          # TRIO rebalances at any time on Monday
    need = {"1d": 140}
    defaults = {"max_margin_pct": 100}
    card = dict(idea="Hold the strongest coins while Bitcoin itself is healthy, otherwise hold cash.", signal="Once a week, on Monday at 00:00 UTC: Bitcoin above its 100-day average, then the 3 coins with the best positive 28-day return.",
                entry="Market orders: one third of the account per coin.", stop="None.", manage="A coin is only traded when its weight is off by more than 20% of the target or 2 points.",
                exit="A coin leaves when it drops out of the top 3. Everything is sold when Bitcoin closes the week below its average.", size="One third of the account per coin.", open="Nothing.",
                sources=[("Your TRIO playbook v0.5, A-S4", "")])

    def pick(self, ctx):
        b = ctx.s.get("BTCUSDT"); P = self.p
        if not b or b.n <= P["sma"]:
            return None, [], {}
        r = {k: float(s.C[-1] / s.C[-1 - P["look"]] - 1) for k, s in ctx.s.items() if s.n > P["look"]}
        up = b.C[-1] > sma(b.C, P["sma"])
        return up, ([k for k in sorted(r, key=lambda x: -r[x]) if r[k] > 0][:P["top"]] if up else []), r

    def plan(self, ctx, me):
        if (ctx.now // DAY + 3) % 7 != 0:                        # day 0 (1 Jan 1970) was a Thursday: 0 here = Monday
            return []
        up, top, r = self.pick(ctx)
        if up is None:
            return []
        out, w = [], 1 / self.p["top"]
        for k in sorted(set(me.pos) | set(top)):
            if k not in ctx.s:
                continue
            tgt = w if k in top else 0.0; now = me.weight(k, ctx.s[k].price)
            if tgt and abs(tgt - now) <= max(self.p["rel"] * tgt, self.p["abs"]):
                continue
            out.append(Order(k, "weight", 1, qty=tgt, why=(f"top 3 with {pct(r[k])} in 28 days" if tgt else "no longer in the top 3" if up else "Bitcoin is below its 100-day average")))
        return out

    def watch(self, ctx, me):
        up, top, r = self.pick(ctx)
        if up is None:
            return []
        days = (7 - (ctx.now // DAY + 3) % 7) % 7
        note = "decides now" if days == 0 else f"next decision in {days} days"
        rk = sorted(r, key=lambda x: -r[x])
        return [row(k, [("Bitcoin above its 100-day average", "yes" if up else "no", "yes", up), ("Rank by 28-day return", f"{i + 1} ({pct(r[k])})", "1 to 3 and above 0%", k in top or (i < 3 and r[k] > 0))], "long",
                    ("held, " if k in me.pos else "") + note) for i, k in enumerate(rk)]


class S7(Yours):
    id, name, short, side = "s7", "Funding squeeze", "Funding Squeeze", "long only"
    defaults = TRIO
    params = dict(avg=3, annual=-10.0, atr=14, mult=2.0, hold=7)
    need = {"1d": 40}
    funding = True
    card = dict(idea="When shorts pay longs for days, the shorts are crowded and can be forced out.", signal="The 3-day average funding rate falls below -10% a year for the first time.", entry="Market order right after the daily close.",
                stop="2 average ranges (14 days) below the entry.", manage="None.", exit="After 7 days.", size="0.5% of the account at risk, at most 3 positions.",
                open="The funding rate is added up per UTC day, as in TRIO.", sources=[("Your TRIO playbook v0.4, S7-v0.1", "")], note="A study: TRIO's own test showed only a thin result.")

    def rate(self, ctx, k):
        """(3-day average now, the same one day earlier), in % a year."""
        f = ctx.extras.get("funding", {}).get(k)
        if not f:
            return None
        end, n = ctx.now // DAY - 1, self.p["avg"]
        day = {}
        for t, r in f:
            day[t // DAY] = day.get(t // DAY, 0.0) + r
        need = range(end - n, end + 1)
        if any(x not in day for x in need):
            return None
        a = [day[x] for x in need]
        return sum(a[1:]) / n * 36500, sum(a[:-1]) / n * 36500

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            p = me.pos.get(k)
            if p:
                if ctx.now // DAY - p.t // DAY >= self.p["hold"]:
                    out.append(Order(k, "close", why="7 days have passed"))
                continue
            x = self.rate(ctx, k)
            if x and s.n > 16 and x[0] < self.p["annual"] <= x[1]:
                a = atr_sma(s, self.p["atr"])
                out.append(Order(k, "enter", 1, qty=.05, stop=float(s.C[-1] - self.p["mult"] * a), why="shorts have been paying for 3 days", facts={"3-day average funding, a year": f"{x[0]:.1f}%", "one day earlier": f"{x[1]:.1f}%"}))
        return out

    def watch(self, ctx, me):
        out = []
        for k in ctx.s:
            x = self.rate(ctx, k)
            out.append(row(k, [("3-day average funding, a year", "no data yet" if not x else f"{x[0]:+.1f}%", "below -10%", bool(x) and x[0] < -10), ("One day earlier", "no data yet" if not x else f"{x[1]:+.1f}%", "-10% or above", bool(x) and x[1] >= -10)],
                           "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


# ------------------------------------------------------------------------------------------------ Money Flow
class MoneyFlow(Yours):
    id, name, short, universe, every, side = "money-flow", "Money Flow", "Money Flow", "top200", "15m", "long only"
    need = {"15m": 300}
    uses_price = True
    defaults = {"max_positions": 5}
    slots, rotate_in, rotate_out, window = 5, 90, 40, 12
    card = dict(idea="Follow money as it arrives: a quiet coin suddenly trades 5 times its normal volume, mostly aggressive buying.",
                signal="A 15-minute candle with 5x normal volume (top 2%), at least 65% taker buying, a strong green body, above the 20-candle average, after a quiet and sideways stretch. One more candle must confirm it.",
                entry="Market order right after the confirming candle.", stop="Under the spike candle's low, at least 1 average range away and at most 8%.",
                manage="At +2.5 average ranges: sell half, move the stop to break-even plus costs, then trail 2 average ranges under the highest close.",
                exit="The flow detector turns to selling and the close is below the 20-candle average, or 96 candles (24 h) without reaching the first target. One re-entry after a pullback of 38%.",
                size="Five equal slots of one fifth of the account. When all are full, a coin with a flow rank of 90 or more replaces the weakest held coin ranked 40 or less.",
                open="Traded on perpetuals instead of spot: fees are half. Your rule files are used unchanged.", sources=[("Your files: signals.py, flowta.py, rotation.py", "")])

    def __init__(self, **o):
        super().__init__(**o)
        self.rp, self.fp = signals.params(), flowta.params()

    def series(self, ctx):
        S = {}
        for k, s in ctx.s.items():
            b = s.frames["15m"]
            if len(b) < flowta.min_candles(self.fp) + 10 or b.t[-1] + 900 != ctx.now:
                continue
            c = [{"open_time": int(b.t[i]) * 1000, "open": b.o[i], "high": b.h[i], "low": b.l[i], "close": b.c[i], "quote_volume": b.qv[i], "taker_buy_quote": b.tbq[i]} for i in range(len(b))]
            if not np.isfinite(b.tbq).all():
                continue
            S[k] = flowta.series(c, self.fp); S[k]["_cand"] = signals.candidates(S[k], self.rp)
        return S, (rotation.panel(S, self.window) if S else None)

    def prepare(self, ctx):
        self.ready = (ctx, self.series(ctx))

    def pre(self, ctx):
        r, self.ready = self.ready, (None, None)
        return r[1] if r[0] is ctx else self.series(ctx)

    def _book(self, me, k, S, now):
        """Your state machine for one coin, restored from memory. Candle numbers are shifted to this window."""
        b, m = signals.CoinBook(k, self.rp), me.mem.setdefault("books", {}).get(k)
        if m:
            b.load(m["d"]); b.shift(int((S["open_time"][0] / 1000 - m["t0"]) // 900))
        return b

    def plan(self, ctx, me):
        S, R = self.pre(ctx); self._S, self._R = S, R
        out, cands = [], []
        books = me.mem.setdefault("books", {})
        if not S:
            return out
        rank = {k: (None if not np.isfinite(R["flow_rank"][-1, R["col"][k]]) else float(R["flow_rank"][-1, R["col"][k]])) for k in S}
        leaving = set()
        for k in S:
            i = len(S[k]["close"]) - 1; b = self._book(me, k, S[k], ctx.now); p = me.pos.get(k)
            if p:
                if b.state != b.IN:                                     # the fill happened after the last close: enter the book with it
                    b.entered(p.entry, max(0, int((p.t - S[k]["open_time"][0] / 1000) // 900)), p.meta["atr"], p.meta["sig"])
                b.locked = bool(p.meta.get("locked")); b.frac = p.qty; b.stop = max(u.stop for u in p.units)
            elif b.state == b.IN:                                       # closed by the engine since the last candle
                last = next((t for t in reversed(me.closed) if t["symbol"] == k), None)
                b.peak_high = max(b.peak_high, last["best"] if last else 0)
                b.locked = bool(last and last["meta"].get("locked"))
                w = (last or {}).get("exit_why", "")
                b.exited(last["exit"] if last else b.stop, i, "stop" if w == "stop" else "trail" if w.startswith("stop") else w)
            sig = b.on_close(i, S[k], rank[k])
            if p and b.state == b.IN:
                st = max(u.stop for u in p.units)
                if b.stop > st * (1 + 1e-9):
                    out.append(Order(k, "set_stop", stop=float(b.stop), tag="*", why="2 average ranges under the highest close"))
            if sig and sig["action"] == "exit" and p:
                out.append(Order(k, "close", why={"cash-out": "cash out: selling took over", "time": "24 hours without reaching the first target"}[sig["reason"]])); leaving.add(k)
            elif sig and sig["action"] == "enter" and not p:
                cands.append((sig["score"], k, sig))
            books[k] = {"t0": S[k]["open_time"][0] / 1000, "d": b.to_dict()}
        for k in [x for x in books if x not in S and x not in me.pos]:
            if ctx.now - books[k]["t0"] > 6 * DAY:
                del books[k]
        free = self.slots - (len(me.pos) - len(leaving))
        for _, k, sig in sorted(cands, key=lambda x: -x[0]):
            if free > 0:
                free -= 1
            elif (sig.get("rank") or 0) >= self.rotate_in:
                weak = sorted((rank[h], h) for h, p in me.pos.items() if h not in leaving and h in rank and rank[h] is not None and not p.meta.get("locked"))
                if not weak or weak[0][0] > self.rotate_out:
                    continue
                out.append(Order(weak[0][1], "close", why=f"slot given to {k}: flow rank {weak[0][0]:.0f}")); leaving.add(weak[0][1])
            else:
                continue
            a = float(S[k]["atr"][-1]); c = float(S[k]["close"][-1]); tg = c + self.rp["lock_atr"] * a
            keep = {x: sig[x] for x in ("kind", "stop") if x in sig}
            f = {"volume vs normal": f"{sig.get('spike') or 0:.1f}x", "taker buying": pct(((sig.get("imb") or 0) + 1) / 2, 0), "flow rank": sig.get("rank"), "average range": a}
            why = "money arrived: volume spike with aggressive buying" if sig["kind"] == "spike" else "second chance: buying came back after the pullback"
            for tag, q, t in (("half", .5, tg), ("rest", .5, None)):
                out.append(Order(k, "enter", 1, qty=q / self.slots, stop=float(sig["stop"]), target=t, tag=tag, part=q, why=why, meta=dict(sig=keep, atr=a), facts=f))
        return out

    def on_open(self, eng, sid, symbol, t):
        """The first target is measured from the actual fill, as in your files."""
        p = eng.acct[sid].pos[symbol]; u = p.units[-1]
        if u.target is not None:
            new = tick_round(float(u.price) + self.rp["lock_atr"] * p.meta["atr"], eng.market.rules(self.market, symbol).tick)
            if new != u.target:
                eng.emit(t, sid, "target", symbol, p.trade, tag=u.tag, old=u.target, target=new, why="measured from the actual fill", side=p.side)

    def on_price(self, eng, sid, symbol, best, last, t, live):
        """The moment the first half is sold, the rest moves to break-even plus costs."""
        p = eng.acct[sid].pos[symbol]
        if len(p.units) == 1 and p.units[0].tag == "rest" and not p.meta.get("locked"):
            eng.emit(t, sid, "meta", symbol, p.trade, meta={"locked": True}); eng.tr[p.trade]["meta"]["locked"] = True
            eng.set_stop(sid, symbol, "*", float(p.entry) * (1 + 2 * self.rp["cost_pct"] / 100), t, "half is sold: break-even plus costs")

    def watch(self, ctx, me):
        if not hasattr(self, "_S"):
            self._S, self._R = self.series(ctx)
        S, R = self._S, self._R
        out = []
        for k, s in S.items():
            ok, why = signals.spike_ok(s, len(s["close"]) - 1, self.rp)
            sp, im = float(s["spike"][-1]), float(s["imb"][-1]); r = R["flow_rank"][-1, R["col"][k]]
            out.append(row(k, [("Volume vs normal", f"{sp:.1f}x" if np.isfinite(sp) else "no volume", "5x or more", sp >= 5), ("Taker buying", pct((im + 1) / 2, 0), "65% or more", im >= .3),
                               ("Spike candle", "yes" if ok else why, "all tests", ok), ("Flow rank", "none" if not np.isfinite(r) else f"{r:.0f}", "information", None)], "long", "in a trade" if k in me.pos else ""))
        out.sort(key=lambda r: (-r["passed"], -float(r["checks"][0]["now"][:-1] if r["checks"][0]["now"][-1] == "x" else 0)))
        return out[:60]


# ------------------------------------------------------------------------------------------------ Layered
LAYERED = {"entry": {"context": {"min_pct": {"1w": 0, "1M": 0}}, "momentum": {"min_pct": {"1d": 5, "4h": 2}}, "acceleration": {"fast": "4h", "slow": "1d", "min_ratio": 1.0},
                     "timing": {"min_pct": {"1h": 0, "15m": -1}, "max_pct": {"1h": 8}}, "quality": {"window": "1d", "min_efficiency": .3}, "rank": {"timeframes": ["4h", "1d"], "top_n": 20, "min_vs_median_pct": 0}},
           "exits": {"min_hold_minutes": 60, "stop_loss_pct": None, "trail_start_pct": [10, 20, 30, 40], "trail_distance_pct": [5, 10, 15, 20], "thesis": {"min_pct": {"1d": 1, "4h": -1}, "mode": "any"},
                     "fade": {"keep_pct_of_peak": 40}, "momentum": {"below_pct": {"15m": 3, "30m": 3, "1h": 1, "4h": .5}, "min_count": 4}, "stall": {"hours": 24, "max_gain_pct": 3}}}


class Layered(Yours):
    id, name, short, market, universe, every, side = "layered", "Layered momentum", "Layered", "spot", "liquid", "15m", "long only"
    need = {"15m": 2890}
    uses_price = True
    params = dict(share=.05, stop_pct=None)
    defaults = {"max_positions": 20, "max_margin_pct": 100}
    card = dict(idea="Buy a coin only when six layers agree: the big picture, momentum, acceleration, timing, a smooth climb, and strength against the market.",
                signal="Up over a week and a month. Up more than 5% in a day and 2% in 4 hours. The 4-hour pace is at least the daily pace. The last hour is up, but less than 8%. Path efficiency of 0.3 or more. Top 20 and above the market median.",
                entry="Market order at the 15-minute check.", stop="None until +10%.", manage="Trailing stop in steps: from +10% it trails by 5%, from +20% by 10%, from +30% by 15%, from +40% by 20%.",
                exit="After 1 hour, the first of: the day's gain is under 1% or 4 hours under -1%, strength fell below 40% of its peak, all four short timeframes turned down, or 24 hours without a new high under +3%.",
                size="5% of the account per trade, at most 20 trades.", open="Your bot buys a fixed amount and checks every 2 seconds; here it is 5% of the account and entries are checked every 15 minutes.",
                sources=[("Your files: strategy.py and config.json", "")], note="It has no stop-loss, as you built it. The twin 'Layered with a stop' measures what a stop changes.")

    def __init__(self, **o):
        super().__init__(**o)
        cfg = {**LAYERED["exits"], "stop_loss_pct": self.p["stop_pct"]}
        self.en, self.ex = layered.parse_entry(LAYERED["entry"]), layered.parse_exits(cfg)

    def prepare(self, ctx):
        self.ready = (ctx, self.measure(ctx))

    def pre(self, ctx):
        r, self.ready = self.ready, (None, None)
        return r[1] if r[0] is ctx else self.measure(ctx)

    def measure(self, ctx):
        ch, eff = {}, {}
        for k, s in ctx.s.items():
            q = s.frames["15m"]
            if len(q) < 98:
                continue
            px = float(q.c[-1]); n = {tf: int(layered.WINDOWS_MS[tf] // 900_000) for tf in ("15m", "30m", "1h", "4h", "1d", "1w", "1M")}
            c = {tf: layered.change(px, float(q.c[-1 - k_]) if len(q) > k_ else None) for tf, k_ in n.items()}
            ch[k] = c; eff[k] = layered.efficiency([float(x) for x in q.c[-97::4]])           # 24 hourly steps
        tfs = self.en.rank_tfs
        med = {tf: float(np.median([c[tf] for c in ch.values() if c[tf] is not None])) for tf in tfs} if ch else {}
        rs = {k: v for k, c in ch.items() if (v := layered.relative_strength(c, med, tfs)) is not None}
        pos = {k: i + 1 for i, k in enumerate(sorted(rs, key=lambda x: -rs[x]))}
        return ch, eff, rs, pos

    def plan(self, ctx, me):
        ch, eff, rs, pos = self._m = self.pre(ctx)
        out, hits, note = [], [], me.mem.setdefault("peak", {})
        wait = me.mem.setdefault("wait", {})
        for k, p in me.pos.items():
            if k not in ch:
                continue
            m = note.setdefault(k, {"strength": 0.0, "gain": 0.0, "t": p.t})
            sn = layered.strength(ch[k], self.en.strength_tfs); m["strength"] = max(m["strength"], sn)
            g = ctx.s[k].price / p.entry - 1
            if g > m["gain"]:
                m["gain"], m["t"] = g, ctx.now
            sig, why = layered.exit_signal(self.ex, ch[k], sn, m["strength"], pos.get(k), (ctx.now - m["t"]) / 3600, g)
            if sig and (ctx.now - p.t) / 3600 >= self.ex.min_hold_h:
                out.append(Order(k, "close", why=why)); wait[k] = ctx.now + 900
        for k in [x for x in note if x not in me.pos]:
            note.pop(k); wait[k] = max(wait.get(k, 0), ctx.now + 900)                           # one 15-minute window of rest after an exit
        for k in ch:
            if k in me.pos or wait.get(k, 0) > ctx.now:
                continue
            r = layered.trap(self.en, ch[k], eff.get(k), rs.get(k), pos.get(k))
            if r.ok:
                hits.append((-layered.strength(ch[k], self.en.strength_tfs), k))
        for _, k in sorted(hits):
            c, px = ch[k], ctx.s[k].price
            out.append(Order(k, "enter", 1, qty=self.p["share"], stop=None if self.p["stop_pct"] is None else px * (1 - self.p["stop_pct"] / 100), why="all six layers agree",
                             facts={"1 day": pct(c["1d"]), "4 hours": pct(c["4h"]), "1 hour": pct(c["1h"]), "efficiency": round(eff[k], 2), "strength rank": pos[k]}))
        me.mem["wait"] = {k: v for k, v in wait.items() if v > ctx.now}
        return out

    def on_price(self, eng, sid, symbol, best, last, t, live):
        p = eng.acct[sid].pos[symbol]; e = float(p.entry); peak = eng.tr[p.trade]["best"] / e - 1; dist = layered.trail_distance(peak, self.ex.tiers)
        if dist is None:
            return
        level, u = e * (1 + peak - dist), p.units[0]
        if last <= level:
            eng._close(sid, symbol, u, u.qty, level, t, f"trailing stop: {dist * 100:.0f}% from the peak", live)
        elif u.stop is None or abs(level / float(u.stop) - 1) >= (.001 if live else 1e-9):      # live: written down in steps of 0.1%, the exact line is checked above
            eng.set_stop(sid, symbol, "*", level, t, f"trailing stop: {dist * 100:.0f}% from the peak", loosen=True)

    def watch(self, ctx, me):
        if not hasattr(self, "_m"):
            self._m = self.measure(ctx)
        ch, eff, rs, pos = self._m; out = []
        f = lambda x: "none" if x is None else f"{100 * x:+.1f}%"
        for k, c in ch.items():
            if any(v is None for v in c.values()):
                continue
            pf, ps = layered.pace(c["4h"], "4h"), layered.pace(c["1d"], "1d")
            out.append(row(k, [("Week and month", f"{f(c['1w'])} / {f(c['1M'])}", "both above 0%", c["1w"] > 0 and c["1M"] > 0), ("1 day", f(c["1d"]), "above 5%", c["1d"] > .05), ("4 hours", f(c["4h"]), "above 2%", c["4h"] > .02),
                               ("Pace, 4 h vs 1 day", f"{pf * 100:+.2f}% vs {ps * 100:+.2f}% an hour", "4 h at least as fast", pf > 0 and pf >= ps), ("1 hour / 15 minutes", f"{f(c['1h'])} / {f(c['15m'])}", "0% to 8% / above -1%", 0 < c["1h"] < .08 and c["15m"] > -.01),
                               ("Efficiency", f"{eff[k] or 0:.2f}", "0.30 or more", (eff[k] or 0) >= .3), ("Strength rank", str(pos.get(k, "none")), "top 20, above the median", pos.get(k, 999) <= 20 and rs.get(k, 0) > 0)], "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])[:60]


class LayeredStop(Layered):
    id, name, short = "layered-stop", "Layered with a stop", "Layered + Stop"
    params = dict(share=.05, stop_pct=8.0)
    card = {**Layered.card, "stop": "8% below the entry, until the trailing stop takes over at +10%.", "note": "Same rules as Layered plus one change: the 8% maximum loss that your Money Flow rules use."}


# ------------------------------------------------------------------------------------------------ Pairs
def adf(e):
    """Dickey-Fuller t value with one lag and a constant. More negative = more reliable return to the mean."""
    dx = np.diff(e); X = np.c_[np.ones(len(dx) - 1), e[1:-1], dx[:-1]]; y = dx[1:]
    b, *_ = np.linalg.lstsq(X, y, rcond=None); r = y - X @ b
    cov = r @ r / (len(y) - 3) * np.linalg.inv(X.T @ X)
    return float(b[1] / math.sqrt(cov[1, 1]))


class Pairs(Yours):
    id, name, short = "pairs", "Pairs, return to the mean", "Pairs"
    need = {"1d": 130}
    params = dict(look=120, enter=2.5, leave=.5, stop=4.0, hold=45, share=.2, most=5, adf=-3.34)
    defaults = {"max_gross_pct": 100}
    card = dict(idea="Two coins that normally move together drift apart. Short the strong one, buy the weak one, and wait for the gap to close.",
                signal="The gap between two coins is more than 2.5 standard deviations wide over 120 days, and a cointegration test (5% level) says the gap tends to close.",
                entry="Market orders in both coins right after the daily close.", stop="Both legs close when the gap reaches 4 standard deviations.", manage="None.", exit="The gap is back within 0.5 standard deviations or crossed zero, or 45 days have passed.",
                size="20% of the account per pair, both legs together, at most 5 pairs. A coin is used by one pair at a time.",
                open="Your v14 file ran one pair on 1-minute candles with a price ratio. This form uses all 91 pairs, daily candles and a regression ratio.",
                sources=[("Your file: SITE v14.0, The Arbitrageur Engine", "")],
                note="A study. I tested 20 forms of this idea on 2020 to 2023: 19 lost clearly after costs, and this one came out at about zero.")

    def gap(self, a, b, fit=None):
        n = self.p["look"]; x, y = np.log(a.C[-n:]), np.log(b.C[-n:])
        if fit:
            bt, m, sd = fit
            return bt, m, sd, (x[-1] - bt * y[-1] - m) / sd, None
        bt = float(np.cov(x, y, ddof=0)[0, 1] / np.var(y)); e = x - bt * y; m, sd = float(e.mean()), float(e.std())
        return bt, m, sd, float((e[-1] - m) / sd), e

    def plan(self, ctx, me):
        out, live = [], me.mem.setdefault("pairs", {}); P = self.p
        for key, q in list(live.items()):
            a, b = key.split("/")
            pa, pb = me.pos.get(a), me.pos.get(b)
            if not pa or not pb:                                            # one leg is gone (or never opened): close the other
                for k in (a, b):
                    if k in me.pos:
                        out.append(Order(k, "close", why="the other leg is closed"))
                live.pop(key); continue
            z = self.gap(ctx.s[a], ctx.s[b], q["fit"])[3]; q["z"] = z
            why = "the gap has closed" if abs(z) < P["leave"] or z * q["z0"] < 0 else "the gap reached 4 standard deviations" if abs(z) > P["stop"] else "45 days have passed" if ctx.now // DAY - q["day"] >= P["hold"] else None
            if why:
                out += [Order(a, "close", why=why), Order(b, "close", why=why)]; live.pop(key)
        used = {k for key in live for k in key.split("/")} | set(me.pos); new = []
        ks = [k for k, s in ctx.s.items() if s.n >= P["look"]]
        for a, b in itertools.combinations(ks, 2):
            bt, m, sd, z, e = self.gap(ctx.s[a], ctx.s[b])
            if P["enter"] < abs(z) < P["stop"] and .2 < bt < 3 and adf(e) <= P["adf"]:
                new.append((-abs(z), a, b, bt, m, sd, z))
        for _, a, b, bt, m, sd, z in sorted(new):
            if len(live) >= P["most"] or a in used or b in used:
                continue
            d = -1 if z > 0 else 1; used |= {a, b}
            live[f"{a}/{b}"] = {"fit": [bt, m, sd], "z0": z, "z": z, "day": ctx.now // DAY}
            f = {"gap in standard deviations": round(z, 2), "hedge ratio": round(bt, 2)}
            out += [Order(a, "enter", d, qty=P["share"] / (1 + bt), why=f"gap with {b}: {z:+.2f} standard deviations", facts=f), Order(b, "enter", -d, qty=P["share"] * bt / (1 + bt), why=f"gap with {a}: {z:+.2f} standard deviations", facts=f)]
        return out

    def watch(self, ctx, me):
        rows = []
        for a, b in itertools.combinations([k for k, s in ctx.s.items() if s.n >= self.p["look"]], 2):
            bt, m, sd, z, e = self.gap(ctx.s[a], ctx.s[b])
            t = adf(e)
            rows.append(row(f"{a}/{b}", [("Gap in standard deviations", f"{z:+.2f}", "2.5 to 4 either way", 2.5 < abs(z) < 4), ("Cointegration test", f"{t:.2f}", "-3.34 or lower", t <= self.p["adf"]), ("Hedge ratio", f"{bt:.2f}", "0.2 to 3", .2 < bt < 3)],
                            "", "in a trade" if f"{a}/{b}" in me.mem.get("pairs", {}) else ""))
        return sorted(rows, key=lambda r: (-r["passed"], -abs(float(r["checks"][0]["now"]))))[:40]


# ------------------------------------------------------------------------------------------------ Grid
class Grid(Yours):
    id, name, short, every, side = "grid", "Grid, lot by lot", "Grid", "15m", "long only"
    universe = ["SOLUSDT", "XRPUSDT", "ENAUSDT", "ADAUSDT", "ETHUSDT"]
    need = {"15m": 5}
    oco, log_orders = False, False
    params = dict(span=.20, levels=25, share=.005, cap=6, recentre=.5)
    defaults = {"max_gross_pct": 100}
    card = dict(idea="Buy small amounts on the way down, sell each one a level higher, and repeat inside a price range.", signal="25 price levels across 20% around the starting price, about 0.84% apart.",
                entry="A resting buy limit at every level below the price.", stop="6 levels below its own entry (about 4.9%).", manage="Each lot is closed with its own sell order. A sold level is bought again from the next 15-minute check.",
                exit="A sell limit one level above the lot's own entry.", size="0.5% of the account per level, at most 12.5% per coin.",
                open="Your trailing exit started after 2 levels of profit, so with exact lots it can never trigger and is left out. Riding is left out too.", sources=[("Your files: gridbot", "")],
                note="Your bot sold the oldest lot instead of the one that was due. Here every lot has its own stop and target. Limit orders only fill when price trades through them.")

    def lines(self, lo):
        r = ((1 + self.p["span"] / 2) / (1 - self.p["span"] / 2)) ** (1 / (self.p["levels"] - 1))
        return [lo * r ** i for i in range(self.p["levels"])], r

    def plan(self, ctx, me):
        out, G = [], me.mem.setdefault("grid", {})
        for k, s in ctx.s.items():
            px = s.price; g = G.get(k)
            up = g and g["lo"] * (1 + self.p["span"] / 2) / (1 - self.p["span"] / 2)
            wide = g and up - g["lo"]
            if not g or px > up + self.p["recentre"] * wide or px < g["lo"] - self.p["recentre"] * wide:
                g = G[k] = {"lo": px * (1 - self.p["span"] / 2), "n": (g["n"] + 1 if g else 0)}
            L, r = self.lines(g["lo"]); held = {u.tag for u in me.pos[k].units} if k in me.pos else set()
            if len(held) >= self.p["levels"]:
                continue
            for i, lv in enumerate(L):
                tag = f"{g['n']}.{i}"
                if lv < px and tag not in held:
                    out.append(Order(k, "enter", 1, "limit", lv, self.p["share"], stop=lv / r ** self.p["cap"], target=lv * r, target_type="limit", tag=tag, why=f"grid level {i + 1} of {len(L)}"))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            g = me.mem.get("grid", {}).get(k)
            if g:
                L, r = self.lines(g["lo"]); n = len(me.pos[k].units) if k in me.pos else 0; below = [x for x in L if x < s.price]
                out.append(row(k, [("Price inside the grid", f"{L[0]:.6g} to {L[-1]:.6g}", "inside", L[0] <= s.price <= L[-1]), ("Next buy", f"{100 * ((below[-1] if below else L[0]) / s.price - 1):+.2f}%", "reaches 0%", False), ("Lots held", str(n), "0 to 25", None)], "long",
                               f"{n} lots" if n else "waiting", below[-1] if below else None))
        return out


MINE = [KK, S1, AS4, S7, MoneyFlow, Layered, LayeredStop, Pairs, Grid]
