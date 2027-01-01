"""What every strategy provides. A strategy only decides; the engine sizes, fills, charges and records.

plan(ctx, me) is called after each closed candle of `every` and returns the complete list of orders it wants now:
resting entry orders that are not repeated are cancelled.
"""
from __future__ import annotations

import numpy as np

from ..ctx import DAY
from ..engine import Order

PROVEN, YOURS, CLAUDE, BASE, DESK = "Proven traders", "Yours", "Claude", "Baselines", "Desks"


class Strategy:
    id = name = short = owner = ""
    group = YOURS
    market = "perp"                 # perp | spot
    every = "1d"                    # 1d | 1h | 15m : when plan() runs
    universe = "majors"             # majors | liquid | a list of symbols
    need = {"1d": 260}              # closed candles needed per timeframe
    side = "long and short"
    label = "Original"              # Original | Yours | Claude | Baseline | Interpretation
    card: dict = {}                 # idea, signal, entry, stop, manage, exit, size, open (left open by the source), sources, note
    defaults: dict = {}             # starting controls
    params: dict = {}
    oco = True                      # a filled entry cancels the opposite entry on the same coin
    log_orders = True
    risk_sized = False              # True: its own size rule is "risk / distance to the stop"
    reference = False               # True: a coin that is simply held, to compare with
    portfolio = False               # True: it holds target weights; its size is changed with size_mult only
    uses_price = False              # True: on_price() is called on every price update of an open position

    def __init__(self, **over):
        self.p = {**self.params, **over}

    def plan(self, ctx, me) -> list:
        raise NotImplementedError

    def prepare(self, ctx):
        """Heavy arithmetic that needs candles only. It runs before the engine is locked, so that prices and stops of all other
        accounts go on meanwhile. Whatever it returns is kept in self.ready until plan() runs."""

    def watch(self, ctx, me) -> list:
        """One row per coin: what is checked, its value now, what is needed, met or not."""
        return []

    def allow(self, eng, sid, symbol, side):
        """A last word of the strategy's own limits when an entry or pyramid step triggers. Text = refused because."""
        return None

    def on_open(self, eng, sid, symbol, t): ...
    def on_closed(self, eng, sid, trade, t): ...
    def on_price(self, eng, sid, symbol, best, last, t, live): ...


def row(symbol, checks, side="", state="", trigger=None):
    """checks: (name, value now, what is needed, met). met = None: information, not a condition."""
    c = [{"name": n, "now": now, "need": need, "ok": None if ok is None else bool(ok)} for n, now, need, ok in checks]
    k = [x["ok"] for x in c if x["ok"] is not None]
    return {"symbol": symbol, "side": side, "state": state, "checks": c, "passed": sum(k), "of": len(k), "trigger": trigger}


# ---------------------------------------------------------------- indicators on plain arrays, oldest first
def true_range(s):
    pc = np.r_[s.C[0], s.C[:-1]]
    return np.maximum(s.H - s.L, np.maximum(abs(s.H - pc), abs(s.L - pc)))


def wilder(x, n):
    """First value = simple average of n, then (previous x (n-1) + new) / n."""
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = x[:n].mean()
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def ema(x, n):
    a = 2 / (n + 1)
    out = np.empty(len(x)); out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = out[i - 1] + a * (x[i] - out[i - 1])
    return out


def sma(x, n, back=0):
    e = len(x) - back
    return float(np.mean(x[e - n:e])) if e >= n else float("nan")


def atr_sma(s, n, back=0):
    """Simple average of the true range (how TRIO measures ATR)."""
    tr = true_range(s)[1:]
    e = len(tr) - back
    return float(np.mean(tr[e - n:e])) if e >= n else float("nan")


def adx(s, n=14):
    up, dn = np.diff(s.H, prepend=s.H[0]), -np.diff(s.L, prepend=s.L[0])
    tr = wilder(true_range(s), n)
    with np.errstate(invalid="ignore", divide="ignore"):
        p = 100 * wilder(np.where((up > dn) & (up > 0), up, 0), n) / tr
        m = 100 * wilder(np.where((dn > up) & (dn > 0), dn, 0), n) / tr
        x = np.nan_to_num(100 * abs(p - m) / np.where(p + m == 0, 1, p + m))
    return np.r_[np.full(n - 1, np.nan), wilder(x[n - 1:], n)], p, m


def rsi_wilder(c, n):
    dl = np.diff(c)
    up, dn = wilder(np.where(dl > 0, dl, 0), n), wilder(np.where(dl < 0, -dl, 0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.r_[np.nan, 100 - 100 / (1 + up / dn)]
