#!/usr/bin/env python3
"""
backtest_flow.py - portfolio backtest of the cash-following rules.

Same code as live: flowta (indicators) + rotation (universe) + signals (rules).

    python backtest_flow.py run   --data history/15m [--config flow_config.json]
    python backtest_flow.py sweep --data history/15m --grid grid.json [--train 0.6]
    python backtest_flow.py ablate --data history/15m      # each rule block on / off

How a run works (no look-ahead):
  * indicators at candle i use candles <= i
  * a signal at the CLOSE of candle i fills at the OPEN of candle i+1
  * stops / profit locks fill inside a candle at their level (at the open if the
    candle gaps through); if one candle touches both, the STOP is assumed first
  * every fill pays cost_pct (Convert spread / slippage) - set it to what your
    Convert quotes really cost
  * max_positions slots, each sized equity / max_positions at entry
  * rotate: when all slots are full and a stronger flow candidate appears, the
    held coin with the weakest net flow (and no profit locked) is sold for it

Benchmarks printed with every run:
  * buy & hold: equal weight in every coin over the same period
  * random entries: entries at random candles (about the same count, any coin),
    stop 1.5 ATR below, then managed by EXACTLY the same locks / trailing /
    cash-out / re-entry rules. If the real rules don't
    beat this clearly, the entry signal adds nothing - the exits do the work.
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import math
import os
import random
import sys
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

import flowta
import rotation
import signals

PORTFOLIO_DEFAULTS = {"start_usdt": 1000.0, "max_positions": 5, "rotate": True,
                      "rotate_rank_min": 90.0, "rotate_out_rank": 40.0, "rotation_window": 12}


# ----------------------------------------------------------------------------
#  data
# ----------------------------------------------------------------------------
def _kline_rows(text: str) -> List[Dict]:
    out = []
    for r in csv.reader(io.StringIO(text)):
        if not r or not r[0].strip().lstrip("-").isdigit():
            continue                                      # header line
        t = int(r[0])
        if t > 10 ** 14:                                  # archive switched to microseconds in 2025
            t //= 1000
        out.append({"open_time": t, "open": float(r[1]), "high": float(r[2]),
                    "low": float(r[3]), "close": float(r[4]), "volume": float(r[5]),
                    "quote_volume": float(r[7]), "trades": int(float(r[8])),
                    "taker_buy_base": float(r[9]), "taker_buy_quote": float(r[10])})
    return out


def load_history(folder: str, coins: Optional[List[str]] = None, quote: str = "USDT"
                 ) -> Dict[str, List[Dict]]:
    """Every <SYMBOL>-<tf>-*.zip / .csv under folder (data.binance.vision
    format), merged per symbol, sorted, de-duplicated."""
    rows: Dict[str, Dict[int, Dict]] = {}
    files = sorted(glob.glob(os.path.join(folder, "**", "*.zip"), recursive=True) +
                   glob.glob(os.path.join(folder, "**", "*.csv"), recursive=True))
    for path in files:
        sym = os.path.basename(path).split("-")[0].upper()
        if not sym.endswith(quote):
            continue
        coin = sym[:-len(quote)]
        if coins and coin not in coins:
            continue
        if path.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                for name in z.namelist():
                    rs = _kline_rows(z.read(name).decode())
                    rows.setdefault(coin, {}).update({r["open_time"]: r for r in rs})
        else:
            with open(path, encoding="utf-8") as f:
                rs = _kline_rows(f.read())
            rows.setdefault(coin, {}).update({r["open_time"]: r for r in rs})
    return {c: fill_gaps([d[t] for t in sorted(d)]) for c, d in rows.items() if d}


def fill_gaps(candles: List[Dict]) -> List[Dict]:
    """One candle per period: missing periods become flat zero-volume candles."""
    if len(candles) < 2:
        return candles
    step = min(b["open_time"] - a["open_time"] for a, b in zip(candles, candles[1:])
               if b["open_time"] > a["open_time"])
    out = [candles[0]]
    for c in candles[1:]:
        t = out[-1]["open_time"] + step
        while t < c["open_time"]:
            px = out[-1]["close"]
            out.append({"open_time": t, "open": px, "high": px, "low": px, "close": px,
                        "volume": 0.0, "quote_volume": 0.0, "trades": 0,
                        "taker_buy_base": 0.0, "taker_buy_quote": 0.0})
            t += step
        out.append(c)
    return out


# ----------------------------------------------------------------------------
#  the simulation
# ----------------------------------------------------------------------------
class Pos:
    def __init__(self, coin: str, qty: float, cost: float, t: int, i: int, kind: str, sig: Dict):
        self.coin, self.qty0, self.qty, self.cost, self.t, self.i = coin, qty, qty, cost, t, i
        self.kind, self.sig = kind, sig
        self.fills: List[Tuple[int, float, float, str]] = []   # (t, qty, price, reason)
        self.proceeds = 0.0


def prepare(candles_by_coin: Dict[str, List[Dict]], fp: Dict, rp: Dict, pp: Dict
            ) -> Tuple[Dict[str, Dict[str, np.ndarray]], Dict]:
    S = {}
    for c, cs in candles_by_coin.items():
        if len(cs) >= flowta.min_candles(fp) + 10:
            S[c] = flowta.series(cs, fp)
            S[c]["_cand"] = signals.candidates(S[c], rp)
    R = rotation.panel(S, pp["rotation_window"])
    return S, R


def simulate(S: Dict[str, Dict[str, np.ndarray]], R: Dict, rp: Dict, pp: Dict,
             t_from: Optional[int] = None, t_to: Optional[int] = None,
             entry_fn=None, seed: int = 0) -> Dict[str, Any]:
    """Run the rules over prepared series. t_from / t_to (open_time ms) cut the
    traded window (indicators still use the history before t_from)."""
    rnd = random.Random(seed)
    times = R["times"]
    lo = 0 if t_from is None else int(np.searchsorted(times, t_from))
    hi = len(times) if t_to is None else int(np.searchsorted(times, t_to))
    idx = {c: {int(t): k for k, t in enumerate(S[c]["open_time"])} for c in S}
    books = {c: signals.CoinBook(c, rp) for c in S}
    if entry_fn is not None:
        for b in books.values():
            b.entry_fn = entry_fn(rnd)
    cost = rp["cost_pct"] / 100
    cash = float(pp["start_usdt"])
    pos: Dict[str, Pos] = {}
    pend_in: List[Tuple[str, Dict]] = []
    pend_out: Dict[str, str] = {}
    trades: List[Dict] = []
    equity: List[Tuple[int, float]] = []
    held_bars = 0
    entries = 0
    step = int(times[1] - times[0]) if len(times) > 1 else 1

    def close_trade(p: Pos, t: int) -> None:
        net = p.proceeds - p.cost
        reasons = [f[3] for f in p.fills]
        trades.append({"coin": p.coin, "kind": p.kind, "t_in": p.t, "t_out": t,
                       "bars": int((t - p.t) // step),
                       "cost": p.cost, "pnl": net, "ret_pct": net / p.cost * 100 if p.cost else 0.0,
                       "exit": reasons[-1] if reasons else "?", "locked": "lock" in reasons,
                       "lock_pnl": sum(q * px * (1 - cost) for _, q, px, r in p.fills if r == "lock")
                       - (sum(q for _, q, _, r in p.fills if r == "lock") / p.qty0) * p.cost
                       if "lock" in reasons else 0.0})

    def sell(p: Pos, qty: float, px: float, t: int, reason: str) -> None:
        nonlocal cash
        qty = min(qty, p.qty)
        got = qty * px * (1 - cost)
        cash += got
        p.proceeds += got
        p.qty -= qty
        p.fills.append((t, qty, px, reason))

    def value(t_i: int) -> float:
        v = cash
        for c, p in pos.items():
            k = idx[c].get(int(times[t_i]))
            px = S[c]["close"][k] if k is not None else S[c]["close"][
                max(0, np.searchsorted(S[c]["open_time"], times[t_i]) - 1)]
            v += p.qty * px
        return v

    for ti in range(lo, hi):
        t = int(times[ti])
        # 1. exit orders from the last close fill at this open
        for c, why in list(pend_out.items()):
            k = idx[c].get(t)
            p = pos.get(c)
            if p is None or k is None:
                continue
            sell(p, p.qty, float(S[c]["open"][k]), t, why)
            books[c].exited(float(S[c]["open"][k]), k, why)
            close_trade(p, t)
            del pos[c]
            del pend_out[c]
        # 2. entry orders fill at this open
        if pend_in:
            eq = value(max(ti - 1, lo))
            slot = eq / pp["max_positions"]
            for c, sig in pend_in:
                k = idx[c].get(t)
                if k is None or c in pos or len(pos) >= pp["max_positions"]:
                    continue
                size = min(slot, cash)
                if size < slot * 0.2:
                    continue                               # no cash left for a real slot
                px = float(S[c]["open"][k])
                if px <= sig["stop"]:
                    continue                               # opened below the stop: skip it
                qty = size * (1 - cost) / px
                cash -= size
                pos[c] = Pos(c, qty, size, t, k, sig.get("kind", "spike"), sig)
                atr = float(S[c]["atr"][k - 1]) if k and np.isfinite(S[c]["atr"][k - 1]) else px * 0.01
                books[c].entered(px, k, atr, sig)
                entries += 1
            pend_in = []
        # 3. stops / locks inside this candle
        for c in list(pos):
            k = idx[c].get(t)
            if k is None:
                continue
            p, b = pos[c], books[c]
            for frac, px, why in b.intrabar(k, float(S[c]["open"][k]), float(S[c]["high"][k]),
                                            float(S[c]["low"][k])):
                sell(p, p.qty0 * frac, px, t, why)
            if b.frac <= 1e-12:
                b.exited(p.fills[-1][2], k, p.fills[-1][3])
                close_trade(p, t)
                del pos[c]
                pend_out.pop(c, None)
        held_bars += len(pos)
        # 4. the close: rules
        cands = []
        for c, b in books.items():
            k = idx[c].get(t)
            if k is None:
                continue
            j = R["col"][c]
            rank = R["flow_rank"][ti, j]
            rank = float(rank) if np.isfinite(rank) else None
            sig = b.on_close(k, S[c], rank)
            if not sig:
                continue
            if sig["action"] == "exit" and c in pos:
                pend_out[c] = sig["reason"]
            elif sig["action"] == "enter" and c not in pos:
                cands.append((c, sig))
        if cands:
            cands.sort(key=lambda x: -x[1].get("score", 0))
            free = pp["max_positions"] - (len(pos) - len(pend_out))
            for c, sig in cands:
                if free > 0:
                    pend_in.append((c, sig))
                    free -= 1
                elif pp["rotate"] and (sig.get("rank") or 0) >= pp["rotate_rank_min"]:
                    weak = [(R["flow_rank"][ti, R["col"][h]], h) for h, p in pos.items()
                            if h not in pend_out and not books[h].locked
                            and np.isfinite(R["flow_rank"][ti, R["col"][h]])]
                    weak.sort()
                    if weak and weak[0][0] <= pp["rotate_out_rank"]:
                        pend_out[weak[0][1]] = "rotate"
                        pend_in.append((c, sig))
        equity.append((t, value(ti)))

    final = value(hi - 1) if hi > lo else cash
    return {"trades": trades, "equity": equity, "final": final, "open": list(pos),
            "entries": entries, "exposure": held_bars / max(1, (hi - lo) * pp["max_positions"]),
            "start": float(pp["start_usdt"])}


# ----------------------------------------------------------------------------
#  metrics + benchmarks
# ----------------------------------------------------------------------------
def metrics(res: Dict[str, Any]) -> Dict[str, Any]:
    tr = res["trades"]
    eq = np.array([v for _, v in res["equity"]]) if res["equity"] else np.array([res["start"]])
    peak = np.maximum.accumulate(eq)
    dd = float(((eq - peak) / peak).min() * 100) if len(eq) else 0.0
    wins = [x["pnl"] for x in tr if x["pnl"] > 0]
    losses = [x["pnl"] for x in tr if x["pnl"] <= 0]
    by_exit: Dict[str, int] = {}
    for x in tr:
        by_exit[x["exit"]] = by_exit.get(x["exit"], 0) + 1
    re = [x for x in tr if x["kind"] == "reentry"]
    out = {"return_pct": round((res["final"] / res["start"] - 1) * 100, 2),
            "max_dd_pct": round(dd, 2), "trades": len(tr),
            "win_rate": round(100 * len(wins) / len(tr), 1) if tr else None,
            "avg_win_pct": round(float(np.mean([x["ret_pct"] for x in tr if x["pnl"] > 0])), 2) if wins else None,
            "avg_loss_pct": round(float(np.mean([x["ret_pct"] for x in tr if x["pnl"] <= 0])), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "locked_trades": sum(1 for x in tr if x["locked"]),
            "lock_pnl": round(sum(x["lock_pnl"] for x in tr), 2),
            "reentries": len(re), "reentry_pnl": round(sum(x["pnl"] for x in re), 2),
            "exits": by_exit, "exposure_pct": round(res["exposure"] * 100, 1),
            "open_at_end": len(res["open"])}
    return {k: (float(v) if isinstance(v, np.floating) else v) for k, v in out.items()}


def buy_and_hold(S: Dict[str, Dict[str, np.ndarray]], t_from: Optional[int], t_to: Optional[int]
                 ) -> float:
    rets = []
    for c, s in S.items():
        ot = s["open_time"]
        a = int(np.searchsorted(ot, t_from)) if t_from else 0
        b = int(np.searchsorted(ot, t_to)) - 1 if t_to else len(ot) - 1
        if 0 <= a < b and s["close"][a] > 0:
            rets.append(s["close"][b] / s["close"][a] - 1)
    return round(float(np.mean(rets)) * 100, 2) if rets else 0.0


def random_entries(rate: float, stop_atr: float, rp: Dict):
    """Entry function factory for the baseline: enter at random candles with a
    stop stop_atr x ATR below."""
    def make(rnd):
        def fn(S, i, p, rank=None):
            atr = S["atr"][i]
            if not np.isfinite(atr) or rnd.random() >= rate:
                return None, "no"
            c = float(S["close"][i])
            return {"action": "enter", "kind": "spike", "stop": c - stop_atr * float(atr),
                    "rank": rank, "score": rnd.random()}, ""
        return fn
    return make


def baseline(S, R, rp, pp, t_from, t_to, real: Dict[str, Any], runs: int = 5) -> Dict[str, Any]:
    """Random entries, same count on average as the real run, same exits."""
    n_bars = sum(int(((S[c]["open_time"] >= (t_from or 0)) &
                      (S[c]["open_time"] < (t_to or 2 ** 62))).sum()) for c in S)
    target = max(1, real["entries"])
    rate = target / max(1, n_bars)
    rp2 = dict(rp)
    out = []
    for s in range(runs):
        r = simulate({c: {**v, "_cand": np.ones(len(v["close"]), bool)} for c, v in S.items()}, R, rp2, pp,
                     t_from, t_to, entry_fn=random_entries(rate, 1.5, rp2), seed=100 + s)
        out.append(float(metrics(r)["return_pct"]))
    return {"random_return_pct_mean": round(float(np.mean(out)), 2),
            "random_return_pct_runs": out}


# ----------------------------------------------------------------------------
#  config + CLI
# ----------------------------------------------------------------------------
def load_cfg(path: Optional[str]) -> Tuple[Dict, Dict, Dict]:
    user: Dict[str, Any] = {}
    if path:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    fp = flowta.params(user.get("flow"))
    rp = signals.params(user.get("rules"))
    pp = dict(PORTFOLIO_DEFAULTS)
    pp.update({k: v for k, v in (user.get("portfolio") or {}).items() if not k.startswith("_")})
    return fp, rp, pp


def run_once(data, fp, rp, pp, t_from=None, t_to=None, with_baseline=True, S=None, R=None):
    if S is None:
        S, R = prepare(data, fp, rp, pp)
    res = simulate(S, R, rp, pp, t_from, t_to)
    m = metrics(res)
    m["buy_hold_pct"] = buy_and_hold(S, t_from, t_to)
    if with_baseline:
        m.update(baseline(S, R, rp, pp, t_from, t_to, res))
    return m, res


def _print(m: Dict[str, Any], title: str) -> None:
    print(f"\n== {title}")
    for k, v in m.items():
        print(f"  {k:<24} {v}")


def cmd_run(a) -> None:
    fp, rp, pp = load_cfg(a.config)
    data = load_history(a.data)
    print(f"loaded {len(data)} coins")
    m, res = run_once(data, fp, rp, pp)
    _print(m, "cash-following rules")
    if a.trades:
        with open(a.trades, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(res["trades"][0]) if res["trades"] else ["coin"])
            w.writeheader()
            w.writerows(res["trades"])
        print(f"trades written to {a.trades}")


def _grid(spec: Dict[str, List]) -> List[Dict]:
    keys = list(spec)
    combos = [{}]
    for k in keys:
        combos = [dict(c, **{k: v}) for c in combos for v in spec[k]]
    return combos


def cmd_sweep(a) -> None:
    fp, rp0, pp = load_cfg(a.config)
    with open(a.grid, encoding="utf-8") as f:
        spec = json.load(f)
    data = load_history(a.data)
    combos = _grid(spec)
    print(f"loaded {len(data)} coins | {len(combos)} combinations | train {a.train:.0%} / "
          f"test {1 - a.train:.0%} by time")
    rows = []
    for n, combo in enumerate(combos, 1):
        rp = signals.params({**rp0, **combo})
        S, R = prepare(data, fp, rp, pp)
        times = R["times"]
        split = int(times[int(len(times) * a.train)])
        tr, _ = run_once(data, fp, rp, pp, None, split, False, S, R)
        te, _ = run_once(data, fp, rp, pp, split, None, False, S, R)
        rows.append({**combo, **{f"train_{k}": v for k, v in tr.items() if not isinstance(v, dict)},
                     **{f"test_{k}": v for k, v in te.items() if not isinstance(v, dict)}})
        print(f"  {n}/{len(combos)} {combo} -> train {tr['return_pct']}% ({tr['trades']} tr) | "
              f"test {te['return_pct']}% ({te['trades']} tr)")
    ok = [r for r in rows if (r["train_trades"] or 0) >= a.min_trades]
    if ok:
        best = max(ok, key=lambda r: r["train_return_pct"])
        print("\nbest on TRAIN, judged on TEST (the honest number):")
        print("  ", {k: best[k] for k in spec}, "-> train", best["train_return_pct"], "% | test",
              best["test_return_pct"], "%", "| test trades", best["test_trades"])
        tests = sorted(r["test_return_pct"] for r in ok)
        print(f"  all combos on TEST: median {tests[len(tests) // 2]}%, worst {tests[0]}%, best {tests[-1]}%")
    out = a.out or "sweep_results.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"all results in {out}")


ABLATIONS = {
    "full rules": {},
    "no confirmation (enter on the spike close)": {"confirm_bars": 0},
    "2-candle confirmation": {"confirm_bars": 2},
    "no profit lock": {"lock": False},
    "no re-entry": {"reentry": False},
    "no cash-out exit": {"flow_exit": False},
    "no context filter": {"quiet_max": None, "pre_er_max": None},
    "rotation rank >= 80 required": {"rank_min": 80.0},
}


def cmd_ablate(a) -> None:
    fp, rp0, pp = load_cfg(a.config)
    data = load_history(a.data)
    print(f"loaded {len(data)} coins")
    for name, over in ABLATIONS.items():
        rp = signals.params({**rp0, **over})
        m, _ = run_once(data, fp, rp, pp, with_baseline=(name == "full rules"))
        _print(m, name)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "sweep", "ablate"):
        s = sub.add_parser(name)
        s.add_argument("--data", required=True, help="folder with data.binance.vision kline zips/csvs")
        s.add_argument("--config", default=None, help="flow_config.json (flow / rules / portfolio)")
        if name == "run":
            s.add_argument("--trades", default=None, help="write every trade to this CSV")
        if name == "sweep":
            s.add_argument("--grid", required=True, help='JSON {"rule": [values...]}')
            s.add_argument("--train", type=float, default=0.6)
            s.add_argument("--min-trades", type=int, default=20)
            s.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    {"run": cmd_run, "sweep": cmd_sweep, "ablate": cmd_ablate}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
