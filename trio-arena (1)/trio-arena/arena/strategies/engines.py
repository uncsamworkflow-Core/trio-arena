"""Three Engines, its dip engine alone, and a control. Rules frozen on 28 December 2026, before the 32-coin exam was opened. Do not tune them here.

All three decide on closed hourly candles. They need about 10,000 hourly candles per coin (see the brief: three small changes in store.py and runner.py).
"""
from __future__ import annotations

import hashlib

import numpy as np

from .base import BASE, CLAUDE, Order, Strategy, row

pct = lambda x, n=0: f"{100 * x:.{n}f}%"
HOUR = 3600
# Fixed on 28 December 2026: the 14 majors plus the 16 exam coins that were still trading. Do not swap coins later.
COINS = [x + "USDT" for x in "BTC ETH BNB SOL XRP DOGE ADA AVAX LINK TRX DOT LTC BCH SUI ETC XLM ATOM NEAR FIL UNI AAVE SAND MANA GALA AXS ALGO ZEC DASH CRV SUSHI".split()]


def returns(c):
    return np.diff(np.log(c))


def uptrend(c):
    """Price against its average of the last 100 days (2,400 hours)."""
    return c[-1] / c[-2400:].mean() - 1


def dip_size(c):
    """The 24-hour fall in units of a normal day (the last 30 days of hourly returns). Below -2 is a sharp dip."""
    return float(np.log(c[-1] / c[-25]) / (np.std(returns(c[-721:]), ddof=1) * np.sqrt(24)))


def vol_scale(c, target=.30):
    """Smaller when the market is wild: 30% divided by the yearly volatility of the last 30 days, never above 1."""
    return min(1.0, target / (float(np.std(returns(c[-721:]), ddof=1)) * np.sqrt(8760)))


def rolling_std(x, n):
    a, b = np.cumsum(np.r_[0, x]), np.cumsum(np.r_[0, x * x])
    m, q = a[n:] - a[:-n], b[n:] - b[:-n]
    return np.sqrt(np.maximum(q - m * m / n, 0) / (n - 1))


def last_break(s, n=120):
    """Direction and position of the break that started the current 5-day range state."""
    w = np.lib.stride_tricks.sliding_window_view
    hi, lo, c = w(s.h[:-1], n).max(1), w(s.l[:-1], n).min(1), s.c[n:]
    up, dn = np.flatnonzero(c > hi), np.flatnonzero(c < lo)
    if not len(up) and not len(dn):
        return 0, None
    d = 1 if not len(dn) or (len(up) and up[-1] > dn[-1]) else -1
    mine, other = (up, dn) if d > 0 else (dn, up)
    first = mine[0] if not len(other) else mine[np.searchsorted(mine, other[-1])]
    return d, int(first) + n


def was_quiet(c, i, n=120, year=8760, least=2160):
    """Was 5-day volatility among the calmest 20% of the past year at any of the 24 hours up to candle i?"""
    v = rolling_std(returns(c[:i + 1]), n)
    for j in range(len(v) - 1, max(len(v) - 25, -1), -1):
        x = v[max(0, j + 1 - year):j + 1]
        if len(x) >= least and v[j] <= np.quantile(x, .2):
            return True
    return False


class ThreeEngines(Strategy):
    group, label, owner = CLAUDE, "Claude", "Claude"
    id, name, short, every = "three-engines", "Three Engines", "3 Engines", "1h"
    universe = COINS
    need = {"1h": 10000}
    portfolio = True
    params = dict(band=.10, dip=2.0, hold=72, stop=.20)
    defaults = {"max_gross_pct": 100, "leverage": 1, "max_dd_pct": 20}
    card = dict(idea="Three different reasons to be in the market share one account: panic selling in a healthy trend, quiet markets that break out, and slow trends. When one has nothing to do, its third stays in cash.",
                signal="Dip: price is above its 100-day average and fell over 24 hours by more than 2 normal days. Quiet breakout: 5-day volatility was in the calmest 20% of the past year and price closes outside its 5-day range. Trend: price against 1, 4 and 12 weeks ago, one vote each.",
                entry="Market order right after the hourly close. The trend votes only at the daily close.", stop="Dip: when price has touched 20% below entry, it leaves at that hourly close. The other two leave on their own rule.",
                manage="Quiet breakout and trend are smaller when the market is wild (30% yearly volatility, never above full size). Small drifts below 10% of a coin's share are not traded.",
                exit="Dip: after 72 hours. Quiet breakout: a close beyond the opposite 5-day extreme. Trend: when the votes are no longer positive.",
                size="The account is split evenly over the coins, and each coin evenly over the three engines. No leverage.", open="", sources=[],
                note="Exam on 32 coins it had never seen: 30 made money. The edge was thinner in 2025 and 2026.")

    def engines(self, k, s, me, now):
        """-> (trend 0..1, quiet breakout -1..1, dip 0 or 1), each before it is divided by three."""
        m = me.mem.setdefault(k, {}); c = s.c
        day = (now // 86400 * 86400 - int(s.t[0])) // HOUR                 # candles up to the last daily close
        cd = c[:day]
        votes = [int(np.sign(np.log(cd[-1] / cd[-1 - n]))) for n in (168, 672, 2016)]
        size = vol_scale(cd)
        trend = max(0.0, sum(votes) / 3) * size
        d, i = last_break(s)
        if d and m.get("break") != int(s.t[i]):
            m["break"], m["quiet"] = int(s.t[i]), was_quiet(c, i)
        quiet = d * size if d and m.get("quiet") else 0.0
        e = m.get("dip")
        if e and now >= e["t"] + self.p["hold"] * HOUR:
            e = m["dip"] = None
        if e and e["on"] and s.l[-1] <= e["price"] * (1 - self.p["stop"]) and now > e["t"]:
            e["on"] = False
        if not e and uptrend(c) > 0 and dip_size(c) < -self.p["dip"]:
            e = m["dip"] = {"t": int(now), "price": float(c[-1]), "on": True}
        return votes, trend, quiet, float(bool(e and e["on"]))

    def plan(self, ctx, me):
        ok = {k: s for k, s in ctx.s.items() if len(s.c) >= 2425}; out = []
        for k, s in ok.items():
            votes, a, b, c = self.engines(k, s, me, ctx.now)
            w = (a + b + c) / 3 / len(ok); now = me.weight(k, s.price); m = me.mem[k]
            key = [votes, round(np.sign(b)), c]
            if m.get("key") != key or abs(w - now) > self.p["band"] / len(ok):
                m["key"] = key
                if abs(w - now) > 1e-6:
                    out.append(Order(k, "weight", int(np.sign(w)), qty=abs(w), why=f"trend {pct(a / 3)}, quiet breakout {pct(b / 3)}, dip {pct(c / 3)} of this coin's share",
                                     facts={"trend votes (1, 4, 12 weeks)": " / ".join(f"{v:+d}" for v in votes), "quiet breakout": {1: "long", -1: "short", 0: "none"}[int(np.sign(b))], "dip trade": "open" if c else "none", "target size": pct(w, 2), "size before": pct(now, 2)}))
        for k in me.pos:
            if k in ctx.s and k not in ok:
                out.append(Order(k, "weight", 0, qty=0, why="not enough history"))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            if len(s.c) < 2425:
                continue
            u, z = uptrend(s.c), dip_size(s.c); m = me.mem.get(k, {})
            out.append(row(k, [("Above its 100-day average", pct(u, 1), "above 0%", u > 0), ("24-hour move in normal days", f"{z:+.1f}", "-2 or lower", z < -self.p["dip"]), ("Last 5-day break came from a quiet market", "yes" if m.get("quiet") else "no", "yes", bool(m.get("quiet")))],
                           "", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


class Dip(Strategy):
    group, label, owner = CLAUDE, "Claude", "Claude"
    id, name, short, every, side = "dip-uptrend", "Dip in an uptrend", "Dip", "1h", "long only"
    universe = COINS
    need = {"1h": 2500}
    params = dict(dip=2.0, hold=72, stop=.20)
    defaults = {"max_gross_pct": 100, "leverage": 1, "max_dd_pct": 25}
    card = dict(idea="In a healthy trend, a sudden fall is often people selling in a hurry. Buy from them and give price three days to recover.",
                signal="Price is above its 100-day average and fell over 24 hours by more than 2 normal days.", entry="Market order right after the hourly close.", stop="20% below the entry, never moved. It is there for disasters.",
                manage="None.", exit="After 72 hours.", size="The account divided by the number of coins. No leverage.", open="", sources=[], note="The dip engine of Three Engines on its own, so that its trades can be counted one by one.")

    def signal(self, k, s, now):
        z = dip_size(s.c)
        return z < -self.p["dip"], f"fell {abs(z):.1f} normal days in 24 hours, inside an uptrend", {"above the 100-day average": pct(uptrend(s.c), 1), "24-hour move in normal days": round(z, 2)}

    def plan(self, ctx, me):
        out = []; ok = {k: s for k, s in ctx.s.items() if len(s.c) >= 2425}
        for k, s in ctx.s.items():
            t = me.mem.get(k, 0)
            if k in me.pos and ctx.now >= t + self.p["hold"] * HOUR:
                out.append(Order(k, "close", why="72 hours have passed"))
            elif k not in me.pos and k in ok and ctx.now >= t + self.p["hold"] * HOUR and uptrend(s.c) > 0:
                yes, why, facts = self.signal(k, s, ctx.now)
                if yes:
                    me.mem[k] = int(ctx.now)
                    out.append(Order(k, "enter", 1, qty=1 / len(ok), stop=s.price * (1 - self.p["stop"]), why=why, facts=facts))
        return out

    def watch(self, ctx, me):
        return sorted((row(k, [("Above its 100-day average", pct(uptrend(s.c), 1), "above 0%", uptrend(s.c) > 0), ("24-hour move in normal days", f"{dip_size(s.c):+.1f}", "-2 or lower", dip_size(s.c) < -self.p["dip"])], "long", "in a trade" if k in me.pos else "")
                       for k, s in ctx.s.items() if len(s.c) >= 2425), key=lambda r: -r["passed"])


class DipControl(Dip):
    group, label = BASE, "Baseline"
    id, name, short = "dip-control", "Random entry in an uptrend", "Dip control"
    params = dict(dip=2.0, hold=72, stop=.20, chance=.0025)
    defaults = {"max_gross_pct": 100, "leverage": 1}
    card = {**Dip.card, "idea": "The same trade without the dip. If the dip engine cannot beat this, the dip adds nothing.", "signal": "Price is above its 100-day average, and a fixed lottery picks the hour.",
            "note": "Same coins, holding time, stop and size as Dip in an uptrend."}

    def signal(self, k, s, now):
        h = int.from_bytes(hashlib.sha256(f"{k}|{now}".encode()).digest()[:8], "big") / 2 ** 64
        return h < self.p["chance"], "the lottery picked this hour", {"above the 100-day average": pct(uptrend(s.c), 1)}

    def watch(self, ctx, me):
        return []


ENGINES = [ThreeEngines, Dip, DipControl]
