"""The local web server. It listens on this computer only and never talks to an exchange account."""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
import zipfile
from decimal import Decimal as D
from urllib.parse import urlparse

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import VERSION, audit, stats
from .controls import DEFAULTS, FIELDS, OPTIONAL
from .ctx import DAY, TF
from .db import dumps
from .strategies.baselines import Hold

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
CONF = os.path.join(os.path.dirname(WEB), "config")


def out(x):
    """Decimals become numbers for the screen; the exact values stay in the event list."""
    if isinstance(x, D):
        return float(x)
    if isinstance(x, dict):
        return {str(k): out(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [out(v) for v in x]
    if hasattr(x, "item"):
        x = x.item()
    if isinstance(x, float) and x != x:
        return None
    return x


def build(eng, runner, market, store, clock, demo=False, hosts=("127.0.0.1", "localhost")):
    app = FastAPI(title="TRIO Arena", docs_url=None, redoc_url=None, openapi_url=None)
    db = eng.db
    evidence = json.load(open(os.path.join(CONF, "evidence.json"))) if os.path.exists(os.path.join(CONF, "evidence.json")) else {}
    cache, cache_keep = {}, {}

    def cached(key, ttl, f):
        x = cache.get(key)
        if not x or time.time() - x[0] > ttl:
            x = cache[key] = (time.time(), f())
        return x[1]

    @app.middleware("http")
    async def guard(req: Request, nxt):
        host = (req.headers.get("host") or "").rsplit(":", 1)[0]
        if host not in hosts:
            return JSONResponse({"detail": "this app only answers on this computer"}, 403)
        if req.method != "GET":                                                             # other websites cannot press buttons here
            o = req.headers.get("origin")
            if req.headers.get("x-arena") != "1" or (o and urlparse(o).hostname not in hosts):
                return JSONResponse({"detail": "refused: not sent by the Arena page"}, 403)
        r = await nxt(req)
        r.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.exception_handler(ValueError)
    async def bad(_, e):
        return JSONResponse({"detail": str(e)}, 400)

    def need(sid):
        if sid not in eng.strats:
            raise HTTPException(404, "unknown strategy")
        return eng.strats[sid]

    def row(sid, now):
        x = stats.account(eng, sid, now); x["halt"] = eng.blocked(sid, now) if x["on"] else None
        return x

    def rows():
        now = int(clock())
        return cached("rows", 1.5, lambda: versus([row(s, now) for s in shown()], now))

    def hidden():
        return set(db.get("hidden", []) or [])

    def shown():
        h = hidden(); return [s for s in list(eng.strats) if s not in h]

    def versus(rs, now):
        """Result minus that of Hold BTC over the same days: accounts that opened later are compared from their own first day."""
        b = eng.acct.get("hold-btc")
        for r in rs:
            k = ("vs", r["id"])
            if b and k not in cache_keep:
                t = db.q("SELECT MIN(t) t FROM events WHERE acct=? AND kind='start'", (r["id"],))[0]["t"] or 0
                q = db.q("SELECT equity FROM equity WHERE acct='hold-btc' AND t>=? ORDER BY t LIMIT 1", (t,)) if t > (db.q("SELECT MIN(t) t FROM events WHERE acct='hold-btc' AND kind='start'")[0]["t"] or 0) + 3600 else []
                first = t <= (db.q("SELECT MIN(t) t FROM events WHERE acct='hold-btc' AND kind='start'")[0]["t"] or 0) + 3600
                if q or first:
                    cache_keep[k] = (t, float(b.start) if first else q[0]["equity"])
            t, e0 = cache_keep.get(k, (now, float(eng.equity("hold-btc")) if b else None))      # opened minutes ago: nothing to compare yet; r["since"] = t
            r["vs_btc"] = None if not e0 else r["net"] - (float(eng.equity("hold-btc")) / e0 - 1) * 100
        return rs

    def position(sid, p):
        with eng.lock:
            eq = eng.equity(sid); px = eng.px(sid, p.symbol) or p.entry; r = eng.tr[p.trade]; x = eng.acct[sid].trades[p.trade]
            un = p.pnl(px); risk = p.open_risk(); liq = p.liq(); c0 = D(r["equity0"])
            realised = x["price"] - x["slippage"] - x["fees"] + x["funding"]
            first = None if x["norisk"] or x["risk"] <= 0 else x["risk"]
            return {"id": p.trade, "acct": sid, "short": eng.strats[sid].short, "symbol": p.symbol, "side": p.side, "opened": p.opened, "entry": p.entry, "price": px, "qty": p.qty,
                    "net_pct": (un + realised) / c0 * 100, "R": None if first is None else (un + realised) / first, "move_pct": p.side * (d_(px) / p.entry - 1) * 100,
                    "notional_pct": p.qty * d_(px) / eq * 100 if eq > 0 else None, "margin_pct": (p.margin if p.perp else p.qty * d_(px)) / eq * 100 if eq > 0 else None, "leverage": p.qty * p.entry / p.margin,
                    "stop": None if any(u.stop is None for u in p.units) else (min if p.side > 0 else max)(u.stop for u in p.units), "risk_pct": None if risk is None else risk / eq * 100, "liq": liq,
                    "units": [{"tag": u.tag, "qty": u.qty, "entry": u.price, "stop": u.stop, "target": u.target, "stop_why": u.stop_why, "opened": u.opened} for u in p.units],
                    **stats.excursion({**r, "entry": float(p.entry), "exit": None}), "entries": [stats.entry_view(y, p.side) for y in (r.get("entries") or {}).values()], "fees_pct": x["fees"] / c0 * 100, "funding_pct": x["funding"] / c0 * 100, "perp": p.perp}

    def d_(x):
        return x if isinstance(x, D) else D(str(x))

    def orders(sid):
        with eng.lock:
            res = []
            for w in eng.orders[sid]:
                last = eng.last.get((eng.mkt(sid), w.o.symbol))
                res.append({"acct": sid, "short": eng.strats[sid].short, "symbol": w.o.symbol, "side": w.o.side, "type": w.o.type, "price": w.price, "stop": w.stop, "target": w.target, "tag": w.o.tag, "why": w.o.why, "created": w.created,
                            "last": last[0] if last else None, "away_pct": None if not last else (w.price / last[0] - 1) * 100, "share_pct": w.info.get("share") and d_(w.info["share"]) * 100, "margin_pct": w.info.get("margin_share") and d_(w.info["margin_share"]) * 100})
            return sorted(res, key=lambda r: abs(r["away_pct"]) if r["away_pct"] is not None else 1e9)

    def view_trade(r):
        x = {k: r.get(k) for k in ("id", "acct", "symbol", "side", "opened", "closed", "entry", "exit", "net_pct", "R", "exit_why", "best", "worst", "fills")}
        c0 = float(r["equity0"]); x["short"] = eng.strats[r["acct"]].short if r["acct"] in eng.strats else r["acct"]
        x.update(stats.excursion(r)); x["entries"] = [stats.entry_view(y, r["side"]) for y in (r.get("entries") or {}).values()]
        x["parts"] = {"price": float(r["price"]) / c0 * 100, "slippage": -float(r["slippage"]) / c0 * 100, "fees": -float(r["fees"]) / c0 * 100, "funding": float(r["funding"]) / c0 * 100}
        return x

    # ------------------------------------------------------------------ reading
    @app.get("/api/state")
    def state():
        now = int(clock()); st = runner.status if runner else {"phase": "replay", "detail": ""}
        feeds = {} if not runner else {k: {"up": v["up"], "age": round(time.time() - v["last"], 1) if v["last"] else None, "lag": round(v["lag"], 1), "worst": round(v["worst"], 1), "reconnects": max(0, v["reconnects"]), "error": v["error"]} for k, v in runner.feed.st.items()}
        return out({"version": VERSION, "demo": demo, "now": now, "phase": st["phase"], "detail": st.get("detail"), "feeds": feeds, "cycle": st.get("cycle"), "clock_offset": st.get("clock_offset", 0), "stale": len(st.get("stale") or {}),
                    "next": {tf: (now // s + 1) * s for tf, s in (("15m", 900), ("1h", 3600), ("1d", DAY))}, "rows": rows(), "coins": sum(1 for k in eng.last if k[0] == "perp")})

    @app.get("/api/curves")
    def curves(ids: str = ""):
        want = [i for i in ids.split(",") if i in eng.acct][:12]; res = {}
        for sid in want:
            s = float(eng.acct[sid].start or 1); c = cached("curve" + sid, 20, lambda sid=sid: stats.curve(db, sid))
            res[sid] = [[r["t"], (r["equity"] / s - 1) * 100] for r in c] + [[int(clock()), float(eng.equity(sid)) / s * 100 - 100]]
        return out(res)

    @app.get("/api/strategies")
    def strategies():
        return out([{"id": s.id, "name": s.name, "short": s.short, "group": s.group, "label": s.label, "owner": s.owner, "market": s.market, "side": s.side, "every": s.every, "idea": s.card["idea"], "coins": len(market.symbols(s)) if s.every else None} for s in eng.strats.values() if s.id in set(shown())])

    @app.get("/api/strategy/{sid}")
    def strategy(sid: str):
        s = need(sid); now = int(clock()); a = eng.acct[sid]; w = eng.watch.get(sid) or {"t": None, "rows": []}
        with eng.lock:
            pos = [position(sid, p) for p in list(a.pos.values())]
        rows_ = []
        for r in w["rows"]:
            last = eng.last.get((s.market, r["symbol"])); rows_.append({**r, "last": last[0] if last else None, "away_pct": (r["trigger"] / float(last[0]) - 1) * 100 if r.get("trigger") and last else None})
        return out({"stats": row(sid, now), "card": s.card, "universe": s.universe if isinstance(s.universe, list) else {"majors": "14 large coins", "liquid": "the 100 most traded coins", "top200": "the 200 most traded coins"}[s.universe], "evidence": evidence.get(sid),
                    "controls": eng.controls.get(sid), "own": eng.controls.base[sid], "positions": pos, "orders": orders(sid), "watch_t": w["t"], "watch": rows_, "closed": [view_trade(x) for x in eng.closed[sid][-200:][::-1]],
                    "note": ("the size rule has cut its traded account size " + str(eng.mem[sid].get("cuts")) + " times this year") if eng.mem[sid].get("cuts") else None})

    @app.get("/api/trades")
    def trades(kind: str = "open", limit: int = 300):
        if kind == "open":
            with eng.lock:
                return out(sorted((position(s, p) for s, a in eng.acct.items() for p in list(a.pos.values())), key=lambda x: -x["opened"]))
        if kind == "orders":
            return out([x for s in eng.acct for x in orders(s)][:1500])
        return out([view_trade(json.loads(r["data"])) for r in db.q("SELECT data FROM trades WHERE closed IS NOT NULL ORDER BY closed DESC, id LIMIT ?", (max(1, min(limit, 5000)),))])

    @app.get("/api/trade/{tid}")
    def trade(tid: str):
        r = db.q("SELECT data FROM trades WHERE id=?", (tid,))
        if not r:
            raise HTTPException(404, "unknown trade")
        t = json.loads(r[0]["data"]); s = eng.strats[t["acct"]]; p = eng.acct[s.id].pos.get(t["symbol"]); live = p and p.trade == tid
        a, b = t["opened"], t.get("closed") or int(clock()); span = b - a
        tf = "15m" if span < 2 * DAY and len(store.get(s.market, t["symbol"], "15m")) else "1h" if span < 14 * DAY and len(store.get(s.market, t["symbol"], "1h")) else "1d"
        k = store.get(s.market, t["symbol"], tf)
        if not len(k):
            tf = next((x for x in ("15m", "1h", "1d") if len(store.get(s.market, t["symbol"], x))), "1d"); k = store.get(s.market, t["symbol"], tf)
        pad = max(40 * k.step, span // 3); i, j = np.searchsorted(k.t, a - pad), np.searchsorted(k.t, b + pad // 2)
        i = max(i, j - 400)
        v = view_trade(t)
        if live:                                                                            # the open part at the current price, split the same way as a closed trade
            with eng.lock:
                now_, c0 = d_(eng.px(s.id, p.symbol) or p.entry), D(t["equity0"])
                slip = sum((p.side * u.qty * (u.price - u.mid) for u in p.units), D(0)); v["parts"]["price"] += float((p.pnl(now_) + slip) / c0 * 100); v["parts"]["slippage"] -= float(slip / c0 * 100)
        return out({"trade": v, "open": position(s.id, p) if live else None, "strategy": {"id": s.id, "name": s.name, "market": s.market, "label": s.label},
                    "events": [{**e, "data": e["data"]} for e in db.events(trade=tid, limit=800)], "tf": tf, "candles": [[int(k.t[n]), k.o[n], k.h[n], k.l[n], k.c[n]] for n in range(i, j)]})

    @app.get("/api/events")
    def events(acct: str = "", kinds: str = "", after: int = 0, limit: int = 200, before: int = 0):
        k = [x for x in kinds.split(",") if x] or None; e = db.events(acct=acct or None, kinds=k, after=after, limit=min(limit, 1000), desc=True)
        return out([{**x, "short": eng.strats[x["acct"]].short if x["acct"] in eng.strats else "Arena"} for x in e if not before or x["id"] < before])

    @app.get("/api/symbols")
    def symbols():
        return out(sorted(({"symbol": s, "price": p[0], "volume": market.volume("perp", s)} for (m, s), p in list(eng.last.items()) if m == "perp"), key=lambda x: -x["volume"])[:400])

    # ------------------------------------------------------------------ controls
    @app.get("/api/controls")
    def controls():
        return out({"fields": {k: {"min": v[1], "max": v[2], "optional": k in OPTIONAL, "type": "choice" if isinstance(v[0], tuple) else v[0].__name__} for k, v in FIELDS.items()}, "defaults": DEFAULTS,
                    "rows": [{"id": s, "name": x.name, "short": x.short, "group": x.group, "label": x.label, "now": eng.controls.get(s), "own": eng.controls.base[s], "modified": eng.controls.modified(s), "portfolio": x.portfolio} for s, x in eng.strats.items() if s in set(shown())], "holds": [{"id": s, "coin": x.universe[0][:-4], "hidden": s in hidden()} for s, x in eng.strats.items() if x.reference]})

    @app.post("/api/controls/{sid}")
    async def set_controls(sid: str, req: Request):
        s = need(sid); x = await req.json()
        if s.portfolio and x.get("size_mode", "rule") != "rule":
            raise ValueError("this strategy holds target weights: change its size with the multiplier")
        with eng.lock, db:
            if x.get("reset"):
                x = {k: v for k, v in eng.controls.base[sid].items() if k in FIELDS}
            old, new = eng.controls.set(sid, x)
            if new:
                db.event(int(clock()), sid, "control", None, None, {"old": old, "new": new, "why": "changed on the Controls page"})
        cache.clear()
        return out({"now": eng.controls.get(sid), "modified": eng.controls.modified(sid)})

    # ------------------------------------------------------------------ desks
    def desk(sid):
        if sid not in ("my-desk", "claude-desk"):
            raise HTTPException(404, "not a desk")

    @app.post("/api/desk/{sid}/preview")
    async def preview(sid: str, req: Request):
        desk(sid); return out(eng.desk_preview(sid, await req.json(), int(clock())))

    @app.post("/api/desk/{sid}/order")
    def order_(sid: str, x: dict):
        desk(sid); cache.clear(); return out(eng.desk_order(sid, x, int(clock())))

    @app.post("/api/desk/{sid}/change")
    def change(sid: str, x: dict):
        desk(sid); eng.desk_change(sid, x, int(clock())); cache.clear(); return {"ok": True}

    @app.post("/api/hold")
    def hold(x: dict):
        """Adds a coin to hold, or hides / shows one. Records are never deleted."""
        c = str(x.get("coin", "")).upper().strip().removesuffix("USDT"); sid = f"hold-{c.lower()}"; h = hidden()
        if x.get("hide"):
            if sid not in eng.strats or sid == "hold-btc":
                raise ValueError("Hold BTC is the yardstick and always stays" if sid == "hold-btc" else "this coin is not in the list")
            db.set("hidden", sorted(h | {sid}))
        elif sid in eng.strats:
            db.set("hidden", sorted(h - {sid}))
        else:
            if not c.isalnum() or ("spot", c + "USDT") not in eng.last:
                raise ValueError(f"{c or 'an empty name'} has no live spot price against USDT on Binance")
            if sum(s.reference for s in eng.strats.values()) >= 30:
                raise ValueError("30 held coins are the most")
            s = Hold(c); eng.add(s); db.set("holds", [*(db.get("holds", []) or []), c])
            if runner:
                runner.fresh.append(s)
        cache.clear(); return {"ok": True}

    @app.get("/api/news")
    def get_news():
        now = clock(); return {k: v for k, v in (db.get("news", {}) or {}).items() if v > now}

    @app.post("/api/news")
    def set_news(x: dict):
        s = str(x.get("symbol", "")).upper(); n = db.get("news", {}) or {}
        if ("perp", s) not in eng.last:
            raise ValueError(f"no live price for {s or 'an empty symbol'}")
        h = float(x.get("hours", 24)); now = int(clock())
        if not 0 <= h <= 72:
            raise ValueError("hours must be between 0 and 72")
        n = {k: v for k, v in n.items() if v > now}; n[s] = now + int(h * 3600)
        if h == 0:
            n.pop(s)
        db.set("news", n); eng.extras["news"] = {k: True for k in n}; eng.note(now, "news", f"news flag {'removed' if h == 0 else f'set for {h:g} hours'}", symbol=s)
        return n

    # ------------------------------------------------------------------ checks and files
    @app.get("/api/checks")
    def checks():
        last = db.get("audit")
        q = lambda s: db.q(s)[0]["n"]
        return out({"last": last, "events": q("SELECT COUNT(*) n FROM events"), "candles": q("SELECT COUNT(*) n FROM candles"), "faults": db.events(kinds=["error"], limit=20, desc=True), "gaps": db.events(kinds=["gap"], limit=10, desc=True),
                    "status": runner.status if runner else None, "rest": None if not hasattr(market, "rest") else {k: {"calls": r.calls, "errors": r.errors, "last_error": r.last_error} for k, r in market.rest.items()}})

    busy = threading.Lock()

    @app.post("/api/checks/run")
    def run_checks():
        if not busy.acquire(blocking=False):
            raise ValueError("a check is already running")
        try:
            with eng.lock:
                r = audit.run(db, eng)
            r["t"] = int(clock()); db.set("audit", r); return out(r)
        finally:
            busy.release()

    @app.get("/api/export/report.zip")
    def report():
        """Everything needed to study a run, in one file."""
        now = int(clock()); f = io.BytesIO(); js = lambda x: dumps(out(x)) if not isinstance(x, str) else x
        with eng.lock:
            chk = audit.run(db, eng); chk["t"] = now; db.set("audit", chk)
            full = {"version": VERSION, "demo": demo, "written": now, "accounts": [row(x, now) for x in eng.strats], "controls": {x: eng.controls.get(x) for x in eng.strats}, "checks": chk, "status": state(),
                    "positions": [position(x, p) for x, a in eng.acct.items() for p in list(a.pos.values())], "orders": [o for x in eng.acct for o in orders(x)], "watch": eng.watch, "stock_tokens_left_out": getattr(market, "stocks", [])}
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("report.json", js(full)); z.writestr("trades.csv", table_csv("trades")); z.writestr("entries.csv", table_csv("entries")); z.writestr("events.csv", table_csv("events"))
            b = io.StringIO(); w = csv.writer(b); w.writerow(("strategy", "t", "net_pct"))
            for x, a in eng.acct.items():
                w.writerows((x, r["t"], round((r["equity"] / float(a.start or 1) - 1) * 100, 5)) for r in db.q("SELECT t, equity FROM equity WHERE acct=? ORDER BY t", (x,)))
            z.writestr("equity.csv", b.getvalue())
            log = os.path.join(os.path.dirname(db.path), "arena.log") if db.path != ":memory:" else ""
            if os.path.exists(log):
                z.writestr("arena.log", open(log, encoding="utf-8", errors="replace").read()[-400000:])
        return Response(f.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="arena_report_{time.strftime("%Y-%m-%d", time.gmtime(now))}.zip"'})

    @app.get("/api/export/{what}.csv")
    def export(what: str):
        return Response(table_csv(what), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="arena_{what}.csv"'})

    def table_csv(what):
        f = io.StringIO(); w = csv.writer(f)
        safe = lambda v: "'" + v if v and isinstance(v, str) and v[0] in "=+-@" and not v[1:2].isdigit() else v          # no formulas in a spreadsheet
        if what == "trades":
            w.writerow("id strategy symbol side opened_utc closed_utc entry exit price_result slippage fees funding net net_pct_of_account R exit_reason highest lowest best_move_pct worst_move_pct best_R worst_R first_stop_pct kept_pct_of_best_move".split())
            for r in db.q("SELECT data FROM trades WHERE closed IS NOT NULL ORDER BY closed"):
                t = json.loads(r["data"]); u = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(x))
                w.writerow([safe(v) for v in (t["id"], t["acct"], t["symbol"], "long" if t["side"] > 0 else "short", u(t["opened"]), u(t["closed"]), t["entry"], t["exit"], t["price"], t["slippage"], t["fees"], t["funding"], t["net"], t["net_pct"], t["R"], t["exit_why"], *(stats.excursion(t)[k] for k in ("highest", "lowest", "best_pct", "worst_pct", "best_R", "worst_R", "stop_pct", "kept")))])
        elif what == "entries":
            K = "tag entry stop exit highest lowest best_pct worst_pct best_R worst_R kept".split(); u = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(x)) if x else ""
            w.writerow(["trade", "strategy", "symbol", "side", "opened_utc", "closed_utc", "best_at_utc", "worst_at_utc", "exit_reason", "from_whole_trade", *K])
            for r in db.q("SELECT data FROM trades ORDER BY opened"):
                t = json.loads(r["data"])
                for y in (t.get("entries") or {}).values():
                    v = stats.entry_view(y, t["side"]); w.writerow([safe(z) for z in (t["id"], t["acct"], t["symbol"], "long" if t["side"] > 0 else "short", u(v["t"]), u(v["out_t"]), u(v["best_t"]), u(v["worst_t"]), v["why"], bool(v["whole"]), *(v[k] for k in K))])
        elif what == "events":
            w.writerow("id utc strategy kind symbol trade data hash".split())
            for r in db.q("SELECT * FROM events ORDER BY id"):
                w.writerow([safe(v) for v in (r["id"], time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["t"])), r["acct"] or "", r["kind"], r["symbol"] or "", r["trade"] or "", r["data"], r["hash"])])
        else:
            raise HTTPException(404, "unknown file")
        return f.getvalue()

    @app.get("/")
    def home():
        return FileResponse(os.path.join(WEB, "index.html"))

    app.mount("/", StaticFiles(directory=WEB), name="web")
    return app
