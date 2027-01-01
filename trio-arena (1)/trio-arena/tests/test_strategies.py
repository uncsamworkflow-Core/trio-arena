"""Every strategy alone. Each rule is computed a second time with other code (pandas) and compared with what the engine really did."""
import numpy as np
import pandas as pd
import pytest
from lab import *

from arena.strategies.base import adx as adx_fn, rsi_wilder
from arena.strategies.proven import Brandt, Turtles, TurtlesS1
from arena.strategies.yours import adf

TICK = 1e-4
LEVEL = 3e-3                                 # cheap invented coins: one tick can be 0.1% of the price


def trig(x):
    return float(x["data"]["signal_price"])


# ------------------------------------------------------------------ Turtles
@pytest.mark.parametrize("sid,exit_n", [("turtle-1", 10), ("turtle-2", 20)])
def test_turtles(sid, exit_n):
    e = replay(sid, 300, 560); F = frames(); first, last = {}, {}
    opens = ev(e, "open"); assert len(opens) > 15
    for x in opens:
        q, f, day = x["data"], F[x["symbol"]], (x["t"] - 1) // DAY; past = f.loc[:day - 1].tail(260); N = wilder(tr(past), 20)[-1]; s = q["side"]
        if q["tag"] == "u1":
            look = 55 if "55" in q["why"] else 20
            lvl = past.h.tail(look).max() if s > 0 else past.l.tail(look).min()
            assert abs(trig(x) - lvl) <= 2.01 * TICK, (trig(x), lvl)                       # one tick beyond the extreme
            assert abs((trig(x) - float(q["stop"])) * s - 2 * N) <= 3 * TICK               # 2N
            share = .01 * trig(x) / N * float(q["facts"]["account size used"][:-1]) / 100
            assert float(q["sizing"]["share_asked"]) == pytest.approx(share, rel=4e-3)      # 1% per N
            first[x["trade"]] = (N, [float(q["price"])])
        else:
            N0, px = first[x["trade"]]
            skipped = len([y for y in ev(e, "refused") if y["trade"] == x["trade"] and y["id"] < x["id"] and y["id"] > last[x["trade"]]])
            assert abs(trig(x) - (px[-1] + s * N0 / 2 * (1 + skipped))) <= 2 * TICK         # half N from the last fill (a unit refused by the limit is lost)
            px.append(float(q["price"])); assert len(px) <= 4
        last[x["trade"]] = x["id"]
    # after every added unit: the newest stop is 2N from its fill, the earlier ones moved half N
    moved = [x for x in ev(e, "stop") if x["data"]["why"].startswith("measured")]
    for x in moved:
        N0, px = first[x["trade"]]; assert min(abs(abs(float(x["data"]["stop"]) - p) - 2 * N0) for p in px) <= 3 * TICK
    n = 0
    for x in ev(e, "stop"):
        if "is now the exit" in x["data"]["why"]:
            f = F[x["symbol"]].loc[:x["t"] // DAY - 1]; s = x["data"]["side"]; n += 1
            assert abs(float(x["data"]["stop"]) - (f.l.tail(exit_n).min() if s > 0 else f.h.tail(exit_n).max())) <= TICK
    assert n > 5
    side = {}                                                                             # never more than 10 units one way
    for x in e.db.events(kinds=["open", "close"]):
        s = x["data"]["side"]; side[s] = side.get(s, 0) + (1 if x["kind"] == "open" else -1); assert side[s] <= 10


def test_turtle_size_reduction():
    f = Turtles.account_size
    assert f(100, 100) == (100, 0) and f(90.01, 100)[1] == 0
    assert f(90, 100) == pytest.approx((80, 1))                 # 10% down: trade 20% less
    assert f(82, 100) == pytest.approx((64, 2))                 # another 10% of 80
    assert f(120, 100) == (100, 0)


def test_turtle_skip_rule():
    """A 20-day breakout that wins makes the next one skip; one that runs 2N against does not."""
    def series(after):
        base = [100 + (i % 2) for i in range(60)] + after
        class S: pass
        s = S(); c = np.array(base, float); s.C, s.H, s.L, s.n = c, c + .5, c - .5, len(c)
        return s, wilder(np.r_[1, np.maximum(1, abs(np.diff(c)) + .5)], 20)
    win = [103 + 2 * i for i in range(20)] + [141 - 3 * i for i in range(12)]
    s, N = series(win); assert TurtlesS1().won_last(s, N)[0] == True
    lose = [103, 95, 95, 96, 95]
    s, N = series(lose[:1]); assert TurtlesS1().won_last(s, N) == (None, 1)
    s, N = series([103, 98, 99]); assert TurtlesS1().won_last(s, N)[0] == False


# ------------------------------------------------------------------ Seykota
def test_seykota_cross():
    e = replay("seykota-cross", 520, 640); want = set(); F = frames()
    for k, f in F.items():
        for day in range(T0 // DAY + 520, T0 // DAY + 640):
            c = f.c.loc[:day - 1].tail(499 if len(f.c.loc[:day - 1]) >= 499 else 499)
            a, b = c.ewm(span=15, adjust=False).mean(), c.ewm(span=150, adjust=False).mean()
            if a.iloc[-1] > b.iloc[-1] and a.iloc[-2] <= b.iloc[-2]:
                want.add((k, day))
    got = {(x["symbol"], x["t"] // DAY) for x in ev(e, "open")} | {(x["symbol"], x["t"] // DAY) for x in ev(e, "refused")}
    assert {(k, day) for k, day in want if day > T0 // DAY + 520} == {x for x in got if x[1] > T0 // DAY + 520} and len(got) > 4
    for x in ev(e, "open"):
        f = F[x["symbol"]].loc[:x["t"] // DAY - 1].tail(499); A = wilder(tr(f), 20)[-1]
        assert float(x["data"]["sizing"]["share_asked"]) == pytest.approx(.10 / 14 * f.c.iloc[-1] / (5 * A), rel=1e-6)
    for x in ev(e, "close"):
        c = F[x["symbol"]].c.loc[:x["t"] // DAY - 1].tail(499); assert c.ewm(span=15, adjust=False).mean().iloc[-1] < c.ewm(span=150, adjust=False).mean().iloc[-1]


def test_seykota_breakout():
    e = replay("seykota-breakout", 300, 520); F = frames(); assert len(ev(e, "open")) > 10
    for x in ev(e, "open"):
        f = F[x["symbol"]].loc[:(x["t"] - 1) // DAY - 1].tail(499); s = x["data"]["side"]; up = f.h > f.h.shift(1).rolling(140).max(); dn = f.l < f.l.shift(1).rolling(140).min()
        last = pd.Series(np.where(up, 1, np.where(dn, -1, np.nan)), f.index).ffill().iloc[-1]
        assert last == s
        hi, lo = f.h.tail(20).max(), f.l.tail(20).min()
        assert abs(trig(x) - (hi if s > 0 else lo)) <= 2.01 * TICK and abs(float(x["data"]["stop"]) - (lo if s > 0 else hi)) <= TICK
        assert float(x["data"]["sizing"]["share_asked"]) == pytest.approx(.05 / 14 * (hi if s > 0 else lo) / (hi - lo), rel=1e-6)


# ------------------------------------------------------------------ Brandt
class Bar:
    def __init__(self, h, l, c):
        self.H, self.L, self.C = (np.array(x, float) for x in (h, l, c)); self.n = len(h); self.V = np.ones(len(h))


def test_brandt_stops():
    s = Bar([10, 10.0, 12], [9, 9.2, 9.6], [9.5, 9.8, 11.8])                                # boundary 10; the breakout bar is 9.6 to 12: 17% inside
    assert Brandt.last_day_stop(s, 2, 1, 10.0) == 9.2                                       # so the last full day inside counts
    s = Bar([10, 10.0, 10.8], [9, 9.2, 9.0], [9.5, 9.8, 10.7])                              # 56% inside: the breakout day's own low
    assert Brandt.last_day_stop(s, 2, 1, 10.0) == 9.0
    # high day, then a close below its low = set-up day; its low is the stop
    s = Bar([10, 12, 11.5, 11], [9, 11, 10.8, 10.2], [9.5, 11.5, 11.2, 10.5])
    assert Brandt.three_day(s, 0, 1) == 10.2
    assert Brandt.three_day(Bar([10, 12, 11.5], [9, 11, 10.8], [9.5, 11.5, 11.2]), 0, 1) is None


def test_brandt_replay():
    e = replay("brandt", 100, 640); F = frames(); O = ev(e, "open"); assert len(O) >= 20
    for x in O:
        q = x["data"]; f = F[x["symbol"]].loc[:(x["t"] - 1) // DAY - 1].tail(260); A = wilder(tr(f), 20)[-1]; s = q["side"]; bd = q["facts"]["boundary"]
        assert abs(trig(x) - (bd + s * .5 * A)) <= 2 * TICK
        W = q["facts"]["pattern length (days)"]; w = f.tail(W); top = sorted(w.h)[-2] if s > 0 else sorted(w.l)[1]
        assert near(bd, top) and near(q["facts"]["height"], abs(top - (w.l.min() if s > 0 else w.h.max())))
        assert float(q["sizing"]["share_asked"]) * abs(trig(x) - float(q["stop"])) / trig(x) == pytest.approx(.003, rel=.03)     # 0.3% per half
        if q["tag"] == "trading" and q["target"]:
            assert abs(float(q["target"]) - (bd + s * q["facts"]["height"])) <= TICK


# ------------------------------------------------------------------ Kullamagi, Minervini
def test_kullamagi():
    e = replay("kullamagi", 200, 640); F, H = frames(), hours(); O = ev(e, "open"); assert len(O) > 5
    C = pd.DataFrame({k: f.c for k, f in F.items()})
    for x in O:
        q = x["data"]; day = (x["t"] - 1) // DAY; f = F[x["symbol"]].loc[:day - 1]; h = H[x["symbol"]]; today = h[(h.index > day * DAY) & (h.index < x["t"])]
        if q["why"] == "breakout from a rest":
            past = C.loc[:day - 1]; best = False
            for n in (30, 90, 180):
                r = past.iloc[-1] / past.iloc[-1 - n] - 1; best |= r[x["symbol"]] >= np.quantile(r, .9)
            assert best and abs(trig(x) - max(today.h.iloc[0], f.h.tail(10).max())) <= 1.01 * TICK
            assert trig(x) / float(q["stop"]) - 1 <= (f.h / f.l - 1).tail(20).mean() + 1e-3                       # stop no wider than the average daily range
            assert float(q["sizing"]["share_asked"]) <= .25 + 1e-9
        elif q["why"] == "parabolic short":
            assert f.c.iloc[-1] / f.c.iloc[-6] >= 1.5 and (f.c.tail(4).diff().dropna() > 0).all()


def test_minervini():
    st = market(640, 14, 21); found = 0
    e = replay("minervini", 300, 640, st); F = frames(st)
    C = pd.DataFrame({k: f.c for k, f in F.items()})
    for x in ev(e, "open"):
        f = F[x["symbol"]].loc[:x["t"] // DAY - 1].tail(400); c = f.c; found += 1; r = C.loc[:x["t"] // DAY - 1]
        m = {n: c.rolling(n).mean() for n in (50, 150, 200)}
        assert c.iloc[-1] > m[50].iloc[-1] > m[150].iloc[-1] > m[200].iloc[-1] > m[200].iloc[-23]
        assert c.iloc[-1] >= 1.3 * f.l.tail(252).min() and c.iloc[-1] >= .75 * f.h.tail(252).max()
        rs = r.iloc[-1] / r.iloc[-127] - 1; assert (rs <= rs[x["symbol"]]).mean() >= .7
        assert float(x["data"]["price"]) / float(x["data"]["stop"]) - 1 <= .0875
    assert found >= 1


# ------------------------------------------------------------------ Raschke
def test_adx_against_a_plain_loop():
    f = frames()["ETHUSDT"].head(120); s = Bar(f.h, f.l, f.c)
    up, dn, t = [0.0], [0.0], list(tr(f))
    for i in range(1, len(f)):
        a, b = f.h.iloc[i] - f.h.iloc[i - 1], f.l.iloc[i - 1] - f.l.iloc[i]
        up.append(a if a > b and a > 0 else 0.0); dn.append(b if b > a and b > 0 else 0.0)
    P, M, A = (wilder(x, 14) for x in (up, dn, t)); dx = [100 * abs(p - m) / (p + m) for p, m in zip(P[13:] / A[13:], M[13:] / A[13:])]
    x, p, m = adx_fn(s, 14); assert np.allclose(x[26:], wilder(dx, 14)[13:]) and np.allclose(p[13:], 100 * P[13:] / A[13:])


def test_grail():
    e = replay("raschke-grail", 100, 640); F = frames(); O = ev(e, "open"); assert len(O) >= 8
    for x in O:
        q = x["data"]; s = q["side"]; f = F[x["symbol"]].loc[:(x["t"] - 1) // DAY - 1]; ok = False
        f = f.tail(260); em = f.c.ewm(span=20, adjust=False).mean(); X = adx_fn(Bar(f.h, f.l, f.c), 14)[0]
        for j in (1, 2):
            i = len(f) - j; touch = (f.l <= em) if s > 0 else (f.h >= em)
            if X[i - 1] > 30 and X[i - 1] > X[i - 3] and touch.iloc[i] and not touch.iloc[i - 5:i].any():
                ok |= abs(trig(x) - (f.h.iloc[i] if s > 0 else f.l.iloc[i])) <= 2.01 * TICK and abs(float(q["stop"]) - (f.l.iloc[i:].min() if s > 0 else f.h.iloc[i:].max())) <= TICK
        assert ok


def test_soup():
    e = replay("raschke-soup", 200, 420); F, H = frames(), hours(); O = ev(e, "open"); assert len(O) > 20
    for x in O:
        q = x["data"]; s = q["side"]; day = (x["t"] - 1) // DAY; f = F[x["symbol"]].loc[:day - 1]; w = f.tail(20); A = wilder(tr(f.tail(120)), 20)[-1]
        old = w.l.min() if s > 0 else w.h.max(); when = (w.l.idxmin() if s > 0 else w.h.idxmax())
        assert day - when >= 4 and abs(trig(x) - (old + s * .03 * A)) <= 1.5 * TICK
        h = H[x["symbol"]]; t = h[(h.index > day * DAY) & (h.index < x["t"])]
        assert (t.l.min() < old) if s > 0 else (t.h.max() > old)


def test_kotegawa():
    e = replay("kotegawa", 60, 640); F, H = frames(), hours(); O = ev(e, "open"); assert len(O) >= 4
    for x in O:
        f, h = F[x["symbol"]].loc[:x["t"] // DAY - 1], H[x["symbol"]].loc[:x["t"]]; m = f.c.tail(25).mean()
        assert -.45 <= h.l.tail(24).min() / m - 1 <= -.20 and h.c.iloc[-1] > h.h.iloc[-7:-1].max() and h.c.iloc[-1] < .9 * m
    for x in ev(e, "closed"):
        if "25-day" in x["data"]["why"]:
            assert H[x["symbol"]].c.loc[x["t"]] >= F[x["symbol"]].c.loc[:x["t"] // DAY - 1].tail(25).mean()


# ------------------------------------------------------------------ Carver: a complete second simulation
def test_carver():
    e = replay("carver", 260, 560); F = frames(); mine = []
    for k, f in F.items():
        pos = blocked = 0
        for day in range(T0 // DAY + 261, T0 // DAY + 561):
            c = f.c.loc[:day - 1]; c = c.tail(260); d_ = 1 if c.tail(16).mean() > c.tail(64).mean() else -1; r = c.tail(253).pct_change().dropna(); vol = r.std() * 365 ** .5
            if blocked and blocked != d_:
                blocked = 0
            if pos:
                best = max(best, c.iloc[-1]) if pos > 0 else min(best, c.iloc[-1])
                if d_ != pos:
                    mine.append((k, day, "out")); pos = 0
                elif (c.iloc[-1] - (best - pos * gap)) * pos <= 0:
                    mine.append((k, day, "out")); blocked = pos; pos = 0; continue
                else:
                    continue
            if blocked != d_:
                pos, gap = d_, .5 * vol * c.iloc[-1]; best = None; mine.append((k, day, "in")); share = .12 / vol / 14
                x = next((x for x in ev(e, "open") if x["symbol"] == k and x["t"] // DAY == day), None); assert x, (k, day - T0 // DAY, mine[-5:], [(y["kind"], y["t"] // DAY - T0 // DAY, y["data"].get("why")) for y in e.db.events(symbol=k) if y["kind"] in ("open", "closed", "refused")][-6:]); assert float(x["data"]["sizing"]["share_asked"]) == pytest.approx(share, rel=1e-9)
                best = float(x["data"]["price"])
    got = [(x["symbol"], x["t"] // DAY, "in" if x["kind"] == "open" else "out") for x in e.db.events(kinds=["open", "closed"])]
    assert sorted(got) == sorted(mine) and len(got) > 40


# ------------------------------------------------------------------ TRIO's strategies
def test_kk():
    e = replay("kk-1d", 100, 640); F = frames(); O = ev(e, "open"); assert len(O) > 20; held = set()
    for x in e.db.events(kinds=["open", "closed"]):
        f = F[x["symbol"]].loc[:x["t"] // DAY - 1] if x["kind"] == "open" else None
        if f is None:
            continue
        tp = (f.h + f.l + f.c) / 3; T = tr(f).where(f.index > f.index[0]); m, a = tp.tail(40).mean(), T.tail(40).mean(); s = x["data"]["side"]; c = f.c.iloc[-1]
        assert (c > m + a) if s > 0 else (c < m - a)
        assert abs((c - float(x["data"]["stop"])) * s - 2 * T.tail(14).mean()) <= TICK
        z = x["data"]["sizing"]; got = float(z["share"]) * abs(float(x["data"]["price"]) - float(x["data"]["stop"])) / float(x["data"]["price"])
        assert got <= .0052                                                                                      # never more than 0.5% at risk (plus slippage)
    for x in ev(e, "closed"):
        if "40-day" in x["data"]["why"]:
            f = F[x["symbol"]].loc[:x["t"] // DAY - 1]; m = ((f.h + f.l + f.c) / 3).tail(40).mean(); assert (f.c.iloc[-1] - m) * x["data"]["side"] < 0


@pytest.mark.parametrize("sid", ["s1-v21", "s1-v10"])
def test_s1(sid):
    e = replay(sid, 150, 640); F = frames(); O = ev(e, "open"); assert len(O) >= (8 if sid == "s1-v21" else 2)
    for x in O:
        c = F[x["symbol"]].c.loc[:x["t"] // DAY - 1]; assert c.iloc[-1] > c.shift(1).rolling(20).max().iloc[-1] and c.iloc[-1] > c.rolling(100).mean().iloc[-1]
    for x in ev(e, "closed"):
        if "10-day" in x["data"]["why"]:
            c = F[x["symbol"]].c.loc[:x["t"] // DAY - 1]; assert c.iloc[-1] < c.shift(1).rolling(10).min().iloc[-1]


def test_a_s4():
    e = replay("a-s4", 110, 640); F = frames(); C = pd.DataFrame({k: f.c for k, f in F.items()}); O = ev(e, "open"); assert len(O) > 20
    for x in e.db.events(kinds=["open", "close"]):
        assert pd.Timestamp(x["t"], unit="s").day_of_week == 0                                                      # only on Mondays
        c = C.loc[:x["t"] // DAY - 1]; r = (c.iloc[-1] / c.iloc[-29] - 1); up = c.BTCUSDT.iloc[-1] > c.BTCUSDT.tail(100).mean(); top = set(r[r > 0].nlargest(3).index) if up else set()
        if x["kind"] == "open":
            assert x["symbol"] in top


def test_s7():
    rng = np.random.default_rng(3); fund = {k: [(T0 + i * 28800, float(v)) for i, v in enumerate(rng.normal(-.00005, .00012, 1500))] for k in MAJORS}
    e = replay("s7", 60, 400, extras={"funding": fund}); O = ev(e, "open"); assert len(O) > 8
    for x in O:
        s = pd.Series(dict(fund[x["symbol"]])); s.index = pd.to_datetime(s.index, unit="s"); a = (s.resample("1D").sum().rolling(3).mean() * 36500).loc[:pd.Timestamp(x["t"] - DAY, unit="s")]
        assert a.iloc[-1] < -10 <= a.iloc[-2]
    for x in ev(e, "closed"):
        if x["data"]["why"].startswith("7 days"):
            assert x["data"]["minutes"] == 7 * 1440


# ------------------------------------------------------------------ Money Flow against the user's own simulator
def test_money_flow_equals_the_users_backtest():
    import importlib.util
    import os
    from arena.strategies.vendor import flowta, rotation, signals
    st = market(100, 14, 5); d0, d1 = 20, 60
    rp, fp = signals.params(), flowta.params(); cs = {}
    for (m, k, tf), b in st.b.items():
        if m == "perp" and tf == "15m":
            cs[k] = [{"open_time": int(b.t[i]) * 1000, "open": b.o[i], "high": b.h[i], "low": b.l[i], "close": b.c[i], "quote_volume": b.qv[i], "taker_buy_quote": b.tbq[i]} for i in range(len(b)) if b.t[i] < T0 + (d1 + 1) * DAY]
    spec = importlib.util.spec_from_file_location("bt", os.path.join(os.path.dirname(__file__), "users_backtest_flow.py")); bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
    # the live strategy sees a 300-candle window, the simulator the whole history: feed the simulator the same windows by checking entries, not indicators
    S, R = bt.prepare(cs, fp, rp, {"rotation_window": 12})
    ref = bt.simulate(S, R, {**rp, "cost_pct": rp["cost_pct"]}, {"start_usdt": 1000, "max_positions": 5, "rotate": True, "rotate_rank_min": 90, "rotate_out_rank": 40}, t_from=(T0 + d0 * DAY) * 1000, t_to=(T0 + d1 * DAY) * 1000)
    e = replay("money-flow", d0, d1, st, tf="15m", cls=Free, funding=0)
    mine = {(t["symbol"], t["opened"]): t for t in e.closed["money-flow"]}
    theirs = {(t["coin"], t["t_in"] // 1000): t for t in ref["trades"]}
    both = set(mine) & set(theirs)
    print(len(mine), len(theirs), len(both), sorted(set(mine) ^ set(theirs))[:8])
    assert len(theirs) >= 20 and len(both) >= .9 * max(len(mine), len(theirs))
    same = 0
    for k in both:
        a, b = mine[k], theirs[k]
        gross = lambda t: float(t["price"]) / float(t["cost_in"])
        # the simulator's cost comes off the position; compare exit time and type of exit
        same += abs(a["closed"] - b["t_out"] / 1000) <= 900
    print("same exit candle:", same, "of", len(both)); assert same >= .95 * len(both)


def test_layered():
    st = market(100, 14, 5); e = replay("layered", 40, 80, st, tf="15m"); O = ev(e, "open"); assert len(O) > 30
    Q = {k: f.c for k, f in hours(st, "15m").items()}; rk = pd.DataFrame(Q)
    for x in O:
        c, t = Q[x["symbol"]], x["t"]; ch = lambda n: c.loc[t] / c.loc[t - n] - 1
        assert ch(7 * DAY) > 0 and ch(30 * DAY) > 0 and ch(DAY) > .05 and ch(14400) > .02 and ch(14400) / 4 >= ch(DAY) / 24 and 0 < ch(3600) < .08 and ch(900) > -.01
        p = c.loc[t - DAY:t].iloc[::4]; assert (p.iloc[-1] - p.iloc[0]) / p.diff().abs().sum() >= .3
        a = (rk.loc[t] / rk.loc[t - DAY] - 1); b = rk.loc[t] / rk.loc[t - 14400] - 1; rs = (a - a.median()) + (b - b.median()); assert rs[x["symbol"]] > 0
        assert float(x["data"]["sizing"]["share_asked"]) == .05 and x["data"]["stop"] is None
    whys = {x["data"]["why"].split(":")[0].split(",")[0] for x in ev(e, "closed")}
    assert whys & {"stop", "trailing stop"} and whys & {"thesis broken", "momentum faded"}
    for x in ev(e, "closed"):
        if "from the peak" in x["data"]["why"]:
            r = next(t for t in e.closed["layered"] if t["id"] == x["trade"]); peak = r["best"] / r["entry"] - 1; dist = {0: None, 1: .05, 2: .10, 3: .15}.get(int(peak * 10), .20)
            assert peak >= .10 and f"{dist * 100:.0f}% from the peak" in x["data"]["why"]


def test_layered_stop():
    e = replay("layered-stop", 40, 80, market(100, 14, 5), tf="15m")
    for x in ev(e, "open"):
        assert float(x["data"]["stop"]) == pytest.approx(float(x["data"]["signal_price"]) * .92, abs=TICK)


# ------------------------------------------------------------------ Pairs and grid
def test_adf_against_statsmodels():
    sm = pytest.importorskip("statsmodels.tsa.stattools"); rng = np.random.default_rng(1)
    for i in range(20):
        x = np.cumsum(rng.normal(size=120)) * (i % 2) + rng.normal(size=120); assert adf(x) == pytest.approx(sm.adfuller(x, maxlag=1, regression="c", autolag=None)[0], rel=1e-9)
    from statsmodels.tsa.adfvalues import mackinnoncrit
    assert mackinnoncrit(N=2, regression="c", nobs=np.inf)[1] == pytest.approx(-3.34, abs=.005)                    # the 5% limit for two series


def test_pairs():
    from arena.strategies.yours import Pairs
    e = replay("pairs", 130, 640, strat=Pairs(enter=2.0, adf=-2.6)); F = frames(); O = ev(e, "open"); assert len(O) >= 8 and len(O) % 2 == 0
    for a, b in zip(O[::2], O[1::2]):
        assert a["t"] == b["t"] and a["data"]["side"] == -b["data"]["side"]
        x, y = (np.log(F[k["symbol"]].c.loc[:a["t"] // DAY - 1].tail(120)) for k in (a, b)); bt = np.polyfit(y, x, 1)[0]; g = x - bt * y; z = (g.iloc[-1] - g.mean()) / g.std(ddof=0)
        assert 2.0 < abs(z) < 4 and np.sign(z) == -a["data"]["side"] and adf(g.values) <= -2.6
        sa, sb = (float(k["data"]["sizing"]["share_asked"]) for k in (a, b)); assert sa + sb == pytest.approx(.2) and sb / sa == pytest.approx(bt, rel=1e-6)
    assert all(ev(e, "closed", t=x["t"]) and len(ev(e, "closed", t=x["t"])) % 2 == 0 for x in ev(e, "closed"))         # both legs always leave together


def test_grid():
    e = replay("grid", 40, 70, market(100, 14, 5), tf="15m"); r = (1.1 / .9) ** (1 / 24); O = ev(e, "open"); assert len(O) > 100
    lot = {}
    for x in e.db.events(kinds=["open", "close"]):
        q = x["data"]; k = (x["trade"], q["tag"])
        if x["kind"] == "open":
            px = float(q["price"]); lot[k] = px; assert q["maker"] and near(q["target"], px * r, 2 * TICK / px) and near(q["stop"], px / r ** 6, 2 * TICK / px)
        else:
            px = lot.pop(k)
            if q["why"] == "target reached":
                assert near(q["price"], px * r, 2 * TICK / px) and q["maker"]                                       # every lot is closed at its own target
            else:
                assert q["why"] == "stop" and float(q["trigger"]) <= px / r ** 6 + 3 * TICK


# ------------------------------------------------------------------ Claude's strategies against vectorised versions
def _breakout(c, n):
    hi, lo, xh, xl = c.rolling(n).max().shift(1), c.rolling(n).min().shift(1), c.rolling(n // 2).max().shift(1), c.rolling(n // 2).min().shift(1)
    cur, out = 0, []
    for v, a, b, p, q in zip(c, hi, lo, xh, xl):
        cur = 0 if (cur > 0 and v < q) or (cur < 0 and v > p) else cur
        cur = 1 if v > a else -1 if v < b else cur; out.append(cur)
    return pd.Series(out, c.index)


def test_trend():
    e = replay("c-trend", 480, 640); F = frames(); C = pd.DataFrame({k: f.c for k, f in F.items()}); vol = C.pct_change().rolling(45).std() * 365 ** .5
    s = sum(C.apply(_breakout, n=n) for n in (20, 55, 100)) / 3; W = s.where(s > 0, s * .5) * .35 / vol / 14 ** .6
    n = 0
    for x in ev(e, "open"):
        w = W.loc[x["t"] // DAY - 1, x["symbol"]]; n += 1
        assert np.sign(w) == x["data"]["side"] and x["data"]["facts"]["target size"] == f"{100 * w:.1f}%"
    assert n > 60


def test_rotation():
    e = replay("c-rotation", 270, 640); C = pd.DataFrame({k: f.c for k, f in frames().items()}); v = C.pct_change().rolling(30).std() * 365 ** .5
    m = sum((C / C.shift(k) - 1) / (v * np.sqrt(k / 365)) for k in (30, 60, 90)) / 3; ok = (m > 0) & (C > C.rolling(50).mean()); rk = m.where(ok).rank(axis=1, ascending=False)
    b = C.BTCUSDT; reg = ((b > b.rolling(200).mean()).astype(int) + (b > b.rolling(100).mean()) + ((C > C.rolling(100).mean()).mean(axis=1) > .5)) / 3
    W = ((rk <= 3) * (.45 / v).clip(upper=1) / 3 ** .75).mul(reg, axis=0); O = ev(e, "open"); assert len(O) > 20
    for x in O:
        assert x["data"]["facts"]["target size"] == f"{100 * W.loc[x['t'] // DAY - 1, x['symbol']]:.1f}%"


def test_shock():
    e = replay("c-shock", 100, 640); F, H = frames(), hours(); O = ev(e, "open"); assert len(O) > 10
    for x in O:
        h, f, s = H[x["symbol"]].loc[:x["t"]], F[x["symbol"]].loc[:x["t"] // DAY - 1], x["data"]["side"]; rg = h.h - h.l
        assert rg.iloc[-1] > 3 * rg.iloc[-169:-1].mean() and h.v.iloc[-1] > 3 * h.v.iloc[-169:-1].mean()
        c = h.c.iloc[-1]; assert (c > f.h.tail(20).max() and c > f.c.tail(50).mean()) if s > 0 else (c < f.l.tail(20).min() and c < f.c.tail(50).mean())
        A = tr(f).tail(20).mean(); assert abs((c - float(x["data"]["stop"])) * s - A) <= 1.01 * TICK


# ------------------------------------------------------------------ baselines
def test_rsi_and_rsi35():
    f = frames()["BTCUSDT"].c.head(300).to_numpy(); dl = np.diff(f); u, w = wilder(np.where(dl > 0, dl, 0), 14), wilder(np.where(dl < 0, -dl, 0), 14)
    assert np.allclose(rsi_wilder(f, 14)[15:], (100 * u / (u + w))[14:])
    e = replay("rsi35", 40, 80, market(100, 14, 5), tf="15m"); O = ev(e, "open"); assert len(O) >= 3
    for x in O:
        q = x["data"]; c = float(q["signal_price"]); assert (float(q["target"]) - c) == pytest.approx(3 * (c - float(q["stop"])), abs=4 * TICK) and q["facts"]["RSI (14)"] <= 35
    assert all(x["data"]["minutes"] <= 120 for x in ev(e, "closed"))


def test_random_and_hold():
    from arena.strategies.baselines import RandomEntry
    z = [RandomEntry.toss(k, day) for k in MAJORS for day in range(20000, 23000)]; assert np.mean([g for g, _ in z]) == pytest.approx(.10, abs=.005) and np.mean([s for _, s in z]) == pytest.approx(0, abs=.02)
    e = replay("hold-btc", 10, 100); assert len(ev(e, "open")) == 1 and not ev(e, "close")
    x = ev(e, "open")[0]["data"]; b = frames()["BTCUSDT"].c; got = float(e.equity("hold-btc")) / 10000 - 1
    q = float(x["qty"]); assert got == pytest.approx((q * (b.loc[T0 // DAY + 99] - float(x["price"])) - float(x["fee"])) / 10000, abs=1e-9)


def test_no_strategy_sees_the_future():
    """Cut the data right after a moment: every order must stay the same."""
    from arena.store import Store
    st = market(); t = T0 + 500 * DAY + 5 * 3600
    for s in roster():
        if not s.every:
            continue
        t1 = t // {"1d": DAY, "1h": 3600, "15m": 900}[s.every] * {"1d": DAY, "1h": 3600, "15m": 900}[s.every]
        cut = Store(); cut.b = {k: b.upto(t1) for k, b in st.b.items()}
        U = s.universe if isinstance(s.universe, list) else MAJORS
        class Me:
            pos, closed, equity, controls = {}, [], 10000.0, {}
            def __init__(self): self.mem = {}
            def weight(self, *a): return 0.0
        a, b = (type(s)().plan(x.context(s, U, t1, {"funding": {}}), Me()) for x in (st, cut)); assert [vars(o) for o in a] == [vars(o) for o in b]
