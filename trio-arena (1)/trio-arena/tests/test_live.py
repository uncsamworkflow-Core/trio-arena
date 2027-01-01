"""The live path from end to end against a stand-in exchange: web sockets, candles, order books, funding, a broken line, a restart, the web API."""
import threading
import time

import httpx
import pytest
import uvicorn
from lab import *

from arena import audit
from arena.api import build
from arena.live import LiveMarket
from arena.mock import Exchange, serve
from arena.runner import Runner

IDS = ["turtle-1", "seykota-breakout", "kk-1d", "a-s4", "money-flow", "grid", "c-trend", "c-rotation", "hold-btc", "s7", "rsi35", "my-desk", "claude-desk"]


def wait(f, s=60):
    t = time.time()
    while time.time() - t < s:
        if f():
            return True
        time.sleep(.2)
    return False


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    ex = Exchange(days=520, symbols=MAJORS + ["ENAUSDT", "PEPEUSDT"], speed=6); ex.funding_every = 60; ends = serve(ex, 18222)
    return ex, ends, str(tmp_path_factory.mktemp("db") / "live.db")


def start(ends, path):
    db = DB(path); ss = roster(IDS + ["hold-sol"], holds=db.get("holds", []) or []); mk = LiveMarket(ends); st = Store(db); st.load(); e = Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss})); r = Runner(e, mk, st); r.start(); return db, e, r, mk, st


def stop(r):
    r.stop.set(); time.sleep(1.2); r.feed.stop.set(); time.sleep(1.5)


def test_live(world):
    ex, ends, path = world; db, e, r, mk, st = start(ends, path); assert wait(lambda: r.ready.is_set(), 90), r.status
    assert not db.events(kinds=["error"]), db.events(kinds=["error"]); assert e.acct["hold-btc"].pos and db.events(kinds=["open"])[0]["data"]["source"] == "order book"
    app = build(e, r, mk, st, mk.now, hosts=("127.0.0.1",)); srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=18223, log_level="error")); threading.Thread(target=srv.run, daemon=True).start(); wait(lambda: srv.started)
    c = httpx.Client(base_url="http://127.0.0.1:18223", trust_env=False, timeout=30); H = {"X-Arena": "1"}
    s = c.get("/api/state").json(); assert s["phase"] == "live" and all(v["up"] for v in s["feeds"].values()) and len(s["rows"]) == len(IDS)
    # nobody else may press buttons or read through another name
    assert c.post("/api/controls/kk-1d", json={"risk_pct": 1}).status_code == 403 and c.post("/api/controls/kk-1d", json={"risk_pct": 1}, headers={**H, "Origin": "http://evil.example"}).status_code == 403 and c.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
    assert c.post("/api/controls/kk-1d", json={"risk_pct": 99}, headers=H).status_code == 400 and c.post("/api/controls/turtle-1", json={"size_mode": "margin", "margin_pct": 5}, headers=H).json()["modified"]
    assert c.post("/api/controls/c-trend", json={"size_mode": "margin"}, headers=H).status_code == 400 and c.post("/api/controls/c-trend", json={"size_mult": .5}, headers=H).status_code == 200
    assert c.post("/api/hold", json={"coin": "NOPE"}, headers=H).status_code == 400 and c.post("/api/hold", json={"coin": "BTC", "hide": True}, headers=H).status_code == 400
    assert c.post("/api/hold", json={"coin": "sol"}, headers=H).status_code == 200 and wait(lambda: e.acct["hold-sol"].pos, 40); w = {x["id"]: x for x in c.get("/api/state").json()["rows"]}; assert w["hold-sol"]["verdict"] == "Reference" and abs(w["hold-sol"]["vs_btc"]) < 20
    c.post("/api/hold", json={"coin": "SOL", "hide": True}, headers=H); assert "hold-sol" not in {x["id"] for x in c.get("/api/state").json()["rows"]} and e.acct["hold-sol"].pos; c.post("/api/hold", json={"coin": "SOL"}, headers=H)
    px = ex.px["ETHUSDT"]; o = dict(symbol="ETHUSDT", side="long", type="market", stop=px * .9, target=px * 1.2, size_mode="margin", margin_pct=10, leverage=3)
    p = c.post("/api/desk/my-desk/preview", json=o, headers=H).json(); assert p["leverage"] == 3 and abs(p["margin_pct"] - 10) < .1
    assert c.post("/api/desk/my-desk/order", json=o, headers=H).status_code == 200; pos = c.get("/api/trades?kind=open").json(); mine = next(x for x in pos if x["acct"] == "my-desk"); assert abs(mine["margin_pct"] - 10) < .3
    assert wait(lambda: any(x["data"]["rate"] for x in db.events(acct="my-desk", kinds=["funding"])), 75)                         # a settlement every minute in this test
    f = db.events(acct="my-desk", kinds=["funding"])[0]["data"]; assert float(f["rate"]) == pytest.approx(ex.rate["ETHUSDT"], abs=1e-8)
    for u in ["/", "/app.js", "/app.css", "/api/strategies", "/api/curves?ids=hold-btc,my-desk", "/api/events", "/api/controls", "/api/checks", "/api/symbols", "/api/export/trades.csv", "/api/export/entries.csv", "/api/export/report.zip", "/api/export/events.csv", "/api/trade/" + mine["id"], "/api/trades?kind=orders", "/api/trades?kind=closed"] + ["/api/strategy/" + i for i in IDS]:
        assert c.get(u).status_code == 200, u
    assert ",'," not in c.get("/api/export/entries.csv").text and "ETHUSDT" in c.get("/api/export/entries.csv").text
    a = c.post("/api/checks/run", headers=H).json(); assert a["ok"], [x for x in a["checks"] if not x["ok"]]; srv.should_exit = True
    # the exchange goes away and comes back
    n = len(db.events(kinds=["gap"])); ex.server.should_exit = True; ex.server.force_exit = True; assert wait(lambda: not r.feed.st["perp"]["up"], 40); time.sleep(6); ex.halt.set(); serve(ex, 18222)
    assert wait(lambda: all(x["up"] for x in r.feed.st.values()), 60) and wait(lambda: len(db.events(kinds=["gap"])) > n, 20); assert not db.events(kinds=["error"])
    # restart: same accounts, nothing twice
    stop(r); eq = {k: a.wallet for k, a in e.acct.items()}; ids = [x["id"] for x in db.events(kinds=["open"])]; time.sleep(3); db2, e2, r2, *_ = start(ends, path)
    assert {k: a.wallet for k, a in e2.acct.items()} == eq; assert wait(lambda: r2.ready.is_set(), 60); assert [x["id"] for x in db2.events(kinds=["open"])][:len(ids)] == ids and len([x for x in db2.events(kinds=["open"], acct="hold-btc")]) == 1
    assert not db2.events(kinds=["error"]); z = audit.run(db2, e2); assert z["ok"], [x for x in z["checks"] if not x["ok"]]; stop(r2)
