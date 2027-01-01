"""What a strategy sees: closed candles only. Nothing here knows about the future or about money."""
from __future__ import annotations

import numpy as np

DAY = 86400
TF = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


class Bars:
    """Closed candles of one coin and timeframe, oldest first. t = open time in seconds (UTC)."""
    __slots__ = ("t", "o", "h", "l", "c", "v", "qv", "tbq", "step")

    def __init__(self, t, o, h, l, c, v, qv=None, tbq=None, step=86400):
        self.t, self.o, self.h, self.l, self.c, self.v, self.step = t, o, h, l, c, v, step
        self.qv = v * c if qv is None else qv
        self.tbq = np.full(len(t), np.nan) if tbq is None else tbq

    def __len__(self):
        return len(self.t)

    def upto(self, now):
        """Only candles that have closed by `now`."""
        k = int(np.searchsorted(self.t, now - self.step, side="right"))
        return self if k == len(self.t) else Bars(*(getattr(self, x)[:k] for x in ("t", "o", "h", "l", "c", "v", "qv", "tbq")), step=self.step)

    def tail(self, n):
        return self if len(self.t) <= n else Bars(*(getattr(self, x)[-n:] for x in ("t", "o", "h", "l", "c", "v", "qv", "tbq")), step=self.step)


def resample(b: Bars, step: int) -> Bars:
    """Bigger candles from smaller ones. The last one may be unfinished: callers cut it with upto()."""
    if not len(b):
        return Bars(*(np.array([]) for _ in range(8)), step=step)
    k = b.t // step
    cut = np.r_[0, np.flatnonzero(np.diff(k)) + 1]
    end = np.r_[cut[1:] - 1, len(b) - 1]
    return Bars(k[cut] * step, b.o[cut], np.maximum.reduceat(b.h, cut), np.minimum.reduceat(b.l, cut), b.c[end],
                np.add.reduceat(b.v, cut), np.add.reduceat(b.qv, cut), np.add.reduceat(b.tbq, cut), step=step)


class Sym:
    """One coin. Capitals = completed days (UTC). Small letters = the strategy's own timeframe. day = today so far."""

    def __init__(self, days: Bars, base: Bars | None, now: int, frames: dict | None = None):
        self.D, self.O, self.H, self.L, self.C, self.V = days.t // DAY, days.o, days.h, days.l, days.c, days.v
        self.now, self.frames, self.day = int(now), frames or {}, None
        b = base if base is not None and len(base) else days
        self.t, self.o, self.h, self.l, self.c, self.v = b.t, b.o, b.h, b.l, b.c, b.v
        self.price = float(b.c[-1])
        if base is not None and now % DAY:
            m = base.t // DAY == now // DAY
            if m.any():
                i = np.flatnonzero(m)
                self.day = dict(id=int(now // DAY), open=float(base.o[i[0]]), high=float(base.h[i].max()), low=float(base.l[i].min()),
                                vol=float(base.v[i].sum()), first_high=float(base.h[i[0]]), first_low=float(base.l[i[0]]), hours=len(i))

    @property
    def n(self):
        return len(self.C)


class Ctx:
    def __init__(self, syms: dict, now: int, extras: dict | None = None):
        self.s, self.now, self.extras = syms, int(now), extras or {}

    @property
    def day_closed(self):
        return self.now % DAY == 0
