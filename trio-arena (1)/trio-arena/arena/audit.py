"""A second opinion on every number. This file does not use the money engine: it starts from the raw stored events and does the
arithmetic again in a different way (cash flows instead of price results), then compares."""
from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal as D

FEE = {("perp", False): D("0.0005"), ("perp", True): D("0.0002"), ("spot", False): D("0.001"), ("spot", True): D("0.001")}
TINY = D("0.00000001")


def recompute(rows):
    """One account from its events: -> (accounts, trades, findings). Cash flow view: every fill moves cash, nothing else is needed."""
    acc = defaultdict(lambda: {"start": D(0), "cash": D(0), "held": {}, "fills": 0})
    early = []
    tr, bad, n = {}, defaultdict(list), defaultdict(int)

    def test(name, ok, e, detail=""):
        n[name] += 1
        if not ok and len(bad[name]) < 5:
            bad[name].append(f"event {e['id']}: {detail}")
    last_t, old = {}, True                                       # old: written by version 1.0
    for e in rows:
        if e["kind"] == "version":
            old = False; continue
        k, a = e["kind"], acc[e["acct"]]
        x = e["data"] if isinstance(e["data"], dict) else json.loads(e["data"])
        if k == "start":
            a["start"] = a["cash"] = D(x["amount"])
        elif k in ("open", "close"):
            q, px, mid, fee, s = D(x["qty"]), D(x["price"]), D(x["mid"]), D(x["fee"]), int(x["side"])
            t = tr.get(e["trade"]) or tr.setdefault(e["trade"], {"acct": e["acct"], "symbol": e["symbol"], "side": s, "flow": D(0), "mids": D(0), "fees": D(0), "funding": D(0), "qty": D(0), "opened": e["t"], "closed": None, "units": defaultdict(D), "stops": {}, "perp": True})
            if k == "open":
                t["perp"] = bool(x["perp"])
            test("every fee = quantity x price x fee rate", abs(fee - q * px * D(x["fee_rate"])) <= TINY, e, f"{fee} vs {q * px * D(x['fee_rate'])}")
            if x["source"] != "liquidation":
                test("fee rates match Binance's regular tier", D(x["fee_rate"]) == FEE[("perp" if t["perp"] else "spot", bool(x["maker"]))], e, x["fee_rate"])
            d = s if k == "open" else -s                      # +1 = we buy
            if x["source"] != "liquidation":
                test("market orders never fill better than the mid price", (px - mid) * d >= 0, e, f"{px} vs mid {mid}")
            t["flow"] -= d * q * px; t["mids"] -= d * q * mid; t["fees"] += fee; t["qty"] += q if k == "open" else -q
            t["units"][x["tag"]] += q if k == "open" else -q
            test("no more is closed than was open", t["units"][x["tag"]] >= 0, e, x["tag"])
            a["cash"] -= d * q * px + fee; a["fills"] += 1
            if k == "open":
                test("long stops below the fill, short stops above", x["stop"] is None or (px - D(x["stop"])) * s > 0, e, f"fill {px}, stop {x['stop']}")
                if x["stop"] is not None:
                    t["stops"][x["tag"]] = D(x["stop"])
                z = x["sizing"]
                test("margin and limits were respected at entry", D(z["share"]) <= D(z["share_asked"]) + D("0.0000001"), e, f"{z['share']} asked {z['share_asked']}")
            if t["qty"] == 0:
                t["closed"] = e["t"]
        elif k == "funding":
            t = tr[e["trade"]]; amt = D(x["amount"])
            test("funding = - side x quantity held x mark price x rate", abs(amt + t["side"] * t["qty"] * D(x["mark"]) * D(x["rate"])) <= TINY or x.get("fix"), e, f"{amt}, held {t['qty']}")
            t["funding"] += amt; a["cash"] += amt
        elif k == "stop":
            t = tr[e["trade"]]; old = t["stops"].get(x["tag"]); new = None if x["stop"] is None else D(x["stop"])
            test("stops only move in the trade's favour (Layered's steps excepted)", old is None or bool(x.get("manual")) or e["acct"].startswith("layered") or (new - old) * t["side"] >= 0, e, f"{old} to {new}")
            t["stops"][x["tag"]] = new
        elif k == "closed":
            t = tr[e["trade"]]; want = t["flow"] - t["fees"] + t["funding"]
            test("net result = cash out - cash in - fees + funding", abs(want - D(x["net"])) <= TINY, e, f"{x['net']} vs {want}")
            test("slippage = distance from the mid price, both ways", abs((t["mids"] - t["flow"]) - D(x["slippage"])) <= TINY, e, f"{x['slippage']} vs {t['mids'] - t['flow']}")
            test("price result + costs = net result", abs(D(x["price"]) - D(x["slippage"]) - D(x["fees"]) + D(x["funding"]) - D(x["net"])) <= TINY, e, "parts")
            test("a closed trade holds nothing", t["qty"] == 0, e, str(t["qty"]))
        if k in ("open", "close", "closed"):
            was, by = last_t.get(e["acct"], (0, 0)); back = was - e["t"]
            if old and 0 < back <= 60:
                early.append(f"event {e['id']} ({back} s)")
            test("fills are written in time order", back <= 0 or old and back <= 60, e, f"stamped {back} s before the previous fill of {e['acct']} (event {by})")
            last_t[e["acct"]] = (max(was, e["t"]), e["id"])
    return acc, tr, n, bad, early


def run(db, engine=None):
    """-> {ok, checks: [{name, tested, ok, detail}]}"""
    chain, k = db.verify_chain()
    out = [{"name": "the event list is complete and unchanged (hash chain)", "tested": k, "ok": chain, "detail": "" if chain else f"broken at event {k}"}]
    acc, tr, n, bad, early = recompute(db.events())
    out += [{"name": x, "tested": n[x], "ok": x not in bad, "detail": "; ".join(bad.get(x, []))} for x in n]
    if early:
        next(c for c in out if c["name"] == "fills are written in time order")["note"] = "version 1.0 stamped these a little too early; their order and amounts are right: " + ", ".join(early[:8])
    miss, m = [], 0
    for r in db.q("SELECT id, closed, data FROM trades"):
        x, t = json.loads(r["data"]), tr.get(r["id"]); m += 1
        if t is None or (r["closed"] is None) != (t["qty"] != 0) or abs(D(x["fees"]) - t["fees"]) > TINY or abs(D(x["funding"]) - t["funding"]) > TINY:
            miss.append(r["id"])
    out.append({"name": "the trade list agrees with the events", "tested": m, "ok": not miss and m == len(tr), "detail": ", ".join(miss[:5])})
    if engine:
        diff = []
        for sid, a in engine.acct.items():
            if a.start == 0:
                continue
            with engine.lock:
                px = engine.prices(sid); eq = engine.equity(sid)
                cash = acc[sid]["cash"]
                for t in (t for t in tr.values() if t["acct"] == sid and t["qty"] > 0):
                    cash += t["side"] * t["qty"] * D(str(px.get(t["symbol"]) if px.get(t["symbol"]) is not None else 0))
            if abs(cash - eq) > D("0.000001"):
                diff.append(f"{sid}: {cash} vs {eq}")
        out.append({"name": "account values = start + all cash flows + open positions at market", "tested": len(engine.acct), "ok": not diff, "detail": "; ".join(diff[:5])})
    return {"ok": all(c["ok"] for c in out), "checks": out}
