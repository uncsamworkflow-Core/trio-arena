"""Live market data from Binance's public endpoints. No key, no account, no order is ever sent.

  prices     web sockets: every coin once a second, and 1-minute candles (4 updates a second on futures) for coins with a
             position or a resting order, so highs and lows between two updates are not lost
  mark price and funding rate   web socket, once a second
  candles    REST, right after each candle closes
  order book REST, at the moment of every market order: the fill walks through the real levels
"""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import httpx
import websockets

from .ctx import DAY, TF
from .market import STABLE, STOCKS, Market, Rules
from .money import d
from .synth import MAJORS

log = logging.getLogger("arena.live")
ENDPOINTS = {"perp_rest": "https://fapi.binance.com", "spot_rest": "https://data-api.binance.vision",
             "perp_ws": "wss://fstream.binance.com/market", "spot_ws": "wss://data-stream.binance.vision"}


class Rest:
    """GET with a weight budget per minute (half of what Binance allows, or less), short retries, and respect for 429/418."""

    def __init__(self, base, budget):
        self.base, self.budget, self.used, self.lock, self.until = base, budget, deque(), threading.Lock(), 0.0
        self.http = httpx.Client(timeout=10, headers={"User-Agent": "trio-arena"}, limits=httpx.Limits(max_connections=12))
        self.calls = self.errors = 0; self.last_error = None

    def _wait(self, w):
        while True:
            with self.lock:
                now = time.time()
                while self.used and self.used[0][0] < now - 60:
                    self.used.popleft()
                if now >= self.until and sum(x[1] for x in self.used) + w <= self.budget:
                    self.used.append((now, w)); return
            time.sleep(.1)

    def get(self, path, weight=1, tries=3, **params):
        err = None
        for i in range(tries):
            self._wait(weight); self.calls += 1
            try:
                r = self.http.get(self.base + path, params=params)
                if r.status_code in (418, 429):
                    self.until = time.time() + float(r.headers.get("Retry-After", 30)); err = f"rate limit {r.status_code}"; self.errors += 1; self.last_error = {"t": int(time.time()), "path": path, "why": err}; continue
                if r.status_code == 200:
                    return r.json()
                err = f"HTTP {r.status_code}: {r.text[:120]}"
                if 400 <= r.status_code < 500:
                    break
            except (httpx.HTTPError, ValueError) as e:
                err = f"{type(e).__name__}: {e}"
            self.errors += 1; self.last_error = {"t": int(time.time()), "path": path, "why": err[:200]}; time.sleep(.4 * (i + 1))
        raise ConnectionError(f"{path}: {err}")


def kline_weight(market, limit):
    return 2 if market == "spot" else 1 if limit < 100 else 2 if limit < 500 else 5 if limit <= 1000 else 10


class LiveMarket(Market):
    def __init__(self, endpoints=None):
        self.ep = {**ENDPOINTS, **(endpoints or {})}
        self.rest = {"perp": Rest(self.ep["perp_rest"], 1200), "spot": Rest(self.ep["spot_rest"], 3000)}
        self._rules, self._vol, self.uni, self.offset = {}, {}, {"perp": {}, "spot": {}}, 0.0

    PATH = {"perp": "/fapi/v1", "spot": "/api/v3"}

    def now(self) -> float:
        return time.time() + self.offset

    def sync_clock(self):
        a = time.time(); s = self.rest["perp"].get("/fapi/v1/time")["serverTime"] / 1000; b = time.time()
        self.offset = s - (a + b) / 2
        return self.offset

    def load_info(self):
        """Exchange rules and the coin lists. Coins only: no stablecoins, no tokenised stocks or metals.
        Binance's spot list does not say what is a stock token. Three signs are used: our list of known ones, the trading group
        they share (undocumented), and a stock perpetual with the same name without the final B. A coin with a coin perpetual of its own always stays."""
        info = self.rest["perp"].get("/fapi/v1/exchangeInfo"); ok = []
        kind = {s["baseAsset"]: s.get("underlyingType", "COIN") for s in info["symbols"] if s.get("quoteAsset") == "USDT"}
        for s in info["symbols"]:
            f = {x["filterType"]: x for x in s["filters"]}
            if s["quoteAsset"] != "USDT" or s["contractType"] != "PERPETUAL" or s["status"] != "TRADING":
                continue
            lot, mlot = f["LOT_SIZE"], f.get("MARKET_LOT_SIZE", f["LOT_SIZE"])
            self._rules[("perp", s["symbol"])] = Rules(d(f["PRICE_FILTER"]["tickSize"]), max(d(lot["stepSize"]), d(mlot["stepSize"])), max(d(lot["minQty"]), d(mlot["minQty"])),
                                                       d(f["MIN_NOTIONAL"]["notional"]), d(s.get("maintMarginPercent", "2.5")) / 100)
            if s.get("underlyingType", "COIN") == "COIN" and s["baseAsset"] not in STABLE:
                ok.append(s["symbol"])
        info = self.rest["spot"].get("/api/v3/exchangeInfo", weight=20, permissions="SPOT"); oks, stocks = [], []
        for s in info["symbols"]:
            if s["quoteAsset"] != "USDT" or s["status"] != "TRADING":
                continue
            f = {x["filterType"]: x for x in s["filters"]}; lot = f["LOT_SIZE"]
            self._rules[("spot", s["symbol"])] = Rules(d(f["PRICE_FILTER"]["tickSize"]), d(lot["stepSize"]), d(lot["minQty"]), d((f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}).get("minNotional", "5")))
            b = s["baseAsset"]
            groups = {g for x in s.get("permissionSets") or [] for g in x} | set(s.get("permissions") or [])
            if b in STOCKS or kind.get(b) != "COIN" and ("TRD_GRP_261" in groups or b.endswith("B") and kind.get(b[:-1], "COIN") != "COIN"):
                stocks.append(s["symbol"]); continue
            if b not in STABLE and not b.endswith(("UP", "DOWN", "BULL", "BEAR")):
                oks.append(s["symbol"])
        self.stocks = sorted(stocks)
        for m, path, w, names in (("perp", "/fapi/v1/ticker/24hr", 40, ok), ("spot", "/api/v3/ticker/24hr", 80, oks)):
            t = {x["symbol"]: float(x["quoteVolume"]) for x in self.rest[m].get(path, weight=w)}
            self._vol.update({(m, k): v for k, v in t.items()})
            rank = sorted((k for k in names if k in t), key=lambda k: -t[k])
            self.uni[m] = {"majors": [k for k in MAJORS if k in t], "liquid": rank[:100], "top200": rank[:200]}

    def symbols(self, strat):
        u = strat.universe
        return [k for k in u if (strat.market, k) in self._rules] if isinstance(u, list) else self.uni[strat.market].get(u, [])

    def rules(self, market, symbol):
        return self._rules.get((market, symbol)) or Rules()

    def volume(self, market, symbol):
        return self._vol.get((market, symbol), 0.0)

    def book(self, market, symbol, limit=100):
        w = ({100: 5, 1000: 20} if market == "perp" else {100: 5, 1000: 50}).get(limit, 5)
        try:
            return self.rest[market].get(self.PATH[market] + "/depth", weight=w, tries=2, symbol=symbol, limit=limit)
        except ConnectionError as e:
            log.warning("order book %s: %s", symbol, e)
            return None

    def klines(self, market, symbol, tf, limit, start=None, end=None):
        """Closed and running candles as [t, o, h, l, c, volume, quote volume, taker buy quote]."""
        q = dict(symbol=symbol, interval=tf, limit=limit)
        if start is not None:
            q["startTime"] = int(start) * 1000
        if end is not None:
            q["endTime"] = int(end) * 1000
        r = self.rest[market].get(self.PATH[market] + "/klines", weight=kline_weight(market, limit), **q)
        return [[x[0] // 1000, float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5]), float(x[7]), float(x[10])] for x in r]

    def funding_history(self, symbol, start=None, limit=100):
        q = dict(symbol=symbol, limit=limit)
        if start is not None:
            q["startTime"] = int(start) * 1000
        r = self.rest["perp"].get("/fapi/v1/fundingRate", **q)
        return [(round(x["fundingTime"] / 60000) * 60, x["fundingRate"], x.get("markPrice") or None) for x in r]


class Feed:
    """Two web sockets in one background thread. Messages are parsed there and handed to the engine by one worker, in order."""

    def __init__(self, market: LiveMarket, engine, on_gap):
        self.m, self.eng, self.on_gap = market, engine, on_gap
        self.q, self.want = queue.Queue(), {"perp": set(), "spot": set()}
        self.st = {k: {"up": False, "last": 0.0, "since": 0.0, "reconnects": -1, "messages": 0, "error": "", "lag": 0.0, "worst": 0.0, "worst_t": 0} for k in ("perp", "spot")}
        self.inc, self.fund, self.stop = {}, {}, threading.Event()

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._main()), name="feed", daemon=True).start()
        threading.Thread(target=self._work, name="prices", daemon=True).start()

    async def _main(self):
        await asyncio.gather(self._run("perp"), self._run("spot"))

    async def _run(self, m):
        base = ["!miniTicker@arr"] + (["!markPrice@arr@1s"] if m == "perp" else [])
        st, wait = self.st[m], 1
        while not self.stop.is_set():
            try:
                async with websockets.connect(f"{self.m.ep[m + '_ws']}/stream?streams={'/'.join(base)}", max_size=2 ** 24, open_timeout=15, ping_interval=None, max_queue=256) as ws:
                    down = st["last"]
                    st.update(up=True, since=time.time(), error=""); st["reconnects"] += 1; wait, have, n = 1, set(), 1
                    if down:
                        self.q.put(("gap", m, down))
                    last_sub = 0.0
                    while not self.stop.is_set():
                        now = time.time()
                        if now - last_sub > 1 and have != self.want[m]:
                            for method, x in (("SUBSCRIBE", self.want[m] - have), ("UNSUBSCRIBE", have - self.want[m])):
                                x = sorted(x)[:200]
                                if x:
                                    n += 1; await ws.send(json.dumps({"method": method, "params": [f"{s.lower()}@kline_1m" for s in x], "id": n}))
                                    have = have | set(x) if method == "SUBSCRIBE" else have - set(x)
                            last_sub = now
                        if now - st["since"] > 23.5 * 3600:                                  # Binance closes connections after 24 hours
                            break
                        try:
                            msg = await asyncio.wait_for(ws.recv(), 1)
                        except asyncio.TimeoutError:
                            if now - max(st["last"], st["since"]) > 15:
                                raise ConnectionError("no data for 15 seconds")
                            continue
                        x = json.loads(msg)
                        if "stream" in x:
                            st["last"] = time.time(); st["messages"] += 1; self.q.put((x["stream"], m, x["data"]))
            except Exception as e:
                st["error"] = f"{type(e).__name__}: {e}"[:200]; log.warning("%s stream: %s", m, st["error"])
            st["up"] = False
            for k in [k for k in self.inc if k[0] == m]:
                self.inc.pop(k, None)
            await asyncio.sleep(wait); wait = min(30, wait * 2)

    def _work(self):
        while not self.stop.is_set():
            try:
                kind, m, x = self.q.get(timeout=1)
            except queue.Empty:
                continue
            e = x[0].get("E") if isinstance(x, list) and x else x.get("E") if isinstance(x, dict) else None
            if e:                                                                        # how old a price is when it is worked on
                s, now = self.st[m], self.m.now(); s["lag"] = max(0.0, now - e / 1000)
                if s["lag"] >= s["worst"] or now - s["worst_t"] > 3600:
                    s["worst"], s["worst_t"] = s["lag"], now
            try:
                if kind == "gap":
                    self.on_gap(m, x)
                elif kind.endswith("@kline_1m"):
                    self.kline(m, x)
                elif kind.startswith("!miniTicker"):
                    t = int(self.m.now())
                    for r in x:
                        self.m._vol[(m, r["s"])] = float(r["q"]); self.eng.price(m, r["s"], r["c"], r["c"], r["c"], t)
                elif kind.startswith("!markPrice"):
                    self.marks(x)
            except Exception:
                log.exception("while handling %s", kind)

    def kline(self, m, x):
        """Only what is new since the last update: a high counts once, at the moment it was made."""
        k, key = x["k"], (m, x["s"])
        t, h, l, c = k["t"], float(k["h"]), float(k["l"]), float(k["c"]); old = self.inc.get(key)
        self.inc[key] = (t, h, l)
        if old is None:
            h = l = c                                                                     # the minute so far is older than our subscription
        elif old[0] == t:
            h, l = (h if h > old[1] else c), (l if l < old[2] else c)
        self.eng.price(m, x["s"], max(h, c), min(l, c), c, int(self.m.now()))

    def marks(self, rows):
        t = int(self.m.now()); held = {s for (m, s) in self.eng.hot() if m == "perp"}
        for r in rows:
            s, T = r["s"], int(r["T"]) // 1000
            old = self.fund.get(s)
            if old and T > old[0] and s in held and r.get("r") not in (None, ""):          # the settlement at old[0] has just happened
                self.eng.funding(s, old[0], old[1], old[2])
            if r.get("r") not in (None, ""):
                self.fund[s] = (T, r["r"], r["p"])
        self.eng.mark({r["s"]: r["p"] for r in rows if r["s"] in held}, t)
