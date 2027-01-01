"""Claude's strategies. Every number was chosen on candles up to the end of 2023; the years after that were only looked at afterwards."""
from __future__ import annotations

import numpy as np

from .base import CLAUDE, DAY, Order, Strategy, atr_sma, row, sma

pct = lambda x, n=0: f"{100 * x:.{n}f}%"


class Mine(Strategy):
    group, label, owner = CLAUDE, "Claude", "Claude"


def yearly_vol(C, n):
    r = np.diff(C[-n - 1:]) / C[-n - 1:-1]
    return float(np.std(r, ddof=1) * np.sqrt(365))


def breakout_state(C, n):
    """+1 / -1 / 0. In on a close beyond the last n closes, out on a close beyond the opposite n/2 closes."""
    cur, x = 0, n // 2
    for i in range(n, len(C)):
        c = C[i]
        if cur > 0 and c < C[i - x:i].min() or cur < 0 and c > C[i - x:i].max():
            cur = 0
        if c > C[i - n:i].max():
            cur = 1
        elif c < C[i - n:i].min():
            cur = -1
    return cur


class Trend(Mine):
    id, name, short = "c-trend", "Three-speed trend", "3-Speed Trend"
    params = dict(speeds=(20, 55, 100), short=.5, target=.35, spread=.6, band=.02)
    need = {"1d": 499}
    lev_no_stop = 2
    portfolio = True
    defaults = {"max_gross_pct": 180, "leverage": 2}
    card = dict(idea="Nobody knows the best breakout length in advance, so I average three. Losing one of them costs a third of the position, not all of it.",
                signal="Daily closes beyond the last 20, 55 and 100 closes. Each speed votes long, short or flat.", entry="Market order right after the daily close, one third of the full size per vote.",
                stop="None at the exchange. Each speed leaves on its own.", manage="Position size follows volatility. It is only adjusted when it is off by more than 2% of the account.",
                exit="Each speed leaves on a close beyond the opposite extreme of half its length (10, 27 and 50 days).", size="35% yearly volatility target per coin, divided by the number of coins to the power 0.6. Shorts at half size.",
                open="", sources=[], evidence="trend")

    def score(self, s):
        v = [breakout_state(s.C, n) for n in self.p["speeds"]]; x = sum(v) / len(v)
        return v, x if x > 0 else x * self.p["short"]

    def target(self, ctx):
        ok = {k: s for k, s in ctx.s.items() if s.n > 100}; out = {}
        for k, s in ok.items():
            v, x = self.score(s); out[k] = (v, x * self.p["target"] / yearly_vol(s.C, 45) / len(ok) ** self.p["spread"])
        return out

    def plan(self, ctx, me):
        out = []
        self._t = T = self.target(ctx)
        for k, (v, w) in T.items():
            now = me.weight(k, ctx.s[k].price)
            if abs(w - now) > self.p["band"] or (w == 0 and now != 0) or w * now < 0:
                vote = " / ".join({1: "long", 0: "flat", -1: "short"}[x] for x in v)
                out.append(Order(k, "weight", 1 if w > 0 else -1 if w < 0 else 0, qty=abs(w), why=f"votes for 20 / 55 / 100 days: {vote}", facts={"target size": pct(w, 1), "size before": pct(now, 1)}))
        return out

    def watch(self, ctx, me):
        return [row(k, [(f"{n}-day vote", {1: "long", 0: "flat", -1: "short"}[x], "long or short", x != 0) for n, x in zip(self.p["speeds"], v)] + [("Target size", pct(w, 1), "information", None)], "long" if w > 0 else "short" if w < 0 else "",
                    "in a trade" if k in me.pos else "") for k, (v, w) in sorted(self.target(ctx).items(), key=lambda x: -abs(x[1][1]))]


class Rotation(Mine):
    id, name, short, side = "c-rotation", "Healthy-market rotation", "Rotation", "long only"
    params = dict(top=3, target=.45, band=.05)
    portfolio = True
    need = {"1d": 260}
    card = dict(idea="Hold the three strongest coins, but shrink as the whole market weakens instead of waiting for one on/off switch.",
                signal="Strength is the average of the 30, 60 and 90-day returns, each divided by the coin's volatility. A coin must be positive and above its 50-day average.",
                entry="Market orders right after the daily close.", stop="None. The market health score cuts the size.", manage="The size is only adjusted when it is off by more than 5% of the account.",
                exit="A coin leaves when it is no longer in the top 3 or closes below its 50-day average.", size="45% volatility target per coin, scaled by market health: Bitcoin above its 200-day average, above its 100-day average, and more than half of the coins above theirs, one third each.",
                open="", sources=[], evidence="rotation")

    def view(self, ctx):
        b = ctx.s.get("BTCUSDT")
        if not b or b.n < 200:
            return None
        ok = {k: s for k, s in ctx.s.items() if s.n >= 100}; st = {}
        breadth = np.mean([s.C[-1] > sma(s.C, 100) for s in ok.values()])
        health = (float(b.C[-1] > sma(b.C, 200)) + float(b.C[-1] > sma(b.C, 100)) + float(breadth > .5)) / 3
        for k, s in ok.items():
            v = yearly_vol(s.C, 30); m = sum((s.C[-1] / s.C[-1 - n] - 1) / (v * np.sqrt(n / 365)) for n in (30, 60, 90)) / 3
            st[k] = (float(m), bool(m > 0 and s.C[-1] > sma(s.C, 50)), v)
        top = [k for k in sorted(st, key=lambda x: -st[x][0]) if st[k][1]][:self.p["top"]]
        return health, breadth, st, top, {k: min(1, self.p["target"] / st[k][2]) / self.p["top"] ** .75 * health for k in top}

    def plan(self, ctx, me):
        x = self.view(ctx)
        if not x:
            return []
        health, _, st, top, w = x; out = []
        for k in sorted(set(top) | set(me.pos)):
            if k not in ctx.s:
                continue
            t, now = w.get(k, 0.0), me.weight(k, ctx.s[k].price)
            if abs(t - now) > self.p["band"] or (t == 0 and now > 0):
                out.append(Order(k, "weight", 1 if t else 0, qty=t, why=f"rank {top.index(k) + 1}, market health {pct(health)}" if t else "no longer in the top 3" if health else "market health is 0",
                                 facts={"strength": round(st[k][0], 2) if k in st else None, "market health": pct(health), "target size": pct(t, 1)}))
        return out

    def watch(self, ctx, me):
        x = self.view(ctx)
        if not x:
            return []
        h, br, st, top, w = x; rk = sorted(st, key=lambda k: -st[k][0])
        return [row(k, [("Strength", f"{st[k][0]:+.2f}", "above 0", st[k][0] > 0), ("Above its 50-day average", "yes" if ctx.s[k].C[-1] > sma(ctx.s[k].C, 50) else "no", "yes", ctx.s[k].C[-1] > sma(ctx.s[k].C, 50)),
                        ("Rank", i + 1, "1 to 3", k in top), ("Market health", pct(h), "above 0%", h > 0)], "long", "in a trade" if k in me.pos else "") for i, k in enumerate(rk)]


class Shock(Mine):
    risk_sized = True
    id, name, short, every = "c-shock", "Shock breakout", "Shock", "1h"
    params = dict(size=3, vol=3, risk=.01)
    need = {"1d": 80, "1h": 175}
    card = dict(idea="A violent hour on heavy volume that breaks a month-long range often starts a move. Hold for days, so that costs stay small beside it.",
                signal="An hourly candle with 3 times the normal range and 3 times the normal volume closes beyond the 20-day extreme, on the right side of the 50-day average.", entry="Market order right after that hour.",
                stop="One average daily range (20 days) from the entry.", manage="At +3R a third is sold. The stop follows the 5-day low (high for shorts).", exit="The trailing stop, or after 15 days.",
                size="1% of the account at risk, at most 30% per coin.", open="", sources=[], evidence="shock")

    def look(self, s):
        if s.n < 60 or len(s.c) < 170:
            return None
        rg = s.h - s.l; a, v = rg[-1] / rg[-169:-1].mean(), s.v[-1] / max(s.v[-169:-1].mean(), 1e-12)
        return a, v, s.H[-20:].max(), s.L[-20:].min(), sma(s.C, 50), s.c[-1], s.c[-2]

    def plan(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            p = me.pos.get(k)
            if p:
                if ctx.now - p.t >= 15 * DAY:
                    out.append(Order(k, "close", why="15 days have passed")); continue
                if ctx.day_closed:
                    out.append(Order(k, "set_stop", stop=float(s.L[-5:].min() if p.side > 0 else s.H[-5:].max()), tag="*", why="follows the 5-day extreme"))
                continue
            x = self.look(s)
            if not x or x[0] <= self.p["size"] or x[1] <= self.p["vol"]:
                continue
            a, v, hi, lo, m, c, c0 = x; d = 1 if c > hi and c > m and c0 <= hi else -1 if c < lo and c < m and c0 >= lo else 0
            if d:
                r = atr_sma(s, 20); q = min(.3, self.p["risk"] * c / r); f = {"range vs normal": f"{a:.1f}x", "volume vs normal": f"{v:.1f}x", "20-day extreme": float(hi if d > 0 else lo)}
                out += [Order(k, "enter", d, qty=q * w, stop=c - d * r, target=(c + d * 3 * r) if tg else None, tag=tag, part=w, why="a violent hour broke the 20-day range", facts=f) for tag, w, tg in (("third", 1 / 3, True), ("rest", 2 / 3, False)) if c + d * 3 * r > 0 or not tg]
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            x = self.look(s)
            if x:
                a, v, hi, lo, m, c, _ = x; d = 1 if c > m else -1
                g = 100 * (c / (hi if d > 0 else lo) - 1)
                out.append(row(k, [("Range vs normal", f"{a:.1f}x", "above 3x", a > 3), ("Volume vs normal", f"{v:.1f}x", "above 3x", v > 3), (f"Beyond the 20-day {'high' if d > 0 else 'low'}", f"{g:+.1f}%", "above 0%" if d > 0 else "below 0%", g * d > 0)], "long" if d > 0 else "short", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


HOUSE = [Trend, Rotation, Shock]
