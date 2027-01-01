"""
ta.py - indicator math, nothing else.

Pure functions over plain lists of floats (oldest first). No I/O, no state, no
Binance. Every series function returns a list the SAME length as its input,
with None where the indicator is not defined yet (warm-up), so index i always
means the same candle in every series.

Conventions follow TradingView / TA-Lib so the numbers can be compared with a
chart:
  * EMA, RMA (Wilder) are seeded with the simple average of the first `n`
    defined values, then smoothed.
  * Bollinger Bands use the POPULATION standard deviation.
  * ATR / ADX use Wilder's smoothing (RMA).
  * MFI uses plain rolling sums over `n` bars.
"""
from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

Series = List[Optional[float]]


# ----------------------------------------------------------------------------
#  Smoothers
# ----------------------------------------------------------------------------
def _first_defined(values: Sequence[Optional[float]]) -> int:
    for i, v in enumerate(values):
        if v is not None:
            return i
    return len(values)


def sma(values: Sequence[Optional[float]], n: int) -> Series:
    out: Series = [None] * len(values)
    start = _first_defined(values)
    if n < 1 or len(values) - start < n:
        return out
    total = sum(values[start:start + n])                    # type: ignore[arg-type]
    out[start + n - 1] = total / n
    for i in range(start + n, len(values)):
        total += values[i] - values[i - n]                  # type: ignore[operator]
        out[i] = total / n
    return out


def ema(values: Sequence[Optional[float]], n: int) -> Series:
    """EMA seeded with the SMA of the first n defined values."""
    out: Series = [None] * len(values)
    start = _first_defined(values)
    if n < 1 or len(values) - start < n:
        return out
    alpha = 2.0 / (n + 1)
    prev = sum(values[start:start + n]) / n                 # type: ignore[arg-type]
    out[start + n - 1] = prev
    for i in range(start + n, len(values)):
        prev = alpha * values[i] + (1 - alpha) * prev       # type: ignore[operator]
        out[i] = prev
    return out


def rma(values: Sequence[Optional[float]], n: int) -> Series:
    """Wilder's smoothing (alpha = 1/n), seeded with the SMA of the first n."""
    out: Series = [None] * len(values)
    start = _first_defined(values)
    if n < 1 or len(values) - start < n:
        return out
    prev = sum(values[start:start + n]) / n                 # type: ignore[arg-type]
    out[start + n - 1] = prev
    for i in range(start + n, len(values)):
        prev = (prev * (n - 1) + values[i]) / n             # type: ignore[operator]
        out[i] = prev
    return out


def stdev_pop(values: Sequence[float], n: int) -> Series:
    """Rolling POPULATION standard deviation over n values."""
    out: Series = [None] * len(values)
    if n < 1:
        return out
    for i in range(n - 1, len(values)):
        w = values[i - n + 1:i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return out


# ----------------------------------------------------------------------------
#  Volatility
# ----------------------------------------------------------------------------
def true_range(high: Sequence[float], low: Sequence[float], close: Sequence[float]) -> List[float]:
    """TR[0] = high - low; TR[i] = max(h-l, |h-prev close|, |l-prev close|)."""
    out: List[float] = []
    for i in range(len(close)):
        if i == 0:
            out.append(high[i] - low[i])
        else:
            pc = close[i - 1]
            out.append(max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc)))
    return out


def atr(high: Sequence[float], low: Sequence[float], close: Sequence[float], n: int = 14) -> Series:
    return rma(true_range(high, low, close), n)


def bbands(close: Sequence[float], n: int = 20, k: float = 2.0
           ) -> Tuple[Series, Series, Series, Series]:
    """(middle, upper, lower, width) with width = (upper - lower) / middle."""
    mid = sma(close, n)
    sd = stdev_pop(close, n)
    up: Series = [None] * len(close)
    lo: Series = [None] * len(close)
    bw: Series = [None] * len(close)
    for i in range(len(close)):
        if mid[i] is None or sd[i] is None:
            continue
        up[i] = mid[i] + k * sd[i]
        lo[i] = mid[i] - k * sd[i]
        bw[i] = (up[i] - lo[i]) / mid[i] if mid[i] else None
    return mid, up, lo, bw


# ----------------------------------------------------------------------------
#  Trend / momentum
# ----------------------------------------------------------------------------
def rsi(close: Sequence[float], n: int = 14) -> Series:
    """RSI, Wilder smoothing."""
    out: Series = [None] * len(close)
    if len(close) < n + 1:
        return out
    gains = [0.0] + [max(close[i] - close[i - 1], 0.0) for i in range(1, len(close))]
    losses = [0.0] + [max(close[i - 1] - close[i], 0.0) for i in range(1, len(close))]
    avg_g = sum(gains[1:n + 1]) / n
    avg_l = sum(losses[1:n + 1]) / n

    def val(g: float, l: float) -> float:
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100 - 100 / (1 + g / l)
    out[n] = val(avg_g, avg_l)
    for i in range(n + 1, len(close)):
        avg_g = (avg_g * (n - 1) + gains[i]) / n
        avg_l = (avg_l * (n - 1) + losses[i]) / n
        out[i] = val(avg_g, avg_l)
    return out


def adx(high: Sequence[float], low: Sequence[float], close: Sequence[float], n: int = 14
        ) -> Tuple[Series, Series, Series]:
    """(ADX, +DI, -DI), Wilder. Directional movement starts at index 1."""
    size = len(close)
    adx_s: Series = [None] * size
    pdi_s: Series = [None] * size
    mdi_s: Series = [None] * size
    if size < 2 * n + 1:
        return adx_s, pdi_s, mdi_s
    tr = true_range(high, low, close)[1:]
    pdm: List[float] = []
    mdm: List[float] = []
    for i in range(1, size):
        up, down = high[i] - high[i - 1], low[i - 1] - low[i]
        pdm.append(up if (up > down and up > 0) else 0.0)
        mdm.append(down if (down > up and down > 0) else 0.0)
    s_tr, s_p, s_m = rma(tr, n), rma(pdm, n), rma(mdm, n)
    dx: Series = []
    for i in range(len(tr)):
        if s_tr[i] is None or not s_tr[i]:
            dx.append(None)
            continue
        p, m = 100 * s_p[i] / s_tr[i], 100 * s_m[i] / s_tr[i]
        pdi_s[i + 1], mdi_s[i + 1] = p, m
        dx.append(100 * abs(p - m) / (p + m) if (p + m) else 0.0)
    smooth = rma(dx, n)
    for i, v in enumerate(smooth):
        adx_s[i + 1] = v
    return adx_s, pdi_s, mdi_s


def macd(close: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
         ) -> Tuple[Series, Series, Series]:
    """(MACD line, signal line, histogram)."""
    ef, es = ema(close, fast), ema(close, slow)
    line: Series = [(f - s) if (f is not None and s is not None) else None
                    for f, s in zip(ef, es)]
    sig = ema(line, signal)
    hist: Series = [(m - s) if (m is not None and s is not None) else None
                    for m, s in zip(line, sig)]
    return line, sig, hist


# ----------------------------------------------------------------------------
#  Volume flow
# ----------------------------------------------------------------------------
def obv(close: Sequence[float], volume: Sequence[float]) -> List[float]:
    """On-Balance Volume, starting at 0. Only differences are meaningful."""
    out = [0.0] * len(close)
    for i in range(1, len(close)):
        if close[i] > close[i - 1]:
            out[i] = out[i - 1] + volume[i]
        elif close[i] < close[i - 1]:
            out[i] = out[i - 1] - volume[i]
        else:
            out[i] = out[i - 1]
    return out


def mfi(high: Sequence[float], low: Sequence[float], close: Sequence[float],
        volume: Sequence[float], n: int = 14) -> Series:
    """Money Flow Index: typical price x volume, rolling sums over n bars."""
    size = len(close)
    out: Series = [None] * size
    if size < n + 1:
        return out
    tp = [(high[i] + low[i] + close[i]) / 3 for i in range(size)]
    pos = [0.0] * size
    neg = [0.0] * size
    for i in range(1, size):
        flow = tp[i] * volume[i]
        if tp[i] > tp[i - 1]:
            pos[i] = flow
        elif tp[i] < tp[i - 1]:
            neg[i] = flow
    for i in range(n, size):
        p, m = sum(pos[i - n + 1:i + 1]), sum(neg[i - n + 1:i + 1])
        if m == 0:
            out[i] = 100.0 if p > 0 else 50.0
        else:
            out[i] = 100 - 100 / (1 + p / m)
    return out


# ----------------------------------------------------------------------------
#  Small helpers
# ----------------------------------------------------------------------------
def last(series: Sequence[Optional[float]], back: int = 0) -> Optional[float]:
    """series[-1 - back], or None when it is missing / not defined."""
    i = len(series) - 1 - back
    return series[i] if 0 <= i < len(series) else None


def efficiency_ratio(values: Sequence[float], n: int, end: Optional[int] = None) -> Optional[float]:
    """Kaufman: |net move| / total path over the n bars ending at `end`
    (default: last). 1 = straight line, 0 = pure chop."""
    end = len(values) - 1 if end is None else end
    if n < 1 or end - n < 0:
        return None
    path = sum(abs(values[i] - values[i - 1]) for i in range(end - n + 1, end + 1))
    if path == 0:
        return 0.0
    return abs(values[end] - values[end - n]) / path


def percentile_rank(series: Sequence[Optional[float]], window: int,
                    end: Optional[int] = None) -> Optional[float]:
    """Where series[end] sits among the last `window` defined values ending at
    `end`, as 0..100 (share of values that are <= it). Needs >= window/2."""
    end = len(series) - 1 if end is None else end
    if end < 0 or series[end] is None:
        return None
    vals = [v for v in series[max(0, end - window + 1):end + 1] if v is not None]
    if len(vals) < max(5, window // 2):
        return None
    cur = series[end]
    return 100.0 * sum(1 for v in vals if v <= cur) / len(vals)      # type: ignore[operator]


def crossings(a: Sequence[float], b: Sequence[Optional[float]], start: int, end: int) -> int:
    """How many times a crosses b (sign change of a - b) over bars start..end."""
    count, prev = 0, 0
    for i in range(max(start, 0), end + 1):
        if b[i] is None:
            continue
        d = a[i] - b[i]                                     # type: ignore[operator]
        s = 1 if d > 0 else -1 if d < 0 else 0
        if s and prev and s != prev:
            count += 1
        if s:
            prev = s
    return count
