"""Traders whose rules are published. Built as their sources state them; what a source leaves open is listed on the card."""
from __future__ import annotations

import time

import numpy as np

from .base import DAY, Order, PROVEN, Strategy, adx, ema, row, sma, true_range, wilder

pct = lambda x, n=1: f"{100 * x:.{n}f}%"


class Proven(Strategy):
    group, label = PROVEN, "Original"


# ------------------------------------------------------------------------------------------------ Turtles
class Turtles(Proven):
    owner = "Richard Dennis's Turtles"
    system, group_limit, max_units, total_limit = 2, 10, 4, 12
    defaults = {"max_gross_pct": 500, "leverage": 10}
    need = {"1d": 260}
    SRC = [("The Original Turtle Trading Rules (PDF)", "https://therobusttrader.com/wp-content/uploads/OriginalTurtle-Trading-Rules.pdf"),
           ("Rule summary with the N formula", "https://ryanoconnellfinance.com/turtle-trading-rules-and-backtests/")]

    def won_last(self, s, N):
        """Would the last 20-day breakout have been a winner? Direction and whether it was taken do not matter.
        A breakout is a loser when price moves 2N against it before a profitable 10-day exit. -> (result, still running)"""
        pos, res = 0, None
        for i in range(21, s.n):
            hi, lo = s.H[i - 20:i].max(), s.L[i - 20:i].min()
            if pos:
                x10 = s.L[i - 10:i].min() if pos > 0 else s.H[i - 10:i].max()
                adv = s.L[i] if pos > 0 else s.H[i]
                if (adv - (e - pos * 2 * n0)) * pos <= 0:
                    res, pos = False, 0
                elif (adv - x10) * pos <= 0:
                    res, pos = (x10 - e) * pos > 0, 0
            if not pos:
                if s.H[i] > hi:
                    pos, e, n0 = 1, hi, N[i - 1]
                elif s.L[i] < lo:
                    pos, e, n0 = -1, lo, N[i - 1]
        return res, pos

    @staticmethod
    def account_size(equity, base):
        """The Turtles' reduction rule: every loss of 10% of the traded size cuts the traded size by 20%."""
        size, lost, k = base, base - equity, 0
        while lost >= 0.1 * size - 1e-9 and size > base * 0.01:
            lost -= 0.1 * size; size *= 0.8; k += 1
        return size, k

    def plan(self, ctx, me):
        out, year = [], time.gmtime(ctx.now).tm_year
        if me.mem.get("year") != year:                       # restored at the start of each year
            me.mem.update(year=year, base=me.equity)
        size, cuts = self.account_size(me.equity, me.mem["base"])
        me.mem["cuts"] = cuts
        used = {d: sum(len(p.units) for p in me.pos.values() if p.side == d) for d in (1, -1)}
        for k, s in ctx.s.items():
            if s.n < 80:
                continue
            Ns = wilder(true_range(s), 20); N = Ns[-1]; p = me.pos.get(k); x = 10 if self.system == 1 else 20
            if p:
                lvl = s.L[-x:].min() if p.side > 0 else s.H[-x:].max()
                for u in p.units:
                    if (lvl - u.stop) * p.side > 0:
                        out.append(Order(k, "set_stop", stop=float(lvl), tag=u.tag, why=f"the {x}-day {'low' if p.side > 0 else 'high'} is now the exit"))
                continue
            days, note = (55, "55-day breakout") if self.system == 2 else (20, "20-day breakout")
            if self.system == 1:
                w, live = self.won_last(s, Ns)
                if live:
                    days, note = 55, "55-day failsafe: a 20-day breakout is already running"
                elif w:
                    days, note = 55, "55-day failsafe: the last 20-day breakout won, so the next is skipped"
            for d in (1, -1):
                room = min(self.group_limit, self.total_limit) - used[d]
                lvl = s.H[-days:].max() if d > 0 else s.L[-days:].min()
                if room < 1 or lvl - d * 2 * N <= 0:
                    continue
                per = .01 / N * size / me.equity                    # share of the account per unit of price: a move of N is 1%
                q = per * lvl
                out.append(Order(k, "enter", d, "stop", float(lvl), float(q), stop=float(lvl - d * 2 * N), tag="u1", beyond=True, why=note,
                                 ladder=dict(step=float(N / 2), per_price=float(per), stop_dist=float(2 * N), raise_=float(N / 2), left=self.max_units - 1, why="price moved half N in favour"),
                                 facts={"N (20-day average range)": float(N), f"{days}-day level": float(lvl), "account size used": pct(size / me.equity)}))
        return out

    def allow(self, eng, sid, symbol, side):
        n = sum(len(p.units) for p in eng.acct[sid].pos.values() if p.side == side)
        lim = min(self.group_limit, self.total_limit)
        return f"the Turtles' limit of {lim} units in one direction is reached" if n >= lim else None

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 80:
                continue
            Ns = wilder(true_range(s), 20)
            days, c = 55, []
            if self.system == 1:
                w, live = self.won_last(s, Ns); days = 55 if live or w else 20
                c.append(("Last 20-day breakout", "still running" if live else "none yet" if w is None else "won" if w else "lost", "after a loss 20 days, else 55", None))
            hi, lo = s.H[-days:].max(), s.L[-days:].min(); up, dn = 100 * (hi / s.price - 1), 100 * (lo / s.price - 1)
            c += [(f"To the {days}-day high", f"{up:+.1f}%", "0% buys", up <= 0), (f"To the {days}-day low", f"{dn:+.1f}%", "0% sells", dn >= 0), ("N", pct(Ns[-1] / s.price), "daily range, sets the size", None)]
            near = min(up, -dn)
            out.append((near, row(k, c, state="in a trade" if k in me.pos else "orders resting on both sides")))
        out = [r for _, r in sorted(out, key=lambda x: x[0])]
        return out


_T = dict(idea="Follow breakouts. Risk little on each one, add to winners, and let a few long trends pay for many small losses.",
          stop="2N from the entry. N is the 20-day average true range. After each added unit, every earlier stop moves up by half N.",
          manage="Adds one unit each time price moves half N from the last fill, up to 4 units per coin.",
          size="One unit loses 1% of the account per 1N move. At most 10 units in one direction. The account size used is fixed each January: gains do not enlarge it within the year, and every 10% loss cuts it by 20%.",
          open="All coins count as loosely correlated (10-unit limit). At the turn of the year the size restarts from current equity; Dennis set it by judgement.")


class TurtlesS1(Turtles):
    id, name, short, system = "turtle-1", "Turtles, System 1", "Turtle S1", 1
    card = {**_T, "signal": "Price breaks the highest high or lowest low of the last 20 days. The signal is skipped when the last 20-day breakout was a winner; then the 55-day break is used.",
            "entry": "A resting stop order one tick beyond the level, long and short.", "exit": "All units leave when price breaks the opposite 10-day extreme.", "sources": Turtles.SRC}


class TurtlesS2(Turtles):
    id, name, short, system = "turtle-2", "Turtles, System 2", "Turtle S2", 2
    card = {**_T, "signal": "Price breaks the highest high or lowest low of the last 55 days. Every breakout is taken.",
            "entry": "A resting stop order one tick beyond the level, long and short.", "exit": "All units leave when price breaks the opposite 20-day extreme.", "sources": Turtles.SRC}


# ------------------------------------------------------------------------------------------------ Seykota
class SeykotaCross(Proven):
    id, name, short, owner, side = "seykota-cross", "Seykota, average crossover", "Seykota Cross", "Ed Seykota", "long only"
    fast, slow, heat, mult = 15, 150, .10, 5
    need = {"1d": 499}
    card = dict(idea="Be long while the short-term average is above the long-term one, otherwise be out.",
                signal="The 15-day exponential average crosses above the 150-day one, on daily closes.",
                entry="Market order right after the close.", stop="None. The source describes no stop.", manage="Nothing is changed while the averages stay crossed.",
                exit="The 15-day average falls below the 150-day one.", size="Heat x account / (5 x average true range), with 10% heat split evenly over the coins.",
                open="His example trades one market, so the 10% heat is split over all coins. 20-day average true range. It waits for a fresh cross instead of joining a running trend.",
                sources=[("Seykota's Exponential Average Crossover project", "http://www.seykota.com/tribe/TSP/EA/index.htm")])

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < self.slow + 20:
                continue
            f, g = ema(s.C, self.fast), ema(s.C, self.slow); p = me.pos.get(k)
            if p and f[-1] < g[-1]:
                out.append(Order(k, "close", why="the averages crossed down"))
            if not p and f[-1] > g[-1] and f[-2] <= g[-2]:
                a = wilder(true_range(s), 20)[-1]
                out.append(Order(k, "enter", 1, qty=float(self.heat / len(ctx.s) * s.price / (self.mult * a)), why="the averages crossed up",
                                 facts={"15-day average": float(f[-1]), "150-day average": float(g[-1]), "average true range": float(a)}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n >= self.slow + 20:
                f, g = ema(s.C, self.fast)[-1], ema(s.C, self.slow)[-1]
                out.append(row(k, [("15-day vs 150-day average", f"{100 * (f / g - 1):+.1f}%", "crosses above 0%", f > g)], "long",
                               "in a trade" if k in me.pos else "already above: waits for a fresh cross" if f > g else "below"))
        return out


class SeykotaSR(Proven):
    id, name, short, owner = "seykota-breakout", "Seykota, support and resistance", "Seykota S/R", "Ed Seykota"
    slow, fast, heat = 140, 20, .05
    need = {"1d": 499}
    card = dict(idea="Trade 20-day breaks, but only in the direction of the 140-day trend.",
                signal="The trend is up once price trades above the 140-day high, and down once it trades below the 140-day low.",
                entry="In an up-trend: a resting buy stop just above the 20-day high. Mirror image for shorts.", stop="Just beyond the opposite 20-day line.",
                manage="The stop follows the 20-day line after every close, and only tightens.", exit="The 20-day stop is hit.",
                size="Risk budget / distance between entry and stop.", open="Risk budget = 5% of the account, split evenly over the coins.",
                sources=[("Seykota's Support and Resistance project", "http://www.seykota.com/tribe/TSP/SR/index.htm")])

    def trend(self, s):
        tr = 0
        for i in range(self.slow, s.n):
            if s.H[i] > s.H[i - self.slow:i].max():
                tr = 1
            elif s.L[i] < s.L[i - self.slow:i].min():
                tr = -1
        return tr

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < self.slow + 1:
                continue
            hi, lo, p = s.H[-self.fast:].max(), s.L[-self.fast:].min(), me.pos.get(k)
            if p:
                out.append(Order(k, "set_stop", stop=float(lo if p.side > 0 else hi), why="follows the 20-day line")); continue
            d = self.trend(s)
            if d:
                e, st = (hi, lo) if d > 0 else (lo, hi)
                out.append(Order(k, "enter", d, "stop", float(e), float(self.heat / len(ctx.s) * e / abs(e - st)), stop=float(st), beyond=True,
                                 why=f"20-day break with the 140-day {'up' if d > 0 else 'down'}-trend", facts={"20-day high": float(hi), "20-day low": float(lo)}))
        return out

    def watch(self, ctx, me):
        n = {1: "up", -1: "down", 0: "none yet"}
        out = []
        for k, s in ctx.s.items():
            if s.n > self.slow:
                d = self.trend(s); hi, lo = s.H[-self.fast:].max(), s.L[-self.fast:].min(); lv = hi if d >= 0 else lo; g = 100 * (lv / s.price - 1)
                out.append(row(k, [("140-day trend", n[d], "up or down", d != 0), (f"To the 20-day {'high' if d >= 0 else 'low'}", f"{g:+.1f}%", "0%", d and g * d <= 0)], {1: "long", -1: "short", 0: ""}[d], "in a trade" if k in me.pos else "order resting" if d else "waits for a trend"))
        return out


# ------------------------------------------------------------------------------------------------ Brandt
class Brandt(Proven):
    id, name, short, owner, universe = "brandt", "Peter Brandt, chart patterns", "Brandt", "Peter Brandt", "liquid"
    risk = .006
    card = dict(idea="Trade breakouts from long, clean chart patterns with a flat boundary, and get rid of trades that do not work at once.",
                signal="A rectangle or right-angle triangle of 28 to 120 days with at least 3 touches of the flat side.",
                entry="A resting stop order half an average true range beyond the boundary. Two halves: a trading part and a position part.",
                stop="Last Day Rule: the breakout day's low, if at least half of that day's bar is still inside the boundary; otherwise the low of the last full day inside the pattern (mirror image for shorts).",
                manage="Trading part: 3-day trailing stop from the start, stop to entry after a gain of 1R. Position part: 3-day trailing stop after 70% of the target.",
                exit="Trading part: at the pattern's height, or stopped. Position part: stopped, or when the 8-day average turns and a full bar closes beyond it.",
                size="0.6% of the account at risk, half in each part.",
                open="His eye for quality is not reproduced: code finds the patterns. Pattern lengths, the 3 touches, break-even at 1R and the 0.6% are my settings.",
                sources=[("Brandt on the Last Day Rule", "https://peterlbrandt.com/wp-content/uploads/2016/03/3-Day-Trailing-Stop-Rule-3DTSR.pdf"),
                         ("The 3-day trailing stop explained", "https://www.tradingview.com/chart/KC1!/qS4qmfJ0-Education-Three-Day-Trailing-Stop-Rule-3DTSR")])

    @staticmethod
    def pattern(s, d, atr):
        """The best flat boundary on the breakout side -> (boundary, height, days) or None."""
        A, B = (s.H, s.L) if d > 0 else (-s.L, -s.H)
        best = None
        for W in (28, 42, 60, 90, 120):
            if s.n < W + 5:
                continue
            a, b = A[-W:], B[-W:]
            top = np.sort(a)[-2]; ht = top - b.min(); tol = max(.12 * ht, .5 * atr)
            if ht < 3 * atr or ht > 12 * atr or a.max() > top + tol:
                continue
            t = np.flatnonzero(a >= top - tol)
            touches = 1 + int((np.diff(t) >= 4).sum()) if len(t) else 0
            th = [b[i * W // 3:(i + 1) * W // 3].min() for i in range(3)]
            if touches >= 3 and t[-1] - t[0] >= W // 2 and (abs(th[2] - th[0]) <= .25 * ht or th[0] < th[1] < th[2]) and a[-1] <= top:
                best = (d * float(top), float(ht), W)
        return best

    @staticmethod
    def three_day(s, i0, d):
        """High day; then a close beyond its low is the set-up day; the set-up day's low is the stop."""
        H, L, C = (s.H, s.L, s.C) if d > 0 else (-s.L, -s.H, -s.C)
        hd, st = i0, None
        for i in range(i0, s.n):
            if H[i] >= H[hd]:
                hd, st = i, None
            elif st is None and C[i] < L[hd]:
                st = L[i]
        return None if st is None else d * float(st)

    @staticmethod
    def last_day_stop(s, i0, d, bd):
        """i0 = the breakout day. At least half of the bar inside the boundary: its own extreme. Otherwise the last full day inside."""
        hi, lo = s.H[i0], s.L[i0]
        inside = ((bd - lo) if d > 0 else (hi - bd)) / ((hi - lo) or 1e-12)
        if inside >= .5:
            return float(lo if d > 0 else hi)
        for j in range(i0 - 1, max(i0 - 30, -1), -1):
            if (s.H[j] <= bd) if d > 0 else (s.L[j] >= bd):
                return float(s.L[j] if d > 0 else s.H[j])
        return float(lo if d > 0 else hi)

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 60:
                continue
            a = wilder(true_range(s), 20)[-1]; p = me.pos.get(k)
            if p:
                d = p.side; i0 = int(np.searchsorted(s.D, p.t // DAY))
                if i0 >= s.n:
                    continue
                bd, ht = p.meta["boundary"], p.meta["height"]
                far = max if d > 0 else min
                ldr, t3 = self.last_day_stop(s, i0, d, bd), self.three_day(s, i0, d)
                best = (s.H[i0:].max() - bd) if d > 0 else (bd - s.L[i0:].min())
                m8, m8p = sma(s.C, 8), sma(s.C, 8, 1)
                for u in p.units:
                    st, why = u.stop, ""
                    if (ldr - st) * d > 0:
                        st, why = ldr, "Last Day Rule"
                    if u.tag == "trading":
                        if t3 is not None and (t3 - st) * d > 0:
                            st, why = t3, "3-day trailing stop"
                        if (s.C[-1] - u.price) * d >= abs(u.price - p.meta["stop0"]) and (u.price - st) * d > 0:
                            st, why = u.price, "stop to entry after 1R"
                    else:
                        if t3 is not None and best >= .7 * ht and (t3 - st) * d > 0:
                            st, why = t3, "3-day trailing stop after 70% of the target"
                        if (s.C[-1] - u.price) * d > 0 and (m8 - m8p) * d < 0 and ((s.H[-1] if d > 0 else s.L[-1]) - m8) * d < 0:
                            x = float(s.L[-1] if d > 0 else s.H[-1])
                            if (x - st) * d > 0:
                                st, why = x, "the 8-day average turned and a full bar closed beyond it"
                    if st != u.stop:
                        out.append(Order(k, "set_stop", stop=float(far(st, u.stop)), tag=u.tag, why=why))
                continue
            for d in (1, -1):
                f = self.pattern(s, d, a)
                if not f:
                    continue
                bd, ht, W = f; e = bd + d * .5 * a; st = float(s.L[-1] if d > 0 else s.H[-1])
                if (e - st) * d < .5 * a or st <= 0 or (s.price - e) * d > 0:
                    continue
                q = self.risk / 2 * e / abs(e - st)
                m = dict(boundary=bd, height=ht, stop0=st, days=W)
                for tag, tg in (("trading", bd + d * ht), ("position", None)):
                    out.append(Order(k, "enter", d, "stop", float(e), float(q), stop=st, target=tg if tg is None or tg > 0 else None, tag=tag, meta=m, part=.5,
                                     why=f"{W}-day pattern, {'upper' if d > 0 else 'lower'} boundary {bd:.6g}", facts={"pattern length (days)": W, "boundary": bd, "height": ht}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 60:
                continue
            a = wilder(true_range(s), 20)[-1]
            f = [(d, self.pattern(s, d, a)) for d in (1, -1)]
            c = [(f"Pattern with a flat {'top' if d > 0 else 'bottom'}", f"{x[2]} days at {x[0]:.6g}" if x else "none", "28 to 120 days, 3 touches", bool(x)) for d, x in f]
            out.append(row(k, c, "", "in a trade" if k in me.pos else "pattern found" if any(x for _, x in f) else "no pattern"))
        return sorted(out, key=lambda r: -r["passed"])


# ------------------------------------------------------------------------------------------------ Kullamagi
class Kullamagi(Proven):
    id, name, short, owner, universe, every = "kullamagi", "Kristjan Kullamägi, momentum", "Kullamägi", "Kristjan Kullamägi", "liquid", "1h"
    need = {"1d": 260, "1h": 60}
    risk, max_pos, trail, top = .005, .25, 10, .90
    card = dict(idea="Buy the strongest movers when they break out of a tight rest, keep losses tiny, and let the winners run on a moving average.",
                signal="Breakout: a run of 30%+ within 3 months, then 2 weeks to 2 months of orderly rest with higher lows. Parabolic short: up 50%+ within 5 days with 3 up days in a row.",
                entry="Breakout: a buy stop at the opening-range high as the range breaks. Parabolic short: a sell stop at the opening-range low.",
                stop="The low of the day (high of the day for shorts), never wider than the average daily range.",
                manage="After 4 days in profit: sell a third and move the stop to the entry.", exit="The rest leaves on a daily close under the 10-day average. Shorts cover at the 10-day and 20-day averages.",
                size="0.5% of the account at risk, at most 25% of the account per coin.",
                open="Opening range = first hour after 00:00 UTC. He scans the top 1-2% of stocks; here it is the top 10% of the coin list over 30, 90 or 180 days. His third setup, the episodic pivot, needs a news flag that you set on the Desk page. The 0.5% risk is my setting.",
                sources=[("His own page: 3 timeless setups", "https://qullamaggie.com/my-3-timeless-setups-that-have-made-me-tens-of-millions/")])

    def strong(self, ctx):
        """Coins in the top 10% of the list over 30, 90 or 180 days."""
        out = set()
        for n in (30, 90, 180):
            r = {k: s.C[-1] / s.C[-1 - n] - 1 for k, s in ctx.s.items() if s.n > n}
            if r:
                cut = np.quantile(list(r.values()), self.top)
                out |= {k for k, v in r.items() if v >= cut}
        return out

    def parts(self, s):
        hd = int(np.argmax(s.H[-60:])); rest = 59 - hd
        run = s.H[-60:].max() / s.L[max(0, s.n - 60 + hd - 60):s.n - 60 + hd + 1].min() - 1
        rng = lambda n: s.H[-n:].max() - s.L[-n:].min()
        return run, rest, s.L[-5:].min() > s.L[-15:].min(), s.C[-1] > sma(s.C, 20), rng(8) < .6 * rng(max(rest, 16))

    def plan(self, ctx, me):
        out, strong = [], self.strong(ctx)
        for k, s in ctx.s.items():
            if s.n < 95:
                continue
            p = me.pos.get(k); m10, m20 = sma(s.C, 10), sma(s.C, 20); adr = float(np.mean(s.H[-20:] / s.L[-20:] - 1)); T = s.day
            if p:
                if p.side > 0:
                    age = ctx.now // DAY - p.t // DAY
                    if ctx.day_closed and s.C[-1] < sma(s.C, self.trail) and age >= 1:
                        out.append(Order(k, "close", why=f"daily close under the {self.trail}-day average"))
                    elif age >= 4 and not p.meta.get("sold") and s.price > p.entry:
                        out += [Order(k, "partial", qty=1 / 3, meta=dict(sold=True), why="4 days in profit: sell a third"), Order(k, "set_stop", stop=p.entry, tag="*", why="stop to entry")]
                continue
            if T is None or T["hours"] < 1:
                continue
            vol50 = np.mean(s.V[-50:]); run, rest, hl, above, tight = self.parts(s)
            brk = run >= .30 and k in strong and 10 <= rest <= 45 and hl and above and tight
            ep = bool(ctx.extras.get("news", {}).get(k)) and s.price / s.C[-1] - 1 >= .10 and T["vol"] >= 2 * vol50 * T["hours"] / 24 and s.C[-1] / s.C[-90] - 1 < .3
            if brk or ep:
                e = max(T["first_high"], s.H[-10:].max()) if brk else max(T["first_high"], T["high"]); st = T["low"]
                if 0 < e / st - 1 <= adr and s.price <= e:
                    out.append(Order(k, "enter", 1, "stop", float(e), float(min(self.max_pos, self.risk * e / (e - st))), stop=float(st), why="breakout from a rest" if brk else "episodic pivot",
                                     facts={"run before the rest": pct(run), "days of rest": rest, "average daily range": pct(adr)})); continue
            if s.C[-1] / s.C[-6] - 1 >= .5 and (np.diff(s.C[-4:]) > 0).all():
                e, st = T["first_low"], T["high"]
                if s.price >= e and st > e:
                    q = min(self.max_pos, self.risk * e / (st - e)) / 2
                    for tag, tg in (("to 10-day", m10), ("to 20-day", m20)):
                        if tg < e:
                            out.append(Order(k, "enter", -1, "stop", float(e), float(q), stop=float(st), target=float(tg), tag=tag, part=.5, why="parabolic short",
                                             facts={"5-day move": pct(s.C[-1] / s.C[-6] - 1)}))
        return out

    def watch(self, ctx, me):
        out, strong = [], self.strong(ctx)
        for k, s in ctx.s.items():
            if s.n < 95:
                continue
            run, rest, hl, above, tight = self.parts(s)
            out.append(row(k, [("Run before the rest", pct(run, 0), "30% or more", run >= .3), ("Among the strongest 10%", "yes" if k in strong else "no", "yes", k in strong),
                               ("Days of rest", rest, "10 to 45", 10 <= rest <= 45), ("Higher lows", "yes" if hl else "no", "yes", hl), ("Above the 20-day average", "yes" if above else "no", "yes", above),
                               ("Range tightening", "yes" if tight else "no", "yes", tight)], "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


# ------------------------------------------------------------------------------------------------ Minervini
class Minervini(Proven):
    risk_sized = True
    id, name, short, owner, universe, every, side = "minervini", "Mark Minervini, volatility contraction", "Minervini", "Mark Minervini", "liquid", "1h", "long only"
    need = {"1d": 400, "1h": 60}
    risk, max_pos = .0125, .25
    card = dict(idea="Only buy coins already in a strong uptrend, at the moment a tightening range breaks on volume.",
                signal="All 8 trend-template tests, then a contraction: each pullback smaller than the last while volume dries up.",
                entry="Market order when price clears the 15-day high (at most 5% above it) on 24-hour volume at least 50% above average.",
                stop="Under the 5-day low, never more than 8% away.", manage="At +3R: sell half and move the stop to the entry.", exit="The rest leaves on a daily close under the 50-day average.",
                size="1.25% of the account at risk, scaled from 25% to 100% by the last 4 trades (bigger only after wins). At most 25% of the account per coin.",
                open="The contraction is measured over three 15-day windows. Selling half at 3R, the 50-day exit and the 4-trade scale are my settings. Relative strength is a 126-day return rank within the coin list.",
                sources=[("The 8-point trend template", "https://www.chartmill.com/documentation/stock-screener/technical-analysis-trading-strategies/496-Mark-Minervini-Trend-Template-A-Step-by-Step-Guide-for-Beginners"),
                         ("Trend template, all thresholds", "https://www.mql5.com/en/articles/22790")])

    def tests(self, ctx, k):
        s = ctx.s[k]
        if s.n < 253:
            return None
        a, b, c, c0, x = sma(s.C, 50), sma(s.C, 150), sma(s.C, 200), sma(s.C, 200, 22), s.C[-1]
        rs = {j: q.C[-1] / q.C[-127] - 1 for j, q in ctx.s.items() if q.n > 127}
        rank = float(np.mean([v <= rs[k] for v in rs.values()]))
        lo, hi = s.L[-252:].min(), s.H[-252:].max()
        return [("Price above the 150 and 200-day averages", f"{100 * (x / max(b, c) - 1):+.0f}%", "above 0%", x > b and x > c), ("150-day above the 200-day", f"{100 * (b / c - 1):+.1f}%", "above 0%", b > c),
                ("200-day rising for a month", f"{100 * (c / c0 - 1):+.1f}%", "above 0%", c > c0), ("50-day above both", f"{100 * (a / max(b, c) - 1):+.1f}%", "above 0%", a > b and a > c),
                ("Price above the 50-day", f"{100 * (x / a - 1):+.0f}%", "above 0%", x > a), ("Above the yearly low", f"{100 * (x / lo - 1):+.0f}%", "30% or more", x >= 1.3 * lo),
                ("Below the yearly high", f"{100 * (x / hi - 1):+.0f}%", "within 25%", x >= .75 * hi), ("Relative strength rank", f"{100 * rank:.0f}", "70 or more", rank >= .7)]

    @staticmethod
    def contraction(s):
        dep = [1 - s.L[s.n - 15 * (i + 1):s.n - 15 * i].min() / s.H[s.n - 15 * (i + 1):s.n - 15 * i].max() for i in (2, 1, 0)]
        return dep, dep[2] < dep[1] < dep[0] and s.V[-6:-1].mean() < s.V[-51:-1].mean()

    def plan(self, ctx, me):
        out = []; last = me.closed[-4:]
        size = float(np.clip(.5 + .25 * sum(np.sign(t["r"]) for t in last), .25, 1))
        for k, s in ctx.s.items():
            p = me.pos.get(k)
            if p:
                if ctx.day_closed and s.C[-1] < sma(s.C, 50):
                    out.append(Order(k, "close", why="daily close under the 50-day average"))
                elif not p.meta.get("sold") and s.price >= p.entry + 3 * (p.entry - p.meta["stop0"]):
                    out += [Order(k, "partial", qty=.5, meta=dict(sold=True), why="+3R: sell half into strength"), Order(k, "set_stop", stop=p.entry, tag="*", why="stop to entry")]
                continue
            t = self.tests(ctx, k)
            if not t or not all(x[3] for x in t):
                continue
            dep, ok = self.contraction(s)
            pivot, v24 = s.H[-15:].max(), s.v[-24:].sum()
            if ok and pivot < s.price <= pivot * 1.05 and v24 >= 1.5 * s.V[-50:].mean():
                st = max(s.L[-5:].min(), s.price * .92)
                out.append(Order(k, "enter", 1, qty=float(min(self.max_pos, self.risk * size * s.price / (s.price - st))), stop=float(st), why=f"contraction {', '.join(pct(x, 0) for x in dep)} broke on volume",
                                 facts={"pivot": float(pivot), "24h volume vs average": f"{v24 / s.V[-50:].mean():.1f}x", "size scale": pct(size, 0)}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            t = self.tests(ctx, k)
            if not t:
                continue
            dep, ok = self.contraction(s)
            t = t + [("Contraction with drying volume", ", ".join(pct(x, 0) for x in dep), "each smaller", ok), ("Price clears the 15-day high", f"{100 * (s.price / s.H[-15:].max() - 1):+.1f}%", "0% to 5%", 0 < s.price / s.H[-15:].max() - 1 <= .05)]
            out.append(row(k, t, "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


# ------------------------------------------------------------------------------------------------ Raschke
class RaschkeGrail(Proven):
    id, name, short, owner = "raschke-grail", "Linda Raschke, Holy Grail", "Raschke Grail", "Linda Raschke"
    risk, max_pos = .01, .3
    card = dict(idea="In a strong trend, buy the first pullback to the 20-day average (sell the first bounce in a downtrend).",
                signal="The 14-day ADX is above 30 and rising, then price pulls back to the 20-day exponential average.",
                entry="A resting stop order beyond the high of the day that touched the average (low, for shorts).", stop="At the newly formed swing low (high, for shorts).",
                manage="Half leaves at the earlier swing extreme. The rest trails the 3-day low or high.", exit="Target for one half, trailing stop for the other.",
                size="1% of the account at risk, at most 30% of the account per coin.",
                open="The order stays for 2 days. 'First pullback' = no touch in the 5 days before. The 3-day trail and the 1% risk are my settings.",
                sources=[("Raschke's buy rules, restated", "https://therighttrader.com/learn/trading-strategies/holy-grail-setup"), ("Rule summary", "https://www.ebc.com/forex/holy-grail-trading-setup")])

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 80:
                continue
            p = me.pos.get(k)
            if p:
                if any(u.tag == "runner" for u in p.units) and p.t // DAY < s.D[-1]:
                    out.append(Order(k, "set_stop", stop=float(s.L[-3:].min() if p.side > 0 else s.H[-3:].max()), tag="runner", why="3-day trail"))
                continue
            x, up, dn = adx(s); e = ema(s.C, 20)
            for j in (1, 2):
                i = s.n - j
                if not (x[i - 1] > 30 and x[i - 1] > x[i - 3]):
                    continue
                d = 1 if up[i - 1] > dn[i - 1] else -1
                tch = (s.L <= e) if d > 0 else (s.H >= e)
                if tch[i] and not tch[i - 5:i].any():
                    lv = float(s.H[i] if d > 0 else s.L[i]); st = float(s.L[i:].min() if d > 0 else s.H[i:].max()); tg = float(s.H[i - 15:i].max() if d > 0 else s.L[i - 15:i].min())
                    if (lv - st) * d > 0 and (tg - lv) * d > 0 and (s.price - lv) * d < 0:
                        q = min(self.max_pos, self.risk * lv / abs(lv - st)) / 2
                        f = {"ADX": round(float(x[i - 1]), 1), "20-day average": float(e[i])}
                        out += [Order(k, "enter", d, "stop", lv, float(q), stop=st, target=tg, tag="half", beyond=True, part=.5, why="first pullback in a strong trend", facts=f),
                                Order(k, "enter", d, "stop", lv, float(q), stop=st, tag="runner", beyond=True, part=.5, why="first pullback in a strong trend", facts=f)]
                    break
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 80:
                continue
            x, up, dn = adx(s); e = ema(s.C, 20)[-1]
            d = 1 if up[-1] > dn[-1] else -1
            out.append(row(k, [("ADX (trend strength)", f"{x[-1]:.0f}", "above 30", x[-1] > 30), ("ADX rising", f"{x[-1] - x[-3]:+.1f}", "above 0", x[-1] > x[-3]),
                               ("Distance to the 20-day average", f"{100 * (s.price / e - 1):+.1f}%", "touches 0%", (s.L[-1] <= e) if d > 0 else (s.H[-1] >= e))], "long" if d > 0 else "short", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


class RaschkeSoup(Proven):
    id, name, short, owner, every = "raschke-soup", "Raschke and Connors, Turtle Soup", "Turtle Soup", "Linda Raschke and Larry Connors", "1h"
    need = {"1d": 120, "1h": 60}
    risk, max_pos = .005, .3
    card = dict(idea="Fade failed breakouts: when a new 20-day low is quickly rejected, the breakout sellers are trapped.",
                signal="Today makes a new 20-day low, and the previous 20-day low is at least 4 days old (mirror image for highs).",
                entry="A buy stop slightly above the previous 20-day low, good today only.", stop="Just under today's low.",
                manage="After the first day: the stop trails the previous day's low, and moves to the entry once in profit.", exit="The trailing stop.",
                size="0.5% of the account at risk, at most 30% of the account per coin.",
                open="The book's 5 to 10 ticks become 3% of the average daily range. The trail and the 0.5% risk are my settings.",
                sources=[("Turtle Soup buy rules", "https://technical.traders.com/tradersonline/display.asp?art=2414")])

    def setup(self, s, d):
        A = s.L[-20:] if d > 0 else -s.H[-20:]
        j = int(np.argmin(A)); old = float(d * A[j]); ext = s.day["low"] if d > 0 else s.day["high"]
        return old, 20 - j, ext

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 40:
                continue
            p = me.pos.get(k); a = wilder(true_range(s), 20)[-1]
            if p:
                if ctx.day_closed and ctx.now // DAY - p.t // DAY >= 1:
                    y = float(s.L[-1] if p.side > 0 else s.H[-1]); st = y
                    if (s.C[-1] - p.entry) * p.side > 0:
                        st = max(y, p.entry) if p.side > 0 else min(y, p.entry)
                    if (s.price - st) * p.side > 0:
                        out.append(Order(k, "set_stop", stop=st, tag="*", why="trails the previous day"))
                continue
            if s.day is None:
                continue
            for d in (1, -1):
                old, age, ext = self.setup(s, d)
                if age >= 4 and (old - ext) * d > 0:
                    e = old + d * .03 * a; st = ext - d * .01 * a
                    if (s.price - e) * d < 0:
                        out.append(Order(k, "enter", d, "stop", float(e), float(min(self.max_pos, self.risk * e / abs(e - st))), stop=float(st), why="failed 20-day break, today only",
                                         facts={"previous 20-day extreme": old, "its age (days)": age, "today's extreme": float(ext)}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 40 or s.day is None:
                continue
            for d in (1, -1):
                old, age, ext = self.setup(s, d)
                out.append(row(k, [(f"New 20-day {'low' if d > 0 else 'high'} today", f"{100 * (ext / old - 1):+.1f}%", "beyond 0%", (old - ext) * d > 0), ("Age of the previous one", f"{age} days", "4 or more", age >= 4)],
                               "long" if d > 0 else "short", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


# ------------------------------------------------------------------------------------------------ Kotegawa
class Kotegawa(Proven):
    risk_sized = True
    id, name, short, owner, universe, every, side = "kotegawa", "Takashi Kotegawa (BNF), rebound", "Kotegawa", "Takashi Kotegawa", "liquid", "1h", "long only"
    need = {"1d": 120, "1h": 60}
    risk, max_pos = .01, .3
    card = dict(idea="Buy liquid names after an extreme drop below their average, and sell the rebound.", signal="Price fell 20% to 35% below its 25-day average within the last day.",
                entry="Market order at the first hourly close above the last 6 hours' high.", stop="1.5 average daily ranges below the entry.", manage="None.", exit="Back at the 25-day average, or after 7 days.",
                size="1% of the account at risk, at most 30% of the account per coin.",
                open="His entry trigger and stop are not documented, so both are my settings. Drops down to 45% are accepted, because the low is often deeper than the entry.",
                sources=[("Kotegawa's 25-day average method", "https://www.ebc.com/forex/takashi-kotegawa-strategy-how-to-win-big-in-the-stock-market")])

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 40 or len(s.c) < 30:
                continue
            p = me.pos.get(k); m = sma(s.C, 25)
            if p:
                if ctx.now - p.t >= 7 * DAY:
                    out.append(Order(k, "close", why="7 days have passed"))
                elif s.price >= m:
                    out.append(Order(k, "close", why="back at the 25-day average"))
                continue
            a = wilder(true_range(s), 20)[-1]; deep = s.l[-24:].min() / m - 1
            if -.45 <= deep <= -.20 and s.price < .9 * m and s.price > s.h[-7:-1].max() and s.price - 1.5 * a > 0:
                out.append(Order(k, "enter", 1, qty=float(min(self.max_pos, self.risk * s.price / (1.5 * a))), stop=float(s.price - 1.5 * a), why=f"{pct(-deep, 0)} below the 25-day average, now turning up",
                                 facts={"25-day average": float(m), "deepest point": pct(deep)}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if s.n < 40 or len(s.c) < 30:
                continue
            m = sma(s.C, 25); deep = s.l[-24:].min() / m - 1; top = s.h[-7:-1].max()
            out.append(row(k, [("Lowest point vs the 25-day average", pct(deep), "-20% to -45%", -.45 <= deep <= -.2), ("Above the last 6 hours' high", f"{100 * (s.price / top - 1):+.1f}%", "above 0%", s.price > top)], "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: float(r["checks"][0]["now"][:-1]))


# ------------------------------------------------------------------------------------------------ Carver
class Carver(Proven):
    id, name, short, owner = "carver", "Rob Carver, Starter System", "Carver", "Rob Carver"
    fast, slow, target_risk, stop_frac = 16, 64, .12, .5
    defaults = {"leverage": 3}
    card = dict(idea="A simple trend rule, sized by risk so that every market matters the same, with a wide trailing stop.",
                signal="The 16-day average of closes is above the 64-day average: long. Below: short.",
                entry="Market order right after the daily close.", stop="Trailing: half of the coin's yearly volatility away from the best close since the entry.",
                manage="The trailing gap is fixed at the entry. The size is not changed while the trade runs.",
                exit="A daily close beyond the trailing stop, or the averages cross the other way. After a stop, the same direction is not taken again until the averages have crossed.",
                size="12% x the coin's share of the account / its yearly volatility, so about 6% of that share is at risk.",
                open="The account is split evenly over the coins, without his diversification multiplier. Volatility over 252 days (or the coin's whole history, at least 64 days).",
                sources=[("Starter System rules, chapter summary", "https://the7circles.uk/leveraged-trading-3-the-starter-system/"), ("Starter System in code", "https://raposa.trade/blog/a-complete-starter-system-for-new-traders/"),
                         ("Carver's own yearly results", "https://qoppac.blogspot.com/2026/04/annual-performance-update-year-12.html")])

    def vol(self, s):
        r = np.diff(s.C[-253:]) / s.C[-253:][:-1]
        return float(np.std(r, ddof=1) * np.sqrt(365)) if len(r) >= 64 else None

    def plan(self, ctx, me):
        out, wait = [], me.mem.setdefault("stopped", {})
        n = max(1, sum(1 for s in ctx.s.values() if s.n > self.slow))
        for k, s in ctx.s.items():
            v = self.vol(s)
            if s.n <= self.slow or not v:
                continue
            f, g = sma(s.C, self.fast), sma(s.C, self.slow); d = 1 if f > g else -1
            if wait.get(k) and wait[k] != d:
                wait.pop(k)
            p = me.pos.get(k)
            if p:
                i0 = int(np.searchsorted(s.D, p.t // DAY))
                c = np.r_[p.entry, s.C[i0:]]
                line = (c.max() if p.side > 0 else c.min()) - p.side * p.meta["gap"]
                if d != p.side:
                    out.append(Order(k, "close", why="the averages crossed the other way"))
                elif (s.C[-1] - line) * p.side <= 0:
                    wait[k] = p.side
                    out.append(Order(k, "close", why="daily close beyond the trailing stop"))
                    continue
                else:
                    out.append(Order(k, "set_meta", meta={"line": float(line)})); continue
            if wait.get(k) == d:
                continue
            out.append(Order(k, "enter", d, qty=self.target_risk / v / n, meta={"gap": self.stop_frac * v * s.price, "line": s.price - d * self.stop_frac * v * s.price},
                             why=f"16-day average {'above' if d > 0 else 'below'} the 64-day average", facts={"yearly volatility": pct(v, 0), "trailing gap": pct(self.stop_frac * v, 0)}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            v = self.vol(s)
            if s.n > self.slow and v:
                f, g = sma(s.C, self.fast), sma(s.C, self.slow)
                w = me.mem.get("stopped", {}).get(k)
                out.append(row(k, [("16-day vs 64-day average", f"{100 * (f / g - 1):+.1f}%", "sets the side", None), ("Yearly volatility", pct(v, 0), "sets the size", None), ("Not waiting after a stop", "waiting" if w else "ready", "ready", not w)],
                               "long" if f > g else "short", "in a trade" if k in me.pos else "waits for a new cross" if w else ""))
        return out


TRADERS = [TurtlesS1, TurtlesS2, SeykotaCross, SeykotaSR, Brandt, Kullamagi, Minervini, RaschkeGrail, RaschkeSoup, Kotegawa, Carver]
