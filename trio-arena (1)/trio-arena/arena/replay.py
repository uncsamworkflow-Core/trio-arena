"""Plays stored candles through the same engine and the same strategies as the live app. Used for tests, the demo and evidence.

Assumptions, because old order books and funding are not available: slippage by the 24-hour volume (market.estimate_bp),
a fixed funding rate every 8 hours, and inside one candle the unkind order of events (stops before targets).
"""
from __future__ import annotations

import numpy as np

from .ctx import DAY, TF
from .market import Market
from .money import d


class ReplayMarket(Market):
    def __init__(self, store, universes, tf="1h", rules=None):
        self.store, self.uni, self.tf, self.now, self._rules, self._vol = store, universes, tf, 0, rules or {}, {}

    def rules(self, market, symbol):
        return self._rules.get(symbol) or super().rules(market, symbol)

    def volume(self, market, symbol):
        k = (market, symbol, self.now // DAY)
        if k not in self._vol:
            if len(self._vol) > 5000:
                self._vol.clear()
            b = self.store.get(market, symbol, self.tf); i = int(np.searchsorted(b.t, self.now)); n = DAY // TF[self.tf]
            self._vol[k] = float(b.qv[max(0, i - n):i].sum())
        return self._vol[k]

    def symbols(self, strat):
        u = strat.universe
        return u if isinstance(u, list) else self.uni[u]


def run(engine, market, t0, t1, funding=0.0001, snap=DAY, observe_last=True, progress=None):
    """Steps through the base candles from t0 to t1 (seconds)."""
    st, step = market.store, TF[market.tf]
    data = {}
    for (m, s, tf), b in st.b.items():
        if tf == market.tf:
            data[(m, s)] = (b, {int(t): i for i, t in enumerate(b.t)})
    engine.begin(t0)
    act = [s for s in engine.strats.values() if s.every]
    for t in range(t0, t1, step):
        end = market.now = t + step
        for (m, s), (b, ix) in data.items():
            i = ix.get(t)
            if i is not None:
                engine.price(m, s, b.h[i], b.l[i], b.c[i], end, live=False, o=b.o[i], bar_start=t)
        marks = {s: b.c[ix[t]] for (m, s), (b, ix) in data.items() if m == "perp" and t in ix}
        engine.mark(marks, end)
        if end % 28800 == 0 and funding:
            for s, px in marks.items():
                engine.funding(s, end, funding, px)
        for s in act:
            if end % TF[s.every] == 0:
                c = st.context(s, market.symbols(s), end, engine.extras)
                if c.s:
                    try:
                        engine.close(s.id, c, end, live=False)
                        if observe_last and end >= t1 - TF[s.every]:
                            engine.observe(s.id, c, end)
                    except Exception as e:
                        engine.failed(s.id, end, e)
        if end % snap == 0:
            engine.snap(end)
            if progress:
                progress(end)
