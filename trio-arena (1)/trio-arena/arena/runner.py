"""The clock of the Arena: after every candle close it loads the candles, lets each strategy decide, and keeps the records."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .ctx import DAY, TF
from .live import Feed
from .money import d
from .stats import ELIMINATE, account

log = logging.getLogger("arena.runner")


class Runner:
    def __init__(self, engine, market, store):
        self.e, self.m, self.s, self.db = engine, market, store, engine.db
        self.feed = Feed(market, engine, self.gap)
        self.ready = threading.Event(); self.stop = threading.Event()
        self.status = {"phase": "starting", "detail": "", "cycle": None, "clock_offset": 0.0, "stale": {}}
        self.pool = ThreadPoolExecutor(8, thread_name_prefix="candles")
        self.done = 0
        self.fresh = []                        # accounts added while running
        self.deep = set()                      # candle series already checked for enough history

    # ------------------------------------------------------------------ candles
    def names(self, strat):
        """The strategy's coin list, plus every coin it still holds."""
        a = self.e.acct[strat.id]
        return list(dict.fromkeys(self.m.symbols(strat) + list(a.pos) + [w.o.symbol for w in self.e.orders[strat.id]]))

    def sync(self, strats, now):
        """Loads what is missing up to the last closed candle. Retries a few times for coins whose candle is not out yet."""
        need = {}
        for st in strats:
            for sym in self.names(st):
                for tf, n in st.need.items():
                    k = (st.market, sym, tf); need[k] = max(need.get(k, 0), n)
        todo = [k for k in need if (self.s.last(*k) or 0) + TF[k[2]] < now // TF[k[2]] * TF[k[2]]]
        total = len(todo)
        for attempt in range(5):
            if not todo:
                break
            left = []
            for i, (k, ok) in enumerate(self.pool.map(lambda k: (k, self._pull(k, need[k], now)), todo)):
                if not ok:
                    left.append(k)
                if attempt == 0 and i % 25 == 0:
                    self.status["detail"] = f"loading candles: {i} of {total}"
            todo = left
            if todo and attempt < 4:
                time.sleep(1.5)
        self.status["stale"] = {"/".join(k): self.s.last(*k) for k in todo[:20]}
        self.status["detail"] = ""

    def _pull(self, k, n, now):
        m, sym, tf = k; step = TF[tf]; end = now // step * step; last = self.s.last(*k)
        try:
            miss = n if last is None else min(n, int((end - last) // step) - 1)
            if k not in self.deep and last is not None and len(self.s.get(*k)) < n:
                miss = n                           # stored history is too short: load it all once
            rows, stop = [], end - 1                                                       # end of the last closed candle
            most = 1000 if m == "spot" else 1500
            while miss > 0:
                lim = min(most, miss)
                r = self.m.klines(m, sym, tf, max(lim, 3), end=stop)
                r = [x for x in r if x[0] + step <= end]
                rows = r + rows
                if len(r) < min(lim, 3) or len(r) < lim:
                    break                                                                  # the coin is younger than that
                miss -= len(r); stop = r[0][0] - 1
            if rows:
                self.s.put(m, sym, tf, rows)
            self.deep.add(k)
            return (self.s.last(*k) or 0) + step >= end or (last is None and not rows)
        except ConnectionError as e:
            log.warning("candles %s %s %s: %s", m, sym, tf, e)
            return False

    # ------------------------------------------------------------------ after a time without prices
    def gap(self, market, since):
        """Plays the missed minutes through the engine (fills are marked as estimates) and books missed funding."""
        now = int(self.m.now()); since = int(since)
        if now - since < 5:
            return
        syms = sorted(s for (m, s) in self.e.hot() if m == market)
        if not syms:
            return
        tf = "1m" if now - since < 7 * DAY else "1h"; step = TF[tf]; steps = []
        for s in syms:
            t = since // step * step
            while t < now:
                try:
                    r = self.m.klines(market, s, tf, 1000, start=t)
                except ConnectionError as e:
                    log.warning("missed minutes of %s: %s", s, e); break
                steps += [(min(x[0] + step, now), 0, s, x) for x in r]
                if len(r) < 1000:
                    break
                t = r[-1][0] + step
            if market == "perp":
                try:
                    steps += [(t, 1, s, (rate, mark)) for t, rate, mark in self.m.funding_history(s, since) if since < t <= now]
                except ConnectionError as e:
                    log.warning("missed funding of %s: %s", s, e)
        n = 0
        for t, kind, s, x in sorted(steps, key=lambda z: (z[0], z[1], z[2])):
            if kind == 0:
                self.e.price(market, s, x[2], x[3], x[4], int(t), live=False, o=x[1], bar_start=x[0]); n += 1
            else:
                mk = x[1] or self.e.px_market(market, s)
                if mk:
                    self.e.funding(s, t, x[0], mk)
        self.e.note(now, "gap", f"{'perpetuals' if market == 'perp' else 'spot'}: no live prices for {f'{now - since} seconds' if now - since < 120 else f'{(now - since) / 60:.0f} minutes'}; {len(syms)} coins were checked with {tf} candles", market=market, seconds=now - since)

    def missed_funding(self, now):
        """Once an hour: Binance's own list of settlements for every held perpetual. Anything the stream did not show (for
        example a special settlement) is booked; what is already booked is never booked twice."""
        for (m, s) in list(self.e.hot()):
            if m == "perp" and any(s in a.pos and self.e.mkt(sid) == "perp" for sid, a in self.e.acct.items()):
                try:
                    for t, rate, mark in self.m.funding_history(s, now - 7200):
                        if t < now and (mark or self.e.px_market("perp", s)):
                            self.e.funding(s, t, rate, mark or self.e.px_market("perp", s))
                except ConnectionError as e:
                    log.warning("funding of %s: %s", s, e)

    # ------------------------------------------------------------------ the decisions
    def cycle(self, strats, now):
        t0 = time.time()
        order = sorted(strats, key=lambda s: (TF[s.every], s.universe == "liquid", s.id))
        self.sync(order, now)
        if any(getattr(s, "funding", False) for s in strats):
            f = {}
            for s in self.m.uni["perp"].get("majors", []):
                try:
                    f[s] = [(t, float(r)) for t, r, _ in self.m.funding_history(s, now - 6 * DAY)]
                except ConnectionError as e:
                    log.warning("funding %s: %s", s, e)
            self.e.extras["funding"] = f
        news = self.db.get("news", {}) or {}
        self.e.extras["news"] = {k: True for k, until in news.items() if until > now}
        for s in order:
            step = TF[s.every]; b = now // step * step
            try:
                ctx = self.s.context(s, self.names(s), b, self.e.extras)
                if ctx.s:
                    s.prepare(ctx); self.e.close(s.id, ctx, b, int(self.m.now())); self.e.observe(s.id, ctx, b)
            except Exception as ex:
                log.exception("strategy %s", s.id); self.e.failed(s.id, int(self.m.now()), ex)
        for s in order:
            if s.id in ELIMINATE and s.id not in self.e.out and self.e.priced(s.id):
                x = account(self.e, s.id, int(now))
                if x["verdict"] == "Eliminated":
                    self.e.eliminate(s.id, x["verdict_why"], now)
        self.status["cycle"] = {"t": int(now), "strategies": len(order), "seconds": round(time.time() - t0, 1)}

    def step(self):
        """One turn of the loop. Returns quickly when nothing is due."""
        now = int(self.m.now()); b = now // 900 * 900
        while self.fresh:
            self.cycle([self.fresh.pop()], now)
        if b > self.done and now >= b + 2:
            due = [s for s in self.e.strats.values() if s.every and b % TF[s.every] == 0]
            if due:
                self.cycle(due, b)
            self.done = b
            if b % 3600 == 0:
                self.status["clock_offset"] = self.m.sync_clock(); self.missed_funding(now)
            if b % DAY == 1800:
                self.m.load_info(); self.s.prune({"15m": now - 40 * DAY, "1h": now - 450 * DAY})
        h = self.e.hot()
        for m in ("perp", "spot"):
            self.feed.want[m] = {s for (x, s) in h if x == m}

    def boot(self):
        self.status.update(phase="connecting"); self.status["clock_offset"] = self.m.sync_clock(); self.m.load_info(); now = int(self.m.now())
        for (m, s) in self.e.hot():                                                        # first start after an upgrade: the newest stored candle
            if (m, s) not in self.e.last:
                x = [b for b in (self.s.get(m, s, tf) for tf in ("15m", "1h", "1d")) if len(b)]
                if x:
                    b = max(x, key=lambda b: b.t[-1]); self.e.last[(m, s)] = (d(float(b.c[-1])), int(b.t[-1]) + b.step)
        self.e.begin(now)
        seen = self.db.get("seen")
        if seen:
            self.status.update(phase="catching up")
            for m in ("perp", "spot"):
                self.gap(m, seen)
        h = self.e.hot()
        for m in ("perp", "spot"):
            self.feed.want[m] = {s for (x, s) in h if x == m}
        self.feed.start(); t0 = time.time()
        while time.time() - t0 < 20 and not all(x["up"] and x["last"] for x in self.feed.st.values()):
            time.sleep(.2)
        self.status.update(phase="loading candles")
        now = int(self.m.now()); self.done = now // 900 * 900; due, old = [], []
        for s in self.e.strats.values():
            if s.every:
                (due if (self.db.get(f"last:{s.id}") or 0) < now // TF[s.every] * TF[s.every] else old).append(s)
        self.cycle(due + old, now) if not old else (self.cycle(due, now), self._look(old, now))
        self.status.update(phase="live", detail=""); self.ready.set()

    def _look(self, strats, now):
        """Strategies that already decided at this close (restart within the same candle): only refresh their checklists."""
        self.sync(strats, now)
        for s in strats:
            b = now // TF[s.every] * TF[s.every]; ctx = self.s.context(s, self.names(s), b, self.e.extras)
            if ctx.s:
                try:
                    self.e.observe(s.id, ctx, b)
                except Exception:
                    log.exception("checklist %s", s.id)

    def run(self):
        while not self.stop.is_set():
            try:
                self.boot(); break
            except Exception as e:
                log.exception("start"); self.status.update(phase="waiting for Binance", detail=f"{type(e).__name__}: {e}"[:300]); self.stop.wait(10)
        snap = seen = 0
        while not self.stop.is_set():
            try:
                self.step(); now = int(self.m.now())
                if now // 300 != snap:
                    snap = now // 300; self.e.snap(now)
                if now - seen >= 15 and all(x["up"] for x in self.feed.st.values()):
                    seen = now; self.db.set("seen", now)
            except Exception:
                log.exception("loop")
            self.stop.wait(.5)
        self.e.snap(int(self.m.now()))

    def start(self):
        threading.Thread(target=self.run, name="runner", daemon=True).start()
