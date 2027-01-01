"""The numbers on the pages. Everything is a % of the account's start value or an R multiple; every formula is written beside its name.

  net            equity now / start - 1
  R              net result of a trade / the loss planned at its entry (distance to the first stop x quantity)
  expectancy     average R per closed trade; the 95% range uses Student's t: mean +/- t(n-1) x s / sqrt(n)
  profit factor  sum of winning trades / sum of losing trades
  drawdown       largest fall of equity from an earlier peak (5-minute snapshots)
  Sharpe         average daily return / its standard deviation x sqrt(365), only after 30 full days
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np

from .ctx import DAY
from .money import D, ZERO

T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]


def t975(df):
    return T975[df - 1] if df <= 30 else 1.96 + 2.4 / df            # within 0.002 of the exact value above 30


def t_many(df, tests):
    """The same limit when `tests` strategies are judged side by side (Bonferroni). Series form, used from 29 degrees of freedom up."""
    z = NormalDist().inv_cdf(1 - .025 / tests)
    g = ((z ** 3 + z) / 4, (5 * z ** 5 + 16 * z ** 3 + 3 * z) / 96, (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / 384)
    return z + sum(a / df ** (i + 1) for i, a in enumerate(g))


def mean_range(x, tests=1):
    n = len(x)
    if n < 2:
        return (float(x[0]) if n else None), None, None
    m, s = float(np.mean(x)), float(np.std(x, ddof=1))
    h = (t975(n - 1) if tests <= 1 else t_many(n - 1, tests)) * s / math.sqrt(n)
    return m, m - h, m + h


# Set on 28 December 2026, before the start: these accounts are out, not paused, when they fall this far from their peak (%).
ELIMINATE = {"three-engines": 20, "dip-uptrend": 25}


def eliminated(eng, sid, dd, closed):
    """The brief's rules for Three Engines and its dip engine. -> reason or None"""
    if sid in ELIMINATE and dd <= -ELIMINATE[sid]:
        return f"fell {-dd:.1f}% from its peak; the limit set before the start was {ELIMINATE[sid]}%"
    if sid == "dip-uptrend" and len(closed) >= 200:
        mine = float(np.mean([x["net_pct"] for x in closed])); ctl = [x["net_pct"] for x in eng.closed.get("dip-control", [])]
        if mine < 0:
            return f"the average of {len(closed)} trades is below zero"
        if ctl and mine < float(np.mean(ctl)):
            return f"after {len(closed)} trades it does worse than random entries"
    return None


def verdict(n, lo, hi, days):
    """What the record allows us to say. 30 trades and 60 days are the least before any statement. lo and hi are already widened for the
    number of strategies in the Arena: among 30 records the best one looks good by luck alone."""
    if n < 30 or days < 60:
        return "Too early", f"{n} of 30 trades, {int(days)} of 60 days"
    if lo is not None and lo > 0:
        return "Positive so far", "the range of the average trade, widened for the number of strategies, is above 0. This is not proof"
    if hi is not None and hi < 0:
        return "Negative so far", "the range of the average trade, widened for the number of strategies, is below 0"
    return "Not proven", "the range of the average trade, widened for the number of strategies, includes 0"


def curve(db, sid, points=400):
    r = db.q("SELECT t, equity FROM equity WHERE acct=? ORDER BY t", (sid,))
    if len(r) > points:
        k = len(r) / points
        r = [r[int(i * k)] for i in range(points)] + [r[-1]]
    return r


def excursion(r):
    """How far price went for and against one trade between entry and exit, in % of the entry price and in R (distance to the first stop).
    kept: the part of the best move that was still there at the exit, before costs."""
    s, e = r["side"], r.get("entry") or float(r["cost_in"]) / float(r["qty_in"])
    best, worst = max(0.0, (r["best"] / e - 1) * s * 100), min(0.0, (r["worst"] / e - 1) * s * 100)
    stop = None if r.get("norisk") or float(r["risk"]) <= 0 else float(r["risk"]) / float(r["cost_in"]) * 100
    move = None if not r.get("exit") else (r["exit"] / e - 1) * s * 100
    f = lambda x: None if x is None or not stop else x / stop
    return {"highest": max(r["best"], r["worst"]), "lowest": min(r["best"], r["worst"]), "best_pct": best, "worst_pct": worst, "best_R": f(best), "worst_R": f(worst), "stop_pct": stop, "move_pct": move, "move_R": f(move),
            "kept": None if move is None or best <= 0 else move / best * 100}


def entry_view(x, side):
    """The same for one single entry of a trade (a part, a pyramid step, a grid lot)."""
    out = x["out_cost"] / x["out"] if x["out"] else None
    r = {"side": side, "entry": x["entry"], "best": x["best"], "worst": x["worst"], "exit": out, "norisk": x["stop"] is None, "cost_in": x["entry"], "risk": 0 if x["stop"] is None else max(0.0, (x["entry"] - x["stop"]) * side)}
    return {**excursion(r), **{k: x.get(k) for k in ("tag", "t", "entry", "stop", "best_t", "worst_t", "why", "out_t", "whole")}, "exit": out}


def signals(closed):
    """Signal strength and risk control over all finished trades. Unit: R when the trades have stops, otherwise % of the entry price."""
    x = [excursion(r) for r in closed]
    if not x:
        return None
    u = "R" if sum(e["best_R"] is not None for e in x) >= .8 * len(x) else "pct"
    k = [(r, e) for r, e in zip(closed, x) if e["best_" + u] is not None]
    b, w, m = (np.array([e[n + u] for _, e in k]) for n in ("best_", "worst_", "move_"))
    one = b >= 1 if u == "R" else None
    hrs = [(e["best_t"] - e["t"]) / 3600 for r in closed for e in (r.get("entries") or {}).values() if e.get("best_t")]
    return {"n": len(k), "unit": "R" if u == "R" else "%", "best": float(b.mean()), "worst": float(w.mean()), "strength": float(b.sum() / -w.sum()) if w.sum() < 0 else None, "move": float(m.mean()),
            "kept": float(m.sum() / b.sum() * 100) if b.sum() > 0 else None, "reach1": None if one is None else float(one.mean() * 100),
            "gave_back": None if one is None or not one.any() else float(np.mean([float(r["net"]) <= 0 for (r, _), y in zip(k, one) if y]) * 100),
            "never": float(np.mean(b < (.25 if u == "R" else .25)) * 100) if u == "R" else None, "deepest": float(w.min()), "hours_to_best": float(np.median(hrs)) if hrs else None}


def account(eng, sid, now):
    a, s = eng.acct[sid], eng.strats[sid]
    with eng.lock:
        px = eng.prices(sid); eq = eng.equity(sid); start = a.start or D(1); marg = a.margin; gross = a.notional(px); un = a.unrealised(px)
        parts = dict(a.parts); closed = list(eng.closed[sid]); npos, nord = len(a.pos), len(eng.orders[sid])
        slip_open = sum((p.side * u.qty * (u.price - u.mid) for p in a.pos.values() for u in p.units), ZERO)
        day0 = D(eng.day.get(sid, [0, start])[1])
        risks = [p.open_risk() for p in a.pos.values()]
    pc = lambda x: float(x / start * 100)
    q = eng.db.q("SELECT t, equity FROM equity WHERE acct=? ORDER BY t", (sid,))
    live = [(now, float(eq))] if eng.priced(sid) or not q else []                  # right after a restart the open positions have no price yet
    e = np.array([x["equity"] for x in q] + [x for _, x in live]); t = np.array([x["t"] for x in q] + [x for x, _ in live])
    peak = np.maximum.accumulate(e); dd = float(((e - peak) / peak).min() * 100) if len(e) else 0.0
    days = (now - t[0]) / DAY if len(t) else 0
    k = t // DAY; last = np.r_[np.flatnonzero(np.diff(k)), len(k) - 1]; de = e[last]
    r = np.diff(de) / de[:-1] if len(de) > 1 else np.array([])
    sharpe = float(r.mean() / r.std(ddof=1) * math.sqrt(365)) if len(r) >= 30 and r.std(ddof=1) > 0 else None
    nets = [float(x["net"]) for x in closed]; R = [x["R"] for x in closed if x["R"] is not None]
    win, los = sum(x for x in nets if x > 0), -sum(x for x in nets if x < 0)
    use = R if len(R) >= .8 * max(1, len(nets)) and R else [x["net_pct"] for x in closed]
    m, lo, hi = mean_range(use)
    _, lo2, hi2 = mean_range(use, sum(1 for x in eng.strats.values() if x.every and not x.reference))
    v, why = verdict(len(closed), lo2, hi2, days)
    if not closed and not npos:
        v, why = "No trade yet", "its conditions have not been met"
    if s.reference:
        v, why = "Reference", "one position, no strategy"
    gone = eng.out.get(sid) or eliminated(eng, sid, dd, closed)
    if gone:
        v, why = "Eliminated", gone
    return {"id": sid, "name": s.name, "short": s.short, "group": s.group, "label": s.label, "reference": s.reference, "signal": signals(closed), "owner": s.owner, "market": s.market, "side": s.side, "every": s.every,
            "on": eng.controls.get(sid)["on"], "modified": eng.controls.modified(sid),
            "net": pc(eq - start), "today": float((eq / day0 - 1) * 100) if day0 > 0 else 0.0, "max_dd": dd, "sharpe": sharpe, "days": float(days),
            "trades": len(closed), "wins": sum(x > 0 for x in nets), "win_rate": 100 * sum(x > 0 for x in nets) / len(nets) if nets else None,
            "unit": "R" if use is R else "%", "avg": m, "avg_lo": lo, "avg_hi": hi, "profit_factor": win / los if los > 0 else None,
            "avg_win": float(np.mean([x for x in use if x > 0])) if any(x > 0 for x in use) else None, "avg_loss": float(np.mean([x for x in use if x <= 0])) if any(x <= 0 for x in use) else None,
            "hold_hours": float(np.median([(x["closed"] - x["opened"]) / 3600 for x in closed])) if closed else None,
            "positions": npos, "orders": nord, "exposure": float(gross / eq * 100) if eq > 0 else 0.0, "margin": float((marg if s.market == "perp" else gross) / eq * 100) if eq > 0 else 0.0,
            "open_risk": float(sum((x for x in risks if x is not None), ZERO) / eq * 100) if eq > 0 else 0.0, "no_stop": sum(x is None for x in risks),
            # price result + slippage + fees + funding = net, open positions included
            "split": {"price": pc(parts["price"] + un + slip_open), "slippage": -pc(parts["slippage"] + slip_open), "fees": -pc(parts["fees"]), "funding": pc(parts["funding"])},
            "traded": float(a.traded / start), "verdict": v, "verdict_why": why, "faults": eng.db.q("SELECT COUNT(*) n FROM events WHERE acct=? AND kind='error'", (sid,))[0]["n"]}
