"""The money: hand-calculated cases, limits, restarts, faults, and the separate audit."""
from decimal import Decimal as D

import pytest
from lab import *

from arena import audit
from arena.engine import Order
from arena.market import Market, Rules
from arena.money import Account, liquidation_price, net, step_down, tick_round, walk_book
from arena.strategies.base import Strategy

M = "perp"


class Fixed(Market):
    """An order book with a fixed spread around `mid`."""
    mid = 100.0

    def rules(self, market, symbol):
        return Rules(D("0.01"), D("0.001"), D("0.001"), D(5), D("0.025"))

    def book(self, market, symbol, limit=100):
        m = self.mid
        return {"bids": [[m - .05, 10], [m - .15, 1000]], "asks": [[m + .05, 10], [m + .15, 1000]]}


class Script(Strategy):
    """Does what the test tells it to do."""
    id = name = short = "t"; every = "1d"; todo = []
    card = {}

    def plan(self, ctx, me):
        x, self.todo = self.todo, []
        return x


def make(ctl=None, db=None, cls=Script):
    db = db or DB(); s = cls(); mk = Fixed(); e = Engine(db, mk, [s], Controls(db, {"t": ctl or {}})); e.begin(1000)
    return e, s, mk


class C:
    now, s, extras = 1000, {}, {}


def act(e, s, *orders, t=1000):
    s.todo = list(orders); e.price(M, "X", e.market.mid, e.market.mid, e.market.mid, t); e.close("t", C, t, live=True)


def test_one_trade_by_hand():
    e, s, mk = make({"leverage": 5})
    act(e, s, Order("X", "enter", 1, qty=.15, stop=95, target=110))
    a = e.acct["t"]; p = a.pos["X"]
    # 15% of 10000 = 1500 at the last price of 100 = 15 coins: 10 at 100.05 and 5 at 100.15
    assert p.qty == 15 and abs(p.entry - (D("1000.5") + D("500.75")) / 15) < D("1E-15")
    fee_in = D("1501.25") * D("0.0005"); assert a.wallet == 10000 - fee_in.quantize(D("1E-8"))
    e.funding("X", 2000, "0.0001", "101")                                                     # long pays 15 x 101 x 0.0001 = 0.1515
    e.funding("X", 2000, "0.0001", "101"); assert a.parts["funding"] == D("-0.1515")           # and only once
    mk.mid = 110.0; e.price(M, "X", 110, 104, 110, 3000)                                       # target at 110: 10 sold at 109.95, 5 at 109.85
    t = e.closed["t"][0]; out = D("1099.5") + D("549.25"); fee_out = out * D("0.0005")
    want = out - D("1501.25") - fee_in - fee_out - D("0.1515")
    assert abs(D(t["net"]) - want) < D("1E-7") and abs(a.wallet - 10000 - want) < D("1E-7")
    assert D(t["price"]) == 150 and abs(D(t["slippage"]) - D("2.5")) < D("1E-12")                               # mid to mid 15 x 10; slippage 1.25 each way
    assert t["R"] == pytest.approx(float(want) / (1501.25 - 15 * 95)) and a.check() == 0 and not a.pos


def test_short_mirror():
    e, s, mk = make(); act(e, s, Order("X", "enter", -1, qty=.10, stop=105)); a = e.acct["t"]
    assert a.pos["X"].entry == D("99.95"); e.funding("X", 2000, "0.0002", "100"); assert a.parts["funding"] == D("0.2")      # shorts receive
    mk.mid = 105.2; e.price(M, "X", 105.2, 105.2, 105.2, 3000); t = e.closed["t"][0]
    assert t["exit"] == pytest.approx(105.25) and D(t["net"]) < 0 and t["exit_why"] == "stop" and t["R"] < -1


def test_liquidation_price_and_loss():
    for side in (1, -1):
        lq = liquidation_price(side, 2, 100, 20, "0.025"); assert abs(20 + side * 2 * (lq - 100) - 2 * lq * D("0.025")) < D("1E-20")   # margin left = maintenance margin
    class Bold(Script):
        lev_no_stop = 10
    e, s, mk = make({"leverage": 10}, cls=Bold); act(e, s, Order("X", "enter", 1, qty=.05)); a = e.acct["t"]; p = a.pos["X"]
    m, lq, w = p.margin, p.liq(), a.wallet; e.mark({"X": float(lq) * 1.001}, 1500); assert a.pos
    e.mark({"X": float(lq) * .999}, 1600); assert not a.pos and abs(a.wallet - (w - m)) < D("1E-8")                         # the margin is lost, nothing more
    assert audit.run(e.db, e)["ok"]


def test_leverage_keeps_liquidation_behind_the_stop():
    for stop in (50, 80, 90, 95, 97, 99):
        for side in (1, -1):
            s = 200 - stop if side < 0 else stop; lev = Engine.pick_leverage(20, D(100), D(s), "0.025", True); lq = liquidation_price(side, 1, 100, D(100) / lev, "0.025")
            assert 1 <= lev <= 20 and (lq is None or lev == 1 or abs(100 - lq) >= D("1.49") * abs(100 - s))


@pytest.mark.parametrize("mode,val", [("risk", 1.0), ("risk", .25), ("margin", 10.0), ("margin", 3.0)])
def test_size_controls(mode, val):
    e, s, mk = make({"size_mode": mode, mode + "_pct": val, "leverage": 4, "max_slip_bp": 1000}); act(e, s, Order("X", "enter", 1, qty=.5, stop=96)); x = ev(e, "open")[0]["data"]; q, z = float(x["qty"]), x["sizing"]
    if mode == "risk":
        assert q * 4 / 10000 == pytest.approx(val / 100, rel=1e-4)                           # quantity x stop distance
    else:
        assert float(z["margin_share"]) == pytest.approx(val / 100, rel=1e-3) and q * 100 / 10000 == pytest.approx(val / 100 * z["leverage"], rel=1e-3)


def test_limits():
    e, s, mk = make({"max_coin_pct": 20}); act(e, s, Order("X", "enter", 1, qty=.5, stop=90)); assert float(ev(e, "open")[0]["data"]["sizing"]["share"]) == pytest.approx(.2)
    e, s, mk = make({"daily_loss_pct": 1.0}); act(e, s, Order("X", "enter", 1, qty=.5, stop=90)); mk.mid = 97.0; e.price(M, "X", 97, 97, 97, 1100)
    act(e, s, Order("Y", "enter", 1, qty=.1), t=1200) if e.price(M, "Y", 97, 97, 97, 1150) is None else None; assert "daily loss limit" in ev(e, "refused")[0]["data"]["why"]
    e, s, mk = make({"max_slip_bp": 8}); act(e, s, Order("X", "enter", 1, qty=.9)); assert "slippage" in ev(e, "refused")[0]["data"]["why"] and not e.acct["t"].pos
    e, s, mk = make({"on": False}); act(e, s, Order("X", "enter", 1, qty=.1)); assert not e.acct["t"].pos


def test_stop_only_tightens_and_gap_fills_at_the_worse_price():
    e, s, mk = make(); act(e, s, Order("X", "enter", 1, qty=.1, stop=95)); e.set_stop("t", "X", "*", 90, 1100, "x"); assert e.acct["t"].pos["X"].units[0].stop == 95
    e.set_stop("t", "X", "*", 97, 1100, "trail"); mk.mid = 93.0; e.price(M, "X", 93, 93, 93, 1200); t = e.closed["t"][0]; assert t["exit"] == pytest.approx(92.95) and t["exit_why"] == "stop, moved: trail"


def test_limit_orders_need_a_trade_through():
    e, s, mk = make(); act(e, s, Order("X", "enter", 1, "limit", 98, .1, stop=95)); e.price(M, "X", 100, 98, 99, 1100); assert not e.acct["t"].pos
    e.price(M, "X", 99, 97.99, 98.5, 1200); x = ev(e, "open")[0]["data"]; assert float(x["price"]) == 98 and x["maker"] and float(x["fee"]) == pytest.approx(float(x["qty"]) * 98 * .0002)


def test_late_signals_are_missed_and_replaced_orders_vanish():
    e, s, mk = make(); s.todo = [Order("X", "enter", 1, qty=.1)]; e.price(M, "X", 100, 100, 100, 1000); e.close("t", C, 1000, now=1000 + 50000, live=True); assert ev(e, "missed") and not e.acct["t"].pos
    act(e, s, Order("X", "enter", 1, "stop", 105, .1, stop=95)); assert len(e.orders["t"]) == 1; act(e, s); assert not e.orders["t"]


def test_small_helpers():
    assert step_down("1.23456", "0.001") == D("1.234") and tick_round(1.005, "0.01", up=True) == D("1.01") and tick_round(1.005, "0.01", up=False) == D("1.00")
    assert walk_book([[10, 1], [11, 2]], 2) == (D("10.5"), D(2), 2)


def test_restart_changes_nothing():
    """Stop after 50 days, rebuild everything from the file, go on: same events as without a stop."""
    st = market(); U = MAJORS; ids = ["turtle-1", "brandt", "carver", "kk-1d", "c-trend", "c-shock", "raschke-soup", "pairs"]
    def eng(db):
        ss = roster(ids); mk = ReplayMarket(st, {"majors": U, "liquid": U, "top200": U}); return Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss})), mk
    a, m = eng(DB()); run(a, m, T0 + 300 * DAY, T0 + 370 * DAY)
    db = DB(); b, m = eng(db); run(b, m, T0 + 300 * DAY, T0 + 335 * DAY); b2, m = eng(db)
    for s in ids:
        assert b2.acct[s].wallet == b.acct[s].wallet and len(b2.orders[s]) == len(b.orders[s]) and b2.closed[s] == b.closed[s]
    run(b2, m, T0 + 335 * DAY, T0 + 370 * DAY)
    key = lambda e: [(x["t"], x["acct"], x["kind"], x["symbol"], x["data"].get("qty"), x["data"].get("price")) for x in e.db.events(kinds=["open", "close", "closed"])]
    assert key(a) == key(b2) and len(key(a)) > 200
    assert [a.equity(s) for s in ids] == [b2.equity(s) for s in ids]


def test_a_fault_stays_in_its_own_account():
    class Bad(Script):
        id = "bad"

        def on_open(self, *a):
            raise RuntimeError("boom")
    db = DB(); s, b = Script(), Bad(); mk = Fixed(); e = Engine(db, mk, [s, b], Controls(db, {"t": {}, "bad": {}})); e.begin(1000); e.price(M, "X", 100, 100, 100, 1000); n = db.last_id
    b.todo = [Order("X", "enter", 1, qty=.1)]
    try:
        e.close("bad", C, 1000)
    except RuntimeError as x:
        e.failed("bad", 1000, x)
    assert not e.acct["bad"].pos and e.acct["bad"].wallet == 10000 and [x["kind"] for x in db.events(after=n)] == ["error"]; act(e, s, Order("X", "enter", 1, qty=.1)); assert e.acct["t"].pos and db.verify_chain()[0]


def test_audit_agrees_and_catches_changes():
    st = market(); ss = [s for s in roster() if s.every and s.every != "15m"]; U = MAJORS; db = DB(); mk = ReplayMarket(st, {"majors": U, "liquid": U, "top200": U}); e = Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss})); run(e, mk, T0 + 400 * DAY, T0 + 450 * DAY)
    r = audit.run(db, e); assert r["ok"], [c for c in r["checks"] if not c["ok"]]; assert sum(c["tested"] for c in r["checks"]) > 3000
    x = db.q("SELECT id, data FROM events WHERE kind='open' LIMIT 1")[0]; import json
    y = json.loads(x["data"]); y["fee"] = "0"; db.x("UPDATE events SET data=? WHERE id=?", (json.dumps(y), x["id"])); r = audit.run(db, e)
    assert {c["name"] for c in r["checks"] if not c["ok"]} >= {"the event list is complete and unchanged (hash chain)", "every fee = quantity x price x fee rate"}


def test_desk():
    from arena.strategies.baselines import ClaudeDesk, MyDesk
    db = DB(); ss = [MyDesk(), ClaudeDesk()]; mk = Fixed(); e = Engine(db, mk, ss, Controls(db, {s.id: s.defaults for s in ss})); e.begin(1000); e.price(M, "XUSDT", 100, 100, 100, 1000)
    x = dict(symbol="XUSDT", side="long", type="market", stop=95, target=115, size_mode="risk", risk_pct=1, leverage=5)
    p = e.desk_preview("my-desk", x, 1000); assert p["risk_pct"] == pytest.approx(1) and p["rr"] == pytest.approx(3) and p["notional_pct"] == pytest.approx(20) and p["margin_pct"] == pytest.approx(4)
    e.desk_order("my-desk", x, 1000); assert e.acct["my-desk"].pos["XUSDT"].qty == 20
    e.desk_change("my-desk", dict(action="close", symbol="XUSDT", share=50), 1100); assert e.acct["my-desk"].pos["XUSDT"].qty == 10
    e.desk_change("my-desk", dict(action="stop", symbol="XUSDT", price=93), 1100); assert e.acct["my-desk"].pos["XUSDT"].units[0].stop == 93
    for bad in (dict(stop=105), dict(target=90), dict(side="up"), dict(symbol="NOPE"), dict(type="limit", price=101), dict(type="stop", price=99), dict(stop="", risk_pct=1), dict(risk_pct=50)):
        with pytest.raises(ValueError):
            e.desk_order("my-desk", {**x, **bad}, 1200)
    with pytest.raises(ValueError, match="reason"):
        e.desk_order("claude-desk", x, 1200)
    with pytest.raises(ValueError, match="2% risk"):
        e.desk_order("claude-desk", {**x, "risk_pct": 3, "why": "x"}, 1200)
    e.desk_order("claude-desk", {**x, "type": "limit", "price": 97, "stop": 94, "why": "test"}, 1200); assert len(e.orders["claude-desk"]) == 1
    e.desk_change("claude-desk", dict(action="cancel", tag=e.orders["claude-desk"][0].o.tag), 1300); assert not e.orders["claude-desk"]; assert audit.run(db, e)["ok"]


# ------------------------------------------------------------------ version 1.1: what the first live run showed
def test_fill_times_never_go_backwards():
    """A price that is 9 seconds older than the decision carried out before it (events 204 and 2040 of the first run)."""
    e, s, mk = make(); e.price(M, "Y", 100, 100, 100, 1000); act(e, s, Order("X", "enter", 1, qty=.1, stop=95)); act(e, s, Order("Y", "enter", 1, qty=.1, stop=90), t=1100)
    mk.mid = 94.0; e.price(M, "X", 94, 94, 94, 1091); x = ev(e, "close")[0]; assert x["t"] == 1100 and x["data"]["price_time"] == 1091 and e.closed["t"][0]["closed"] == 1100
    r = audit.run(e.db, e); assert r["ok"] and not any(c.get("note") for c in r["checks"])


def test_old_records_are_judged_openly():
    """The 1-9 second slips of version 1.0 are shown as a note, a larger one or a new one is a fault."""
    base = dict(acct="t", symbol="X"); op = lambda i, t, tr: {**base, "id": i, "t": t, "kind": "open", "trade": tr, "data": dict(qty="1", price="100", mid="100", fee="0.05", fee_rate="0.0005", side=1, perp=True, source="order book", maker=False, tag="main", stop=None, sizing=dict(share="0.01", share_asked="0.01"))}
    st = {**base, "id": 1, "t": 1, "kind": "start", "trade": None, "data": dict(amount="10000")}; new = {"id": 3, "t": 105, "kind": "version", "acct": None, "symbol": None, "trade": None, "data": {}}
    k = "fills are written in time order"
    *_, bad, early = audit.recompute([st, op(2, 100, "a"), op(4, 91, "b")]); assert k not in bad and early == ["event 4 (9 s)"]
    *_, bad, early = audit.recompute([st, op(2, 100, "a"), new, op(4, 91, "b")]); assert "9 s before the previous fill of t (event 2)" in bad[k][0]
    *_, bad, early = audit.recompute([st, op(2, 200, "a"), op(4, 100, "b")]); assert k in bad


def test_planned_risk_holds_when_price_ran_since_the_signal():
    class Sized(Script):
        risk_sized = True
    for cls, want in ((Sized, .01), (Script, .0145)):
        e, s, mk = make(cls=cls); mk.mid = 102.0; s.todo = [Order("X", "enter", 1, qty=.2, stop=95)]; e.price(M, "X", 102, 102, 102, 1000)
        class Q: now, extras, s = 1000, {}, {"X": type("S", (), {"price": 100.0})()}
        e.close("t", Q, 1000, live=True); q = float(ev(e, "open")[0]["data"]["qty"]); assert q * 7 / 10000 == pytest.approx(want if cls is Sized else .2 / 102 * 7, rel=2e-3)


def test_stock_tokens_are_not_coins():
    from arena.live import LiveMarket
    f = [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}, {"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"}, {"filterType": "NOTIONAL", "minNotional": "5"}, {"filterType": "MIN_NOTIONAL", "notional": "5"}]
    fut = lambda b, k: dict(symbol=b + "USDT", baseAsset=b, quoteAsset="USDT", status="TRADING", contractType="PERPETUAL" if k == "COIN" else "TRADIFI_PERPETUAL", underlyingType=k, filters=f); spot = lambda b, g="TRD_GRP_004": dict(symbol=b + "USDT", baseAsset=b, quoteAsset="USDT", status="TRADING", permissionSets=[["SPOT", g]], filters=f)
    F = [fut(b, "COIN") for b in ("BTC", "BNB", "ARB", "SHIB")] + [fut("NEWCO", "EQUITY"), fut("BN", "EQUITY")]; P = [spot(b) for b in ("BTC", "BNB", "ARB", "SHIB", "SOXSB", "NEWCOB", "GLMB", "USDC")] + [spot("ZZZB", "TRD_GRP_261")]
    m = LiveMarket()
    class R:
        def __init__(s, sy): s.sy = sy
        def get(s, path, **k): return {"symbols": s.sy} if "exchangeInfo" in path else [{"symbol": x["symbol"], "quoteVolume": "1"} for x in s.sy]
    m.rest = {"perp": R(F), "spot": R(P)}; m.load_info()
    assert set(m.uni["spot"]["liquid"]) == {x + "USDT" for x in ("BTC", "BNB", "ARB", "SHIB", "GLMB")} and m.stocks == ["NEWCOBUSDT", "SOXSBUSDT", "ZZZBUSDT"] and set(m.uni["perp"]["liquid"]) == {x + "USDT" for x in ("BTC", "BNB", "ARB", "SHIB")}


def test_restart_writes_no_false_value():
    db = DB(); e, s, mk = make(db=db); act(e, s, Order("X", "enter", 1, qty=.5)); mk.mid = 110.0; e.price(M, "X", 110, 110, 110, 1100); e.snap(1100); e.snap(1200)
    good = [r["equity"] for r in db.q("SELECT equity FROM equity ORDER BY t")]; assert len(good) == 2 and good[0] > 10400
    e2 = Engine(db, mk, [Script()], Controls(db, {"t": {}})); assert float(e2.equity("t")) == pytest.approx(good[-1]); e2.begin(1300); assert len(db.q("SELECT * FROM equity")) == 2
    # a record of version 1.0 with the false point in it
    db.x("INSERT INTO equity VALUES('t', 1250, ?)", (float(e.acct["t"].wallet),)); db.set("version", "1.0"); e2.peak["t"] = D(99999); e2.begin(1400)
    assert [r["equity"] for r in db.q("SELECT equity FROM equity ORDER BY t")] == good and float(e2.peak["t"]) == pytest.approx(max(good)); assert db.events(kinds=["version"])[-1]["data"]["false_points_removed"] == 1 and audit.run(db, e2)["ok"]
    db.set("prices", {}); e3 = Engine(db, mk, [Script()], Controls(db, {"t": {}})); e3.snap(1500); assert len(db.q("SELECT * FROM equity")) == 2      # no price yet: nothing is written


def test_old_mark_price_is_not_used_for_a_new_position():
    e, s, mk = make(); act(e, s, Order("X", "enter", 1, qty=.1)); e.mark({"X": 50}, 1000); e.price(M, "X", 100, 100, 100, 1010); assert float(e.px("t", "X")) == 50
    e.price(M, "X", 100, 100, 100, 1030); assert float(e.px("t", "X")) == 100


# ------------------------------------------------------------------ version 1.2: highest and lowest price of every entry, held coins
def test_highs_and_lows_of_each_entry():
    from arena.stats import entry_view, excursion, signals
    e, s, mk = make({"max_slip_bp": 1000}); act(e, s, Order("X", "enter", 1, qty=.1, stop=95, tag="a")); p = e.acct["t"].pos["X"].units[0].price
    e.price(M, "X", 104, 98, 103, 1100); mk.mid = 103.0; act(e, s, Order("X", "enter", 1, qty=.1, stop=99, tag="b"), t=1200)           # a second entry after the first high
    e.price(M, "X", 108, 101, 107, 1300); mk.mid = 101.0; s.todo = [Order("X", "close", why="done")]; e.price(M, "X", 102, 101, 101, 1400); e.close("t", C, 1400, live=True)
    r = e.closed["t"][0]; a, b = (entry_view(x, 1) for x in r["entries"].values()); assert (a["highest"], a["lowest"], b["highest"], b["lowest"]) == (108, 98, 108, 101)
    assert a["best_R"] == pytest.approx((108 - float(p)) / (float(p) - 95)) and a["best_t"] == 1300 and a["worst_t"] == 1100 and b["worst_t"] in (1300, 1400)
    assert b["kept"] is not None and b["move_pct"] < 0 and b["why"] == "done" and a["exit"] == pytest.approx(100.95)
    x = excursion(r); assert x["highest"] == 108 and x["lowest"] == 98; g = signals([r]); assert g["n"] == 1 and g["unit"] == "R" and g["strength"] == pytest.approx(x["best_R"] / -x["worst_R"])


def test_short_entry_and_candles_older_than_the_entry():
    e, s, mk = make(); act(e, s, Order("X", "enter", -1, qty=.1, stop=105)); k = lambda: next(iter(e.tr["t-00001"]["entries"].values()))
    e.price(M, "X", 120, 80, 99, 1060, live=False, o=100, bar_start=990); assert (k()["best"], k()["worst"]) == (99, pytest.approx(99.95))       # the candle began before the entry: only its close counts
    e.price(M, "X", 101, 90, 92, 1120, live=False, o=99, bar_start=1060); assert (k()["best"], k()["worst"]) == (90, 101)
    mk.mid = 105.0; e.price(M, "X", 130, 60, 70, 1180, live=False, o=92, bar_start=1120); r = e.closed["t"][0]; assert (r["best"], r["worst"]) == (90, 105)    # the stop counts first, the rest of the candle was not ours


def test_entries_survive_restart_and_old_trades_get_the_whole_trade():
    import json
    db = DB(); e, s, mk = make(db=db); act(e, s, Order("X", "enter", 1, qty=.1, stop=95)); e.price(M, "X", 107, 99, 106, 1100); e.set_stop("t", "X", "*", 98, 1100, "trail"); e.snap(1100); new = lambda: Engine(db, mk, [Script()], Controls(db, {"t": {}}))
    x = next(iter(new().tr["t-00001"]["entries"].values())); assert x["best"] == 107 and x["worst"] == 99 and x["best_t"] == 1100
    r = json.loads(db.q("SELECT data FROM trades")[0]["data"]); r.pop("entries"); db.x("UPDATE trades SET data=?", (json.dumps(r),)); x = next(iter(new().tr["t-00001"]["entries"].values())); assert x["whole"] and x["best"] == 107 and x["stop"] == 95


def test_holding_coins():
    ss = roster(holds=["ETH", "btc", "SOLUSDT", "ETH"]); ids = [s.id for s in ss if s.reference]; assert ids == ["hold-btc", "hold-eth", "hold-sol"] and len({s.id for s in ss}) == len(ss)
    st = market(); h = [s for s in ss if s.reference]; db = DB(); mk = ReplayMarket(st, {"majors": MAJORS, "liquid": MAJORS, "top200": MAJORS}); e = Engine(db, mk, h[:2], Controls(db, {s.id: s.defaults for s in h[:2]})); run(e, mk, T0 + 20 * DAY, T0 + 25 * DAY)
    e.add(h[2]); assert e.acct["hold-sol"].wallet == 10000 and not e.acct["hold-sol"].pos; e.add(h[2]); run(e, mk, T0 + 25 * DAY, T0 + 30 * DAY)
    for s in h:
        o = ev(e, "open", acct=s.id); assert len(o) == 1 and o[0]["symbol"] == s.universe[0] and float(o[0]["data"]["sizing"]["share"]) > .99 and not ev(e, "close", acct=s.id)
    assert ev(e, "open", acct="hold-sol")[0]["t"] == T0 + 26 * DAY and audit.run(db, e)["ok"]


def test_elimination_is_final():
    e, s, mk = make(); e.eliminate("t", "fell 21%", 1000); act(e, s, Order("X", "enter", 1, qty=.1)); assert not e.acct["t"].pos and "eliminated" in ev(e, "refused")[0]["data"]["why"]
    assert Engine(e.db, mk, [Script()], Controls(e.db, {"t": {}})).out == {"t": "fell 21%"} and len(ev(e, "eliminated")) == 1
