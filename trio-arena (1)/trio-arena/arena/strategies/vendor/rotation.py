"""
rotation.py - where the money is going, across the whole universe.

    R = panel(series_by_coin, window=12)      # time x coin matrices
    rows = leaderboard(R, t=-1)               # one row per coin at time t

All coins are put on one time grid (open_time). For each candle t and coin c,
over the last `window` candles (t-window+1 .. t):

  share_ratio  the coin's share of the universe's traded USDT now, divided by
               its NORMAL share (from each coin's own vol_med). 2.0 = the coin is
               drawing twice its usual slice of the market's money.
  share_trend  share_ratio now / share_ratio `window` candles ago: > 1 = money
               is moving INTO the coin, < 1 = moving out.
  net_flow     taker buys - taker sells over the window, in units of a normal
               window's volume: +0.5 = net buying worth half a normal window.
  flow_rank    percentile of net_flow among the coins at t (100 = most buying)
  breadth      (per t) share of coins with net buying
  activity     (per t) universe volume over the window vs normal (> 1 = busy)

Uses only candles up to t, like flowta.
"""
from __future__ import annotations

import warnings
from typing import Any, Dict, List, Optional

import numpy as np


def _roll_sum_cols(x: np.ndarray, w: int) -> np.ndarray:
    """Rolling sum over rows (time) for every column; NaN until w rows."""
    out = np.full_like(x, np.nan)
    if x.shape[0] >= w:
        z = np.nan_to_num(x)
        c = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(z, axis=0)])
        out[w - 1:] = c[w:] - c[:-w]
        # a coin missing any candle in the window has no value
        miss = np.isnan(x).astype(float)
        cm = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(miss, axis=0)])
        holes = np.full_like(x, 1.0)
        holes[w - 1:] = cm[w:] - cm[:-w]
        out[holes > 0] = np.nan
    return out


def panel(series_by_coin: Dict[str, Dict[str, np.ndarray]], window: int = 12) -> Dict[str, Any]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return _panel(series_by_coin, window)


def _panel(sbc: Dict[str, Dict[str, np.ndarray]], window: int) -> Dict[str, Any]:
    coins = sorted(sbc)
    times = np.unique(np.concatenate([sbc[c]["open_time"] for c in coins])) if coins else \
        np.array([], dtype=np.int64)
    T, C = len(times), len(coins)
    qv = np.full((T, C), np.nan)
    delta = np.full((T, C), np.nan)
    med = np.full((T, C), np.nan)
    for j, c in enumerate(coins):
        idx = np.searchsorted(times, sbc[c]["open_time"])
        qv[idx, j] = sbc[c]["qv"]
        delta[idx, j] = sbc[c]["delta"]
        med[idx, j] = sbc[c]["vol_med"]
    w = int(window)
    vol_w = _roll_sum_cols(qv, w)
    flow_w = _roll_sum_cols(delta, w)
    base_w = med * w                                   # a normal window for this coin
    ok = np.isfinite(vol_w) & np.isfinite(base_w) & (base_w > 0)
    tot_now = np.where(ok, vol_w, 0.0).sum(axis=1, keepdims=True)
    tot_base = np.where(ok, base_w, 0.0).sum(axis=1, keepdims=True)
    share_now = np.where(ok & (tot_now > 0), vol_w / np.where(tot_now > 0, tot_now, 1), np.nan)
    share_base = np.where(ok & (tot_base > 0), base_w / np.where(tot_base > 0, tot_base, 1), np.nan)
    share_ratio = share_now / share_base
    share_trend = np.full((T, C), np.nan)
    if T > w:
        share_trend[w:] = share_ratio[w:] / share_ratio[:-w]
    net_flow = np.where(ok, flow_w / base_w, np.nan)
    # percentile rank of net_flow across coins at each t
    flow_rank = np.full((T, C), np.nan)
    for t in range(T):
        row = net_flow[t]
        good = np.isfinite(row)
        k = int(good.sum())
        if k >= 2:
            order = row[good].argsort().argsort()
            flow_rank[t, good] = 100.0 * order / (k - 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        breadth = np.where(ok.sum(axis=1) > 0,
                           (np.where(ok, net_flow, 0) > 0).sum(axis=1) / np.maximum(ok.sum(axis=1), 1),
                           np.nan)
        activity = np.where(tot_base[:, 0] > 0, tot_now[:, 0] / tot_base[:, 0], np.nan)
    return {"coins": coins, "times": times, "share_ratio": share_ratio, "share_trend": share_trend,
            "net_flow": net_flow, "flow_rank": flow_rank, "breadth": breadth,
            "activity": activity, "col": {c: j for j, c in enumerate(coins)}}


def _f(x: Any, d: int = 3) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, d) if np.isfinite(x) else None


def leaderboard(R: Dict[str, Any], t: int = -1) -> List[Dict[str, Any]]:
    """Every coin at time index t, most net buying first."""
    if not len(R["times"]):
        return []
    rows = []
    for c, j in R["col"].items():
        rows.append({"coin": c, "share_ratio": _f(R["share_ratio"][t, j]),
                     "share_trend": _f(R["share_trend"][t, j]),
                     "net_flow": _f(R["net_flow"][t, j]), "flow_rank": _f(R["flow_rank"][t, j], 1)})
    rows.sort(key=lambda r: -(r["net_flow"] if r["net_flow"] is not None else -1e9))
    return rows


def market_line(R: Dict[str, Any], t: int = -1) -> Dict[str, Any]:
    if not len(R["times"]):
        return {}
    return {"breadth": _f(R["breadth"][t], 3), "activity": _f(R["activity"][t], 3),
            "open_time": int(R["times"][t])}
