"""Closed candles in memory, saved in the database. Every strategy reads from here, live and in replays."""
from __future__ import annotations

import threading

import numpy as np

from .ctx import TF, Bars, Ctx, Sym

COLS = ("t", "o", "h", "l", "c", "v", "qv", "tbq")
EMPTY = lambda step: Bars(np.array([], dtype=np.int64), *(np.array([]) for _ in range(7)), step=step)


class Store:
    def __init__(self, db=None):
        self.db, self.b, self.lock = db, {}, threading.RLock()

    def load(self):
        rows = {}
        for r in self.db.con.execute("SELECT market,symbol,tf,t,o,h,l,c,v,qv,tbq FROM candles ORDER BY market,symbol,tf,t"):
            rows.setdefault((r[0], r[1], r[2]), []).append(tuple(r)[3:])
        for k, x in rows.items():
            self.b[k] = self._bars(x, TF[k[2]])

    @staticmethod
    def _bars(rows, step):
        a = np.array([[np.nan if v is None else v for v in r] for r in rows], dtype=float).T
        return Bars(a[0].astype(np.int64), *a[1:], step=step)

    def put(self, market, symbol, tf, rows, keep=11000):
        """rows: closed candles [t, o, h, l, c, v, qv, tbq]. New ones are added, repeated ones replace the old."""
        if not rows:
            return
        k, step = (market, symbol, tf), TF[tf]
        with self.lock:
            new = self._bars(sorted(rows), step); old = self.b.get(k)
            if old is not None and len(old):
                m = ~np.isin(old.t, new.t)
                t = np.r_[old.t[m], new.t]; i = np.argsort(t, kind="stable")[-keep:]
                new = Bars(*(np.r_[getattr(old, c)[m], getattr(new, c)][i] for c in COLS), step=step)
            else:
                new = new.tail(keep)
            self.b[k] = new
            if self.db:
                self.db.many("INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?,?,?)", [(*k, int(r[0]), *[None if v is None or v != v else float(v) for v in r[1:]]) for r in rows])

    def get(self, market, symbol, tf) -> Bars:
        return self.b.get((market, symbol, tf)) or EMPTY(TF[tf])

    def last(self, market, symbol, tf):
        b = self.b.get((market, symbol, tf))
        return int(b.t[-1]) if b is not None and len(b) else None

    def prune(self, before: dict):
        with self.db:
            for tf, t in before.items():
                self.db.x("DELETE FROM candles WHERE tf=? AND t<?", (tf, int(t)))

    @staticmethod
    def whole(b: Bars) -> Bars:
        """Only the newest stretch without a hole, so that '20 days' always means 20 days in a row."""
        if len(b) < 2:
            return b
        g = np.flatnonzero(np.diff(b.t) != b.step)
        return b if not len(g) else b.tail(len(b) - 1 - int(g[-1]))

    def context(self, strat, symbols, now, extras=None) -> Ctx:
        """What `strat` may see at `now`: candles that have closed by then, coin by coin, only coins that are up to date."""
        out = {}
        every = strat.every
        for s in symbols:
            fr, ok = {}, True
            for tf, n in strat.need.items():
                b = self.whole(self.get(strat.market, s, tf).upto(now).tail(n))
                if not len(b) or b.t[-1] + b.step != now // b.step * b.step:
                    ok = False; break
                fr[tf] = b
            if ok and every in fr:
                out[s] = Sym(fr.get("1d", EMPTY(86400)), None if every == "1d" else fr[every], now, fr)
        return Ctx(out, now, extras)
