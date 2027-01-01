"""A stand-in for Binance with invented prices: same addresses, same message formats. Used by the tests and by `python -m arena demo`,
so the live code can be tried from end to end without the internet."""
from __future__ import annotations

import asyncio
import json
import threading
import time

import numpy as np
from fastapi import WebSocket

from .ctx import DAY, TF, Bars, resample
from .synth import MAJORS, walk

EXTRA = ["PEPEUSDT", "ENAUSDT", "WLDUSDT", "NEARUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "TIAUSDT", "FILUSDT", "ATOMUSDT", "UNIUSDT", "AAVEUSDT", "HBARUSDT", "ICPUSDT", "ETCUSDT"]


class Exchange:
    def __init__(self, days=520, seed=11, symbols=None, speed=1.0, now=None):
        self.syms = symbols or MAJORS + EXTRA; self.speed = speed; self.clock = now or time.time
        t = int(self.clock()); day0 = t // DAY * DAY - days * DAY; full = walk(self.syms, day0, days + 1, seed=seed); cut = t // 900 * 900
        self.h = {k: Bars(a[:, 0].astype(np.int64), *a[:, 1:].T, step=900) for k, a in full.items()}
        self.h = {k: Bars(*(getattr(b, c)[b.t < cut] for c in ("t", "o", "h", "l", "c", "v", "qv", "tbq")), step=900) for k, b in self.h.items()}
        self.px = {k: float(b.c[-1]) for k, b in self.h.items()}
        self.vol = {k: float(np.std(np.diff(np.log(b.c[-2000:])))) / 30 for k, b in self.h.items()}      # per second
        self.live = {k: [] for k in self.syms}                                                          # 1-minute candles since the start
        self.rng = np.random.default_rng(seed + 1); self.t0, self.rate, self.lock = cut, {k: float(self.rng.normal(.0001, .0001)) for k in self.syms}, threading.RLock()
        self.funding_every = 28800
        while self.t0 // 60 * 60 + 60 * len(self.live[self.syms[0]]) < t // 60 * 60 + 60:
            self.minute()

    def minute(self):
        i = len(self.live[self.syms[0]])
        for k in self.syms:
            p = self.px[k]; self.live[k].append([self.t0 + 60 * i, p, p, p, p, 0.0, 0.0, 0.0])

    def tick(self):
        """One second of trading."""
        with self.lock:
            t = int(self.clock())
            while self.live[self.syms[0]][-1][0] < t // 60 * 60:
                self.minute()
            f = self.rng.standard_normal()
            for k in self.syms:
                r = self.vol[k] * self.speed * (.6 * f + .8 * self.rng.standard_normal()); self.px[k] = p = float(f"{self.px[k] * np.exp(r):.6g}")
                b = self.live[k][-1]; q = float(self.h[k].qv[-96:].mean()) / 900 * float(self.rng.exponential())
                b[2], b[3], b[4] = max(b[2], p), min(b[3], p), p; b[5] += q / p; b[6] += q; b[7] += q * float(np.clip(.5 + .1 * np.sign(r) + .1 * self.rng.standard_normal(), 0, 1))

    def base(self, k):
        a = np.array(self.live[k]).T; b = self.h[k]
        return Bars(*(np.r_[getattr(b, c), a[i]] for i, c in enumerate(("t", "o", "h", "l", "c", "v", "qv", "tbq"))), step=900)

    def klines(self, k, tf, limit, start, end):
        with self.lock:
            s = TF[tf]
            if tf == "1m":
                b = self.h[k]; out = []
                lo = (start or self.t0) ; j = int(np.searchsorted(b.t, lo - 899))
                for n in range(max(0, j), len(b)):                                                    # a 15-minute candle cut into 15 pieces: open, low, high, close
                    o, h, l, c = b.o[n], b.h[n], b.l[n], b.c[n]; path = np.r_[np.linspace(o, l, 5), np.linspace(l, h, 6)[1:], np.linspace(h, c, 7)[1:]]
                    out += [[int(b.t[n]) + 60 * i, path[i], max(path[i], path[i + 1]), min(path[i], path[i + 1]), path[i + 1], b.v[n] / 15, b.qv[n] / 15, b.tbq[n] / 15] for i in range(15)]
                    if len(out) > limit + 30:
                        break
                else:
                    out += [list(x) for x in self.live[k]]
            else:
                b = self.base(k); x = resample(b.tail(limit * s // 900 + 5000), s)
                out = [[int(x.t[i]), x.o[i], x.h[i], x.l[i], x.c[i], x.v[i], x.qv[i], x.tbq[i]] for i in range(len(x))]
            out = [r for r in out if (start is None or r[0] >= start) and (end is None or r[0] <= end)]
            out = out[:limit] if start is not None else out[-limit:]
            f = lambda v: f"{v:.8f}"
            return [[r[0] * 1000, f(r[1]), f(r[2]), f(r[3]), f(r[4]), f(r[5]), (r[0] + s) * 1000 - 1, f(r[6]), 10, f(r[7] / r[4]), f(r[7]), "0"] for r in out]


def serve(ex: Exchange, port: int):
    """Starts REST and web sockets on one local port. Returns the endpoints for LiveMarket."""
    from fastapi import FastAPI
    import uvicorn
    app = FastAPI()
    tick = lambda p: 10.0 ** (int(np.floor(np.log10(p))) - 5)

    def info(spot):
        out = []
        for k in ex.syms:
            t = tick(ex.px[k]); step = 10.0 ** -max(0, int(np.floor(np.log10(ex.px[k]))) + 2)
            f = [{"filterType": "PRICE_FILTER", "tickSize": f"{t:.10f}"}, {"filterType": "LOT_SIZE", "stepSize": f"{step:.8f}", "minQty": f"{step:.8f}"}, {"filterType": "NOTIONAL", "minNotional": "5"} if spot else {"filterType": "MIN_NOTIONAL", "notional": "5"}]
            out.append({"symbol": k, "baseAsset": k[:-4], "quoteAsset": "USDT", "status": "TRADING", "contractType": "PERPETUAL", "underlyingType": "COIN", "maintMarginPercent": "2.5", "filters": f})
        return {"symbols": out}

    def day(k):
        b = ex.h[k]; return {"symbol": k, "quoteVolume": str(float(b.qv[-96:].sum()))}
    for pre, spot in (("/fapi/v1", False), ("/api/v3", True)):
        app.get(pre + "/exchangeInfo")(lambda spot=spot: info(spot))
        app.get(pre + "/time")(lambda: {"serverTime": int(ex.clock() * 1000)})
        app.get(pre + "/ticker/24hr")(lambda: [day(k) for k in ex.syms])

        @app.get(pre + "/klines")
        def klines(symbol: str, interval: str, limit: int = 500, startTime: int = None, endTime: int = None):
            return ex.klines(symbol, interval, limit, None if startTime is None else startTime // 1000, None if endTime is None else endTime // 1000)

        @app.get(pre + "/depth")
        def depth(symbol: str, limit: int = 100):
            p, t = ex.px[symbol], tick(ex.px[symbol]); q = float(ex.h[symbol].qv[-96:].sum()) / 86400 * 3 / p; r = np.random.default_rng(int(time.time() * 10) % 2 ** 31)
            f = lambda i, s: [f"{p + s * (i + .5) * t:.10f}", f"{q * (1 + i / 8) * r.uniform(.4, 1.6):.6f}"]
            return {"bids": [f(i, -1) for i in range(limit)], "asks": [f(i, 1) for i in range(limit)]}

    @app.get("/fapi/v1/fundingRate")
    def funding(symbol: str, startTime: int = 0, limit: int = 100):
        n = ex.funding_every; now = int(ex.clock()); T = [t for t in range(max(startTime // 1000 + n - 1, now - 40 * DAY) // n * n, now + 1, n)][:limit] if startTime else [now // n * n - i * n for i in range(limit)][::-1]
        return [{"symbol": symbol, "fundingTime": t * 1000 + 3, "fundingRate": f"{ex.rate[symbol]:.8f}", "markPrice": f"{ex.px[symbol]:.8f}", "rateType": "Regular"} for t in T]

    async def stream(ws: WebSocket, perp: bool):
        await ws.accept(); subs = set((ws.query_params.get("streams") or "").split("/"))

        async def listen():
            while True:
                m = json.loads(await ws.receive_text())
                (subs.update if m["method"] == "SUBSCRIBE" else subs.difference_update)(m["params"]); await ws.send_text(json.dumps({"result": None, "id": m["id"]}))
        job = asyncio.create_task(listen())
        try:
            while not job.done():
                E = int(ex.clock() * 1000)
                if "!miniTicker@arr" in subs:
                    await ws.send_text(json.dumps({"stream": "!miniTicker@arr", "data": [{"e": "24hrMiniTicker", "E": E, "s": k, "c": repr(ex.px[k]), "o": "0", "h": "0", "l": "0", "v": "0", "q": day(k)["quoteVolume"]} for k in ex.syms]}))
                if perp and "!markPrice@arr@1s" in subs:
                    n = ex.funding_every
                    await ws.send_text(json.dumps({"stream": "!markPrice@arr@1s", "data": [{"e": "markPriceUpdate", "E": E, "s": k, "p": repr(ex.px[k]), "i": repr(ex.px[k]), "r": f"{ex.rate[k]:.8f}", "T": (E // 1000 // n + 1) * n * 1000} for k in ex.syms]}))
                for s in [x for x in subs if x.endswith("@kline_1m")]:
                    k = s.split("@")[0].upper(); b = ex.live[k][-1]
                    await ws.send_text(json.dumps({"stream": s, "data": {"e": "kline", "E": E, "s": k, "k": {"t": b[0] * 1000, "T": b[0] * 1000 + 59999, "s": k, "i": "1m", "o": repr(b[1]), "c": repr(b[4]), "h": repr(b[2]), "l": repr(b[3]), "v": repr(b[5]), "q": repr(b[6]), "x": False}}}))
                await asyncio.sleep(1)
        except Exception:
            pass
        finally:
            job.cancel()

    @app.websocket("/market/stream")
    async def w1(ws: WebSocket):
        await stream(ws, True)

    @app.websocket("/stream")
    async def w2(ws: WebSocket):
        await stream(ws, False)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")); threading.Thread(target=srv.run, name="mock", daemon=True).start()
    halt = threading.Event()

    def beat():
        while not halt.is_set():
            ex.tick(); halt.wait(max(.05, 1 - ex.clock() % 1))
    threading.Thread(target=beat, name="mock-prices", daemon=True).start()
    while not srv.started:
        time.sleep(.05)
    ex.halt, ex.server = halt, srv
    return {"perp_rest": f"http://127.0.0.1:{port}", "spot_rest": f"http://127.0.0.1:{port}", "perp_ws": f"ws://127.0.0.1:{port}/market", "spot_ws": f"ws://127.0.0.1:{port}"}
