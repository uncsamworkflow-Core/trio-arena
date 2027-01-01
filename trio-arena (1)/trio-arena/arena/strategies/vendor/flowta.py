"""
flowta.py - money-flow indicators from klines. Pure math, no I/O.

Input: closed candles, oldest first, one per period (gaps filled flat with
zero volume), each with open/high/low/close, quote_volume and taker_buy_quote
(Binance kline fields 7 and 10).

    S = series(candles, params)      # dict of numpy arrays, one value per candle
    row = snapshot(S, params)        # the last candle's values, for the dashboard

Every value at index i uses candles 0..i only (baselines use 0..i-1), so the
same series drive the live view and the backtest without look-ahead.

Definitions (USDT = quote volume):
  delta      taker buys - taker sells = 2 x taker_buy_quote - quote_volume
  imb        delta / quote_volume, -1 (all aggressive selling) .. +1 (all buying)
  vol_med    median quote volume of the previous `baseline` candles (zero-volume
             candles left out)
  spike      quote_volume / vol_med: 5 = five times a normal candle
  vol_pct    percentile of this candle's volume among the previous `pct_window`
  vol_z      z-score of log volume vs the previous `baseline` candles
  flow_x     delta / vol_med, clipped: signed flow in "normal candles" - big when
             a lot of money moved in one direction
  cvd        sum(delta) / sum(volume) over the last `flow_window` candles
  persist    share of the last `flow_window` candles with net buying
  run        consecutive candles with the same flow sign (+ buying, - selling)
  flow_dir   +1 / -1: direction of the last change detected by the two-sided
             CUSUM on flow_x (sustained or sudden), 0 before the first one
  flip_ago   candles since that change
  ema, atr   EMA(close) and Wilder ATR
  close_loc  where the close sits in the candle's range (0 low .. 1 high)
  body_atr   |close - open| / ATR
  dist_ema   (close - ema) / atr
  quiet      volume of the `context` candles before this one vs the longer
             baseline (< 1 = it was quiet: money was waiting)
  pre_er     efficiency ratio of the `context` candles before this one (low =
             it was ranging)
  share_*    filled by rotation.py (cross-coin)
"""
from __future__ import annotations

import math
import warnings
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import ta

DEFAULTS: Dict[str, Any] = {
    "baseline": 48,          # candles for the normal volume (12 h on 15m)
    "pct_window": 192,       # candles for the volume percentile (2 days on 15m)
    "flow_window": 12,       # candles for cvd / persistence (3 h on 15m)
    "context": 24,           # candles before a spike that must have been quiet / ranging
    "long_baseline": 192,    # the longer volume baseline the context is compared to
    "flow_clip": 4.0,        # flow_x is clipped to +-this (one freak candle can't own the CUSUM)
    "cusum_k": 0.15,         # CUSUM drift allowance per candle (flow_x units)
    "cusum_h": 2.0,          # CUSUM threshold: evidence needed to declare a change
    "cusum_mean": 96,        # candles for the flow baseline the CUSUM measures against
    "ema": 20,
    "atr": 14,
}


def params(user: Optional[Dict] = None) -> Dict[str, Any]:
    p = dict(DEFAULTS)
    for k, v in (user or {}).items():
        if not str(k).startswith("_"):
            p[k] = v
    ints = ("baseline", "pct_window", "flow_window", "context", "long_baseline",
            "cusum_mean", "ema", "atr")
    for k in ints:
        p[k] = int(p[k])
        if p[k] < 2:
            raise ValueError(f"flow.{k} must be >= 2")
    for k in ("flow_clip", "cusum_k", "cusum_h"):
        p[k] = float(p[k])
        if p[k] <= 0:
            raise ValueError(f"flow.{k} must be > 0")
    return p


def min_candles(p: Dict[str, Any]) -> int:
    return max(p["pct_window"], p["long_baseline"] + p["context"], p["baseline"],
               p["cusum_mean"]) + 2


# ----------------------------------------------------------------------------
#  helpers
# ----------------------------------------------------------------------------
def _arr(candles: Sequence[Dict], key: str, default: float = 0.0) -> np.ndarray:
    return np.array([float(c.get(key, default) or 0.0) for c in candles], dtype=float)


def _prior_windows(x: np.ndarray, w: int) -> np.ndarray:
    """Row i = x[i-w .. i-1] (the w values BEFORE i); NaN rows for i < w."""
    n = len(x)
    out = np.full((n, w), np.nan)
    if n > w:
        out[w:] = sliding_window_view(x, w)[:n - w]
    return out


def _rolling_sum(x: np.ndarray, w: int) -> np.ndarray:
    """Sum of x[i-w+1 .. i] (including i); NaN for i < w-1."""
    out = np.full(len(x), np.nan)
    if len(x) >= w:
        c = np.concatenate([[0.0], np.cumsum(x)])
        out[w - 1:] = c[w:] - c[:-w]
    return out


def _nanmedian_rows(m: np.ndarray) -> np.ndarray:
    out = np.full(m.shape[0], np.nan)
    ok = np.isfinite(m).sum(axis=1) > 0
    if ok.any():
        out[ok] = np.nanmedian(m[ok], axis=1)
    return out


# ----------------------------------------------------------------------------
#  the series
# ----------------------------------------------------------------------------
def series(candles: Sequence[Dict], p: Dict[str, Any]) -> Dict[str, np.ndarray]:
    with warnings.catch_warnings():                      # all-NaN warm-up rows are expected
        warnings.simplefilter("ignore", RuntimeWarning)
        return _series(candles, p)


def _series(candles: Sequence[Dict], p: Dict[str, Any]) -> Dict[str, np.ndarray]:
    n = len(candles)
    o, h, l, c = (_arr(candles, k) for k in ("open", "high", "low", "close"))
    qv = _arr(candles, "quote_volume")
    tbq = _arr(candles, "taker_buy_quote")
    tbq = np.minimum(np.maximum(tbq, 0.0), qv)              # guard bad data
    delta = 2.0 * tbq - qv
    with np.errstate(divide="ignore", invalid="ignore"):
        imb = np.where(qv > 0, delta / qv, 0.0)

    B, P, N = p["baseline"], p["pct_window"], p["flow_window"]
    qv_nz = np.where(qv > 0, qv, np.nan)                   # zero-volume candles never count

    prior_B = _prior_windows(qv_nz, B)
    vol_med = _nanmedian_rows(prior_B)
    with np.errstate(divide="ignore", invalid="ignore"):
        spike = np.where(vol_med > 0, qv / vol_med, np.nan)

    prior_P = _prior_windows(qv_nz, P)
    cnt = np.isfinite(prior_P).sum(axis=1)
    with np.errstate(invalid="ignore"):
        less = np.nansum(prior_P < qv[:, None], axis=1)
    vol_pct = np.where(cnt >= P // 2, 100.0 * less / np.maximum(cnt, 1), np.nan)
    vol_pct[qv <= 0] = np.nan

    with np.errstate(divide="ignore", invalid="ignore"):
        lq = np.log(qv_nz)
        lB = _prior_windows(lq, B)
        mu = np.nanmean(lB, axis=1)
        sd = np.nanstd(lB, axis=1)
        vol_z = np.where(sd > 1e-9, (lq - mu) / sd, np.nan)

    clip = p["flow_clip"]
    with np.errstate(divide="ignore", invalid="ignore"):
        flow_x = np.where(vol_med > 0, np.clip(delta / vol_med, -clip, clip), 0.0)
    flow_x = np.nan_to_num(flow_x)

    sd_ = _rolling_sum(delta, N)
    sq_ = _rolling_sum(qv, N)
    with np.errstate(divide="ignore", invalid="ignore"):
        cvd = np.where(sq_ > 0, sd_ / sq_, np.nan)
    persist = _rolling_sum((delta > 0).astype(float), N) / N

    run = np.zeros(n)
    for i in range(n):
        s = 1 if delta[i] > 0 else -1 if delta[i] < 0 else 0
        if i and s and np.sign(run[i - 1]) == s:
            run[i] = run[i - 1] + s
        else:
            run[i] = s

    # two-sided CUSUM on flow_x measured against its own recent mean
    M, k, hh = p["cusum_mean"], p["cusum_k"], p["cusum_h"]
    base = _prior_windows(flow_x, M)
    mu_f = np.where(np.isfinite(base).all(axis=1), np.nanmean(base, axis=1), 0.0)
    sp = sm = 0.0
    flow_dir = np.zeros(n)
    flip_ago = np.full(n, np.nan)
    flip_at = -1
    cur = 0
    cus_p = np.zeros(n)
    cus_m = np.zeros(n)
    for i in range(n):
        x = flow_x[i] - mu_f[i]
        sp = max(0.0, sp + x - k)
        sm = max(0.0, sm - x - k)
        if sp > hh:
            cur, flip_at, sp, sm = 1, i, 0.0, 0.0
        elif sm > hh:
            cur, flip_at, sp, sm = -1, i, 0.0, 0.0
        flow_dir[i] = cur
        cus_p[i], cus_m[i] = sp, sm
        if flip_at >= 0:
            flip_ago[i] = i - flip_at

    ema = np.array([np.nan if x is None else x for x in ta.ema(list(c), p["ema"])])
    atr = np.array([np.nan if x is None else x for x in ta.atr(list(h), list(l), list(c), p["atr"])])
    rng = h - l
    with np.errstate(divide="ignore", invalid="ignore"):
        close_loc = np.where(rng > 0, (c - l) / rng, 0.5)
        body_atr = np.where(atr > 0, np.abs(c - o) / atr, np.nan)
        dist_ema = np.where(atr > 0, (c - ema) / atr, np.nan)

    W, LB = p["context"], p["long_baseline"]
    ctx_med = _nanmedian_rows(_prior_windows(qv_nz, W))
    long_med = np.full(n, np.nan)
    if n > W + LB:                                           # long baseline ends where the context starts
        long_win = _prior_windows(qv_nz, LB)
        long_med[W:] = _nanmedian_rows(long_win)[:n - W]
    with np.errstate(divide="ignore", invalid="ignore"):
        quiet = np.where(long_med > 0, ctx_med / long_med, np.nan)
    pre_er = np.full(n, np.nan)
    if n > W + 1:
        win = _prior_windows(c, W + 1)                       # closes i-W-1 .. i-1
        net = np.abs(win[:, -1] - win[:, 0])
        path = np.nansum(np.abs(np.diff(win, axis=1)), axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            pre_er = np.where(path > 0, net / path, np.nan)
        pre_er[:W + 1] = np.nan

    return {"open": o, "high": h, "low": l, "close": c, "qv": qv, "delta": delta,
            "imb": imb, "vol_med": vol_med, "spike": spike, "vol_pct": vol_pct,
            "vol_z": vol_z, "flow_x": flow_x, "cvd": cvd, "persist": persist,
            "run": run, "flow_dir": flow_dir, "flip_ago": flip_ago,
            "cusum_up": cus_p, "cusum_dn": cus_m, "ema": ema, "atr": atr,
            "close_loc": close_loc, "body_atr": body_atr, "dist_ema": dist_ema,
            "quiet": quiet, "pre_er": pre_er,
            "open_time": np.array([int(x["open_time"]) for x in candles], dtype=np.int64)}


# ----------------------------------------------------------------------------
#  flow state (one readable label)
# ----------------------------------------------------------------------------
def state_at(S: Dict[str, np.ndarray], i: int, spike_min: float = 3.0) -> str:
    """ACCUMULATING / DISTRIBUTING / FLIP-IN / FLIP-OUT / ABSORPTION /
    EXHAUSTION / BALANCED for candle i."""
    g = lambda k: float(S[k][i]) if np.isfinite(S[k][i]) else None
    spike, imb, cvd, per = g("spike"), g("imb"), g("cvd"), g("persist")
    flip_ago, fdir = g("flip_ago"), g("flow_dir")
    body, atr = g("body_atr"), g("atr")
    if spike is not None and spike >= spike_min and imb is not None and abs(imb) < 0.15 \
            and body is not None and body < 0.5:
        return "ABSORPTION"                       # huge volume, balanced flow, no result
    if flip_ago is not None and flip_ago <= 2 and fdir:
        return "FLIP-IN" if fdir > 0 else "FLIP-OUT"
    if i >= 2 and spike is not None:
        prev = [S["spike"][j] for j in (i - 1, i - 2)]
        big_before = any(np.isfinite(x) and x >= spike_min for x in prev)
        if big_before and cvd is not None and imb is not None and imb < -0.1 and spike < 1.5:
            return "EXHAUSTION"                   # spike just before, buying stopped
    if cvd is not None and per is not None:
        if cvd > 0.08 and per >= 0.6:
            return "ACCUMULATING"
        if cvd < -0.08 and per <= 0.4:
            return "DISTRIBUTING"
    return "BALANCED"


def _f(x: Any, d: int = 4) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, d) if math.isfinite(x) else None


def snapshot(S: Dict[str, np.ndarray], i: Optional[int] = None, spike_min: float = 3.0
             ) -> Dict[str, Any]:
    """The values of candle i (default: the last) as plain JSON numbers."""
    n = len(S["close"])
    if n == 0:
        return {}
    i = n - 1 if i is None else i
    keys2 = ("spike", "vol_z", "flow_x", "body_atr", "dist_ema", "quiet", "pre_er")
    out: Dict[str, Any] = {k: _f(S[k][i], 2) for k in keys2}
    out.update(imb=_f(S["imb"][i], 3), cvd=_f(S["cvd"][i], 3), persist=_f(S["persist"][i], 2),
               vol_pct=_f(S["vol_pct"][i], 1), close_loc=_f(S["close_loc"][i], 2),
               run=int(S["run"][i]), flow_dir=int(S["flow_dir"][i]),
               flip_ago=None if not np.isfinite(S["flip_ago"][i]) else int(S["flip_ago"][i]),
               qv=_f(S["qv"][i], 0), delta=_f(S["delta"][i], 0), vol_med=_f(S["vol_med"][i], 0),
               ema=_f(S["ema"][i], 10), atr_pct=_f(S["atr"][i] / S["close"][i] * 100, 3)
               if S["close"][i] else None,
               above_ema=bool(np.isfinite(S["ema"][i]) and S["close"][i] > S["ema"][i]),
               state=state_at(S, i, spike_min))
    return out
