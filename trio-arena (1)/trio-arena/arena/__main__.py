"""python -m arena            start the Arena with live Binance prices
python -m arena demo       the same app with invented prices (no internet needed)
python -m arena check      recompute every stored number and report
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def config():
    c = {"port": 8020, "data_folder": "var", "paper_account_usdt": 10000, "open_browser": True, "hold_coins": ["BTC", "ETH", "SOL", "BNB", "XRP"], "endpoints": {}}
    p = os.path.join(ROOT, "config", "arena.json")
    if os.path.exists(p):
        c.update(json.load(open(p, encoding="utf-8")))
    return c


def main():
    ap = argparse.ArgumentParser(prog="arena", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="serve", choices=("serve", "demo", "check")); ap.add_argument("--port", type=int); ap.add_argument("--days", type=int, default=60, help="demo: days played before the start")
    ap.add_argument("--fast-days", type=int, default=5, help="demo: days for the 15-minute strategies"); ap.add_argument("--no-browser", action="store_true"); a = ap.parse_args(); c = config()
    from . import VERSION
    from .controls import Controls
    from .db import DB
    from .engine import Engine
    from .store import Store
    from .strategies import roster
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"); logging.getLogger("httpx").setLevel(logging.WARNING)
    folder = os.path.join(ROOT, c["data_folder"]); os.makedirs(folder, exist_ok=True); demo = a.command == "demo"; path = os.path.join(folder, "demo.db" if demo else "arena.db")
    if a.command == "check":
        from . import audit
        if not os.path.exists(path):
            sys.exit("no records yet: start the Arena first")
        db = DB(path); r = audit.run(db)
        for x in r["checks"]:
            print(("ok    " if x["ok"] else "FAULT ") + f"{x['tested']:>8}  {x['name']}" + (f"  ({x['detail']})" if x["detail"] else "") + (f"  note: {x['note']}" if x.get("note") else ""))
        r["t"] = int(time.time()); db.set("audit", r)
        sys.exit(0 if r["ok"] else 1)
    from logging.handlers import RotatingFileHandler
    h = RotatingFileHandler(os.path.join(folder, "arena.log"), maxBytes=2_000_000, backupCount=2, encoding="utf-8"); h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")); logging.getLogger().addHandler(h)
    logging.getLogger("arena").info("version %s, %s", VERSION, a.command)
    lock = None
    if not demo:                                                                    # two copies on one database would double every trade
        import socket
        lock = socket.socket(); port = c["port"] + 1
        try:
            lock.bind(("127.0.0.1", port))
        except OSError:
            sys.exit("the Arena is already running (or port %d is in use)" % port)
    if demo:
        for x in ("", "-wal", "-shm"):
            if os.path.exists(path + x):
                os.remove(path + x)
    db = DB(path); strs = roster(holds=c["hold_coins"] + (db.get("holds", []) or []) + [r["acct"][5:] for r in db.q("SELECT DISTINCT acct FROM events WHERE kind='start' AND acct LIKE 'hold-%'")]); ends = c["endpoints"]; ex = None; store = Store(db); store.load()
    if demo:
        from .mock import Exchange, serve
        print("inventing prices ..."); ex = Exchange()
    from .live import LiveMarket
    from .runner import Runner
    if demo:
        warm(db, strs, ex, store, a, c)
        ends = serve(ex, c["port"] + 2)
    market = LiveMarket(ends); ctl = Controls(db, {s.id: s.defaults for s in strs}); eng = Engine(db, market, strs, ctl, c["paper_account_usdt"]); run = Runner(eng, market, store)
    from .api import build
    import uvicorn
    app = build(eng, run, market, store, market.now, demo); run.start(); port = a.port or c["port"]; url = f"http://127.0.0.1:{port}"
    print(f"\nTRIO Arena {VERSION}{' (demo, invented prices)' if demo else ''}: {url}\nStop with Ctrl+C. Records: {path}\n")
    if c["open_browser"] and not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        run.stop.set(); run.feed.stop.set(); time.sleep(1)


def warm(db, strs, ex, store, a, c):
    """Demo only: plays the invented past through the engine, so that every page has something to show."""
    from .controls import Controls
    from .ctx import DAY, resample
    from .engine import Engine
    from .replay import ReplayMarket, run
    from .store import Store
    st = Store(); U = {"majors": [k for k in ex.syms[:14]], "liquid": ex.syms, "top200": ex.syms}
    for k, b in ex.h.items():
        for m in ("perp", "spot"):
            st.b[(m, k, "15m")] = b; st.b[(m, k, "1h")] = resample(b, 3600); st.b[(m, k, "1d")] = resample(b, DAY)
    end = int(ex.h[ex.syms[0]].t[-1]) + 900; slow, fast = [s for s in strs if s.every != "15m"], [s for s in strs if s.every == "15m"]
    for part, tf, days in ((slow, "1h", a.days), (fast, "15m", a.fast_days)):
        step = {"1h": 3600, "15m": 900}[tf]; t1 = end // step * step; mk = ReplayMarket(st, U, tf); e = Engine(db, mk, part, Controls(db, {s.id: s.defaults for s in part}), c["paper_account_usdt"]); t0 = time.time()
        print(f"playing {days} days for {len(part)} strategies ...", flush=True); run(e, mk, (t1 - days * DAY) // DAY * DAY, t1, snap=3600, observe_last=False)
        print(f"  done in {time.time() - t0:.0f} s", flush=True)
        for s in part:
            if s.every:
                db.set(f"last:{s.id}", t1 // {"1d": DAY, "1h": 3600, "15m": 900}[s.every] * {"1d": DAY, "1h": 3600, "15m": 900}[s.every])
    db.set("seen", end)


if __name__ == "__main__":
    main()
