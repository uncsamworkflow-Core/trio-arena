"""Three Engines, its dip engine and the control: the frozen file, every rule computed a second time, the refill after a restart, and old records beside new accounts."""
import hashlib

import numpy as np
import pandas as pd
import pytest
from lab import *

from arena import audit, stats
from arena.runner import Runner
from arena.strategies import engines as E

FROZEN = "c63d8b0c87dd5fdb9422534fe3cbf2bbeccca04d9f9d95da6bac5d051aef913d"


def test_the_rules_are_the_frozen_file():
    assert hashlib.sha256(open(E.__file__, "rb").read().replace(b"\r\n", b"\n")).hexdigest() == FROZEN
    s = E.ThreeEngines(); assert len(s.universe) == 30 and s.p == dict(band=.10, dip=2.0, hold=72, stop=.20) and s.defaults["max_dd_pct"] == 20 and E.Dip().defaults["max_dd_pct"] == 25


@pytest.mark.parametrize("sid", ["dip-uptrend", "dip-control"])
def test_dip_and_control(sid):
    e = replay(sid, 260, 420); H = hours(); want = set(); stopped = {(x["symbol"], x["t"] - x["data"]["minutes"] * 60) for x in ev(e, "closed") if x["data"]["why"] == "stop"}
    for k, f in H.items():
        c = f.c; up = c > c.rolling(2400).mean(); r = np.log(c).diff(); z = np.log(c / c.shift(24)) / (r.rolling(720).std() * 24 ** .5); free = 0
        for t in range(T0 + 260 * DAY + 3600, T0 + 420 * DAY + 1, 3600):
            if t < free or not up.loc[t]:
                continue
            if z.loc[t] < -2 if sid == "dip-uptrend" else int(hashlib.sha256(f"{k}|{t}".encode()).hexdigest()[:16], 16) / 2 ** 64 < .0025:
                want.add((k, t)); free = t + (72 if any(k == a and t <= b < t + 60 for a, b in stopped) else 73) * 3600        # at hour 72 it sells, so the next buy is one hour later
    got = {(x["symbol"], x["t"]) for x in ev(e, "open")} | {(x["symbol"], x["t"]) for x in ev(e, "refused")}
    assert got == want and len(got) > 25
    for x in ev(e, "open"):
        assert float(x["data"]["stop"]) == pytest.approx(float(x["data"]["signal_price"]) * .8, abs=TICK) and float(x["data"]["sizing"]["share_asked"]) == pytest.approx(1 / 14, rel=1e-9) and float(x["data"]["sizing"]["share"]) <= 1 / 14 + 1e-9 and int(x["data"]["lev"]) == 1
    for x in ev(e, "closed"):
        assert x["data"]["minutes"] == 72 * 60 if x["data"]["why"].startswith("72") else x["data"]["why"] == "stop"


TICK = 1.01e-4


def second_opinion(f, now, start):
    """trend, quiet breakout and dip for one coin at `now`, straight from the brief's sentences. f = hourly table indexed by close time."""
    f = f.loc[:now].iloc[-10000:]; c = f.c; r = np.log(c).diff(); d = c.loc[:now // DAY * DAY]
    size = min(1, .30 / (np.log(d).diff().iloc[-720:].std() * 8760 ** .5)); trend = max(0, np.mean([np.sign(d.iloc[-1] - d.iloc[-1 - n]) for n in (168, 672, 2016)])) * size
    hi, lo = f.h.rolling(120).max().shift(1), f.l.rolling(120).min().shift(1); side, at = 0, None
    for t, u, v in zip(c.index, c > hi, c < lo):
        if (u or v) and side != (1 if u else -1):
            side, at = (1 if u else -1), t
    v = r.rolling(120).std().loc[:at]; quiet = any(len(y := v.loc[:t].iloc[-8760:].dropna()) >= 2160 and v.loc[t] <= np.quantile(y, .2) for t in v.index[-24:]) if side else False
    up = c / c.rolling(2400).mean(); z = np.log(c / c.shift(24)) / (r.rolling(720).std() * 24 ** .5); t0, on, px = None, False, None
    for t in range(start, now + 1, 3600):
        if t0 and t >= t0 + 72 * 3600:
            t0 = None
        if t0 and on and t > t0 and f.l.loc[t] <= px * .8:
            on = False
        if not t0 and up.loc[t] > 1 and z.loc[t] < -2:
            t0, on, px = t, True, c.loc[t]
    return trend, side * size * quiet, float(bool(t0 and on))


def test_three_engines_against_a_second_calculation():
    seen = {}

    class Spy(E.ThreeEngines):
        def engines(self, k, s, me, now):
            x = super().engines(k, s, me, now); seen[(k, now)] = x[1:]; return x
    d0, d1 = 380, 410; e = replay("three-engines", d0, d1, strat=Spy()); H = hours(); rng = np.random.default_rng(4); keys = sorted(seen); assert len(ev(e, "open")) > 20
    for i in rng.choice(len(keys), 60, replace=False):
        k, now = keys[i]; assert np.allclose(seen[(k, now)], second_opinion(H[k], now, T0 + d0 * DAY + 3600), atol=1e-9), (k, now, seen[(k, now)])
    assert sum(abs(x[1]) > 0 for x in seen.values()) > 100 and sum(x[2] for x in seen.values()) > 100                     # each engine was really at work
    assert audit.run(e.db, e)["ok"] and max(float(x["data"]["sizing"]["share"]) for x in ev(e, "open")) <= 1 / 14 + 1e-6


class Line:
    """A market that only knows candles, and counts how many it had to deliver."""
    asked = 0

    def __init__(self):
        self.uni = {"perp": {}}

    def symbols(self, s):
        return ["BTCUSDT", "ETHUSDT"]

    def klines(self, m, sym, tf, limit, start=None, end=None):
        last = end // 3600 * 3600; t = np.arange(last - (limit - 1) * 3600, last + 1, 3600); t = t[t >= T0 - 12000 * 3600]; self.asked += len(t)
        return [[int(x), 1.0, 2.0, .5, 1 + x % 7, 1.0, 1.0, .5] for x in t]


def test_restart_with_short_history_is_refilled_once():
    db = DB(); st = Store(db); m = Line(); s = E.ThreeEngines(); e = Engine(db, m, [s], Controls(db, {s.id: s.defaults})); now = T0 + 5
    for k in m.symbols(s):                                                       # what Arena 1.0 left behind: 60 days
        st.put("perp", k, "1h", [r for r in m.klines("perp", k, "1h", 1440, end=T0 - 10 * 3600 - 1)])
    r = Runner(e, m, st); m.asked = 0; r.sync([s], now); n = m.asked
    for k in m.symbols(s):
        b = st.get("perp", k, "1h"); assert len(b) >= 10000 and (np.diff(b.t) == 3600).all() and b.t[-1] == T0 - 3600
        assert len(st.context(s, [k], T0).s[k].c) == 10000
    m.asked = 0; r.sync([s], now + 3600); assert n >= 20000 and m.asked <= 6          # afterwards only the new candle is asked for
    st2 = Store(db); st2.load(); assert len(st2.get("perp", "BTCUSDT", "1h")) >= 10000


def test_old_records_stay_and_new_accounts_open_beside_them():
    st = market(); U = MAJORS; old = ["kk-1d", "carver"]; new = old + ["three-engines", "dip-uptrend", "dip-control"]

    def eng(db, ids):
        ss = roster(ids); mk = ReplayMarket(st, {"majors": U, "liquid": U, "top200": U}); return Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss})), mk
    db = DB(); a, m = eng(db, old); run(a, m, T0 + 300 * DAY, T0 + 340 * DAY); w = {k: a.acct[k].wallet for k in old}; n = db.last_id
    b, m = eng(db, new); assert {k: b.acct[k].wallet for k in old} == w and db.last_id == n; b.begin(T0 + 340 * DAY)
    assert all(b.acct[k].wallet == 10000 for k in new[2:]) and {k: b.acct[k].wallet for k in old} == w and db.verify_chain()[0]


def test_restart_stores_no_value_before_the_first_price():
    """Right after a restart no price is known. Valuing open positions at their entry would draw a false fall and could eliminate an account."""
    st = market(); mk = ReplayMarket(st, {"majors": MAJORS, "liquid": MAJORS, "top200": MAJORS}); db = DB(); ids = ["carver", "random"]; t = T0 + 380 * DAY

    def eng():
        ss = roster(ids); return Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss}))
    rows = lambda k: [(x["t"], x["equity"]) for x in db.q("SELECT t, equity FROM equity WHERE acct=? ORDER BY t", (k,))]
    a = eng(); run(a, mk, T0 + 300 * DAY, t); assert a.acct["carver"].pos and abs(float(a.acct["carver"].unrealised(a.prices("carver")))) > 1
    before, peak, day = rows("carver"), a.peak["carver"], a.day["carver"]; true = a.equity("carver")
    b = eng(); b.begin(t + 60); assert rows("carver") == before and b.peak["carver"] == peak and b.day["carver"] == day
    b.last.update(a.last); b.marks.update(a.marks); b.snap(t + 120); r = rows("carver")[-1]; assert r[0] == t + 120 and r[1] == pytest.approx(float(true), abs=1e-6)


def test_elimination_and_the_wider_range():
    from scipy import stats as sp
    for df in (29, 60, 300):
        assert stats.t_many(df, 30) == pytest.approx(sp.t.ppf(1 - .025 / 30, df), abs=2e-3)
    class Fake: closed = {"dip-control": [{"net_pct": .2}] * 5}
    f = stats.eliminated; assert "20%" in f(Fake, "three-engines", -20.0, []) and f(Fake, "three-engines", -19.9, []) is None and f(Fake, "kk-1d", -60, []) is None
    assert f(Fake, "dip-uptrend", -5, [{"net_pct": -.1}] * 200) and f(Fake, "dip-uptrend", -5, [{"net_pct": .1}] * 200) and not f(Fake, "dip-uptrend", -5, [{"net_pct": .3}] * 200) and not f(Fake, "dip-uptrend", -5, [{"net_pct": -.1}] * 199)
