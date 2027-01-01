"""Shared helpers for the tests: an invented market, a quick replay, and pandas tables to compute every rule a second time."""
import functools
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from arena.controls import Controls                                       # noqa: E402
from arena.ctx import DAY, Bars, resample                                 # noqa: E402
from arena.db import DB                                                   # noqa: E402
from arena.engine import Engine                                           # noqa: E402
from arena.market import Exec                                             # noqa: E402
from arena.money import d                                                 # noqa: E402
from arena.replay import ReplayMarket, run                                # noqa: E402
from arena.store import Store                                             # noqa: E402
from arena.strategies import roster                                       # noqa: E402
from arena.synth import MAJORS, walk                                      # noqa: E402

T0 = 1704067200                                                           # 1 Jan 2024, a Monday


@functools.lru_cache(None)
def market(days=640, n=14, seed=7, tbq=True):
    st = Store()
    for k, a in walk(MAJORS[:n], T0, days, seed=seed).items():
        b = Bars(a[:, 0].astype(np.int64), *a[:, 1:].T, step=900)
        for m in ("perp", "spot"):
            st.b[(m, k, "15m")] = b
            for tf, s in (("1h", 3600), ("1d", 86400)):
                st.b[(m, k, tf)] = resample(b, s)
    return st


class Free(ReplayMarket):
    """A market without slippage, to compare with rules that were written for exact prices."""

    def estimate(self, market, symbol, buy, base):
        return Exec(d(base), d(base), "estimate")


def replay(sid, d0, d1, st=None, tf="1h", ctl=None, cls=ReplayMarket, funding=1e-4, extras=None, universe=None, strat=None):
    st = st or market(); s = strat or roster([sid])[0]; U = universe or sorted({k[1] for k in st.b}); db = DB()
    if isinstance(s.universe, list):
        s.universe = [x for x in s.universe if x in U]
    mk = cls(st, {"majors": U, "liquid": U, "top200": U}, tf)
    e = Engine(db, mk, [s], Controls(db, {s.id: {**s.defaults, **(ctl or {})}})); e.extras = extras or {}
    run(e, mk, T0 + d0 * DAY, T0 + d1 * DAY, funding=funding)
    assert not db.events(kinds=["error"]), db.events(kinds=["error"])[0]["data"]
    return e


def frames(st=None, market_="perp"):
    """{symbol: daily table indexed by day number}"""
    st = st or market(); out = {}
    for (m, s, tf), b in st.b.items():
        if m == market_ and tf == "1d":
            out[s] = pd.DataFrame({x: getattr(b, x) for x in "ohlcv"}, index=b.t // DAY)
    return out


def hours(st=None, tf="1h"):
    st = st or market()
    return {s: pd.DataFrame({x: getattr(b, x) for x in "ohlcv"}, index=b.t + b.step) for (m, s, f), b in st.b.items() if m == "perp" and f == tf}


def wilder(x, n):
    """Independent form: a plain recursion on a list."""
    x = list(x); v = sum(x[:n]) / n; out = [np.nan] * (n - 1) + [v]
    for y in x[n:]:
        v = v + (y - v) / n; out.append(v)
    return np.array(out)


def tr(f):
    pc = f.c.shift(1).fillna(f.c.iloc[0])
    return pd.concat([f.h - f.l, (f.h - pc).abs(), (f.l - pc).abs()], axis=1).max(axis=1)


def ev(e, kind, **w):
    return [x for x in e.db.events(kinds=[kind]) if all(x.get(k) == v or x["data"].get(k) == v for k, v in w.items())]


def near(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol * max(1e-12, abs(float(b)))
