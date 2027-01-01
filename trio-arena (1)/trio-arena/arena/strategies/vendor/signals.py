"""
signals.py - the cash-following rules. One CoinBook per coin; the backtester
and the live paper trader drive it the same way, so a backtest tests exactly
what runs live.

Per closed candle i (after the candle closes):
    book.on_close(i, S, rot)  -> None, or {"action": "enter", ...}  (fill next open)
                                       or {"action": "exit", ...}   (fill next open)
Per candle while holding (its open/high/low, before on_close):
    book.intrabar(i, o, h, l) -> [(fraction, price, reason)]  stop / profit lock fills
After a fill:   book.entered(price, i, atr) / book.exited(price, i, reason)

THE RULES (every threshold is in `params`, every block can be switched off)

ENTRY "cash in" - the money arrives:
  spike candle j:  volume >= spike_min x normal AND in the top (100-pct_min)% of
                   recent volume, taker buys >= (1+imb_min)/2 of it, a green close
                   in the top part of the candle (close_loc_min), above the EMA,
                   real body (body_atr_min)
  context (opt.):  before j it was quiet (quiet_max) and ranging (pre_er_max)
  confirmation:    `confirm_bars` candles after j (0 = enter on the spike close):
                   no close below the spike candle's middle, buying not reversed
                   (cvd over those candles >= confirm_cvd_min), still above the EMA
  rotation (opt.): the coin's net flow ranks in the top (100-rank_min)% of the
                   universe at i
  not chasing:     close <= spike close + max_ext_atr x ATR
  stop:            below the spike candle's low (minus stop_buffer_atr x ATR), and
                   at least min_stop_atr x ATR below the entry close

PROFIT LOCK - the correction is inevitable:
  when price reaches entry + lock_atr x ATR (or + lock_pct %, whichever comes
  first), sell lock_frac of the position there; the stop on the rest moves to
  break-even (entry + costs). The rest trails: stop = highest close since entry
  - trail_atr x ATR (updated at each close).

CASH OUT - the money leaves:
  the flow change detector turns to selling (flow_dir -1, within flip_recent
  candles) AND the close is below the EMA -> exit everything at the next open.
  time stop: max_hold_bars without reaching the lock -> exit.

SECOND CHANCE - re-entry after the correction:
  after a profitable exit, for reentry_window candles: once price has pulled
  back at least reentry_pullback of the move (entry -> peak) without closing
  below the original stop, and buying returns AFTER the pullback low (over at
  least reentry_min_bars candles since that low: net buying, and either the
  flow detector turned to buying or reentry_persist of those candles were net
  buying) with a close above the EMA, enter again. At most max_reentries per
  move. Flow from before the low never counts (it would be stale).

After a stop-loss the coin cools down for cooldown_bars.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

DEFAULTS: Dict[str, Any] = {
    # entry: the spike
    "spike_min": 5.0, "pct_min": 98.0, "imb_min": 0.30, "close_loc_min": 0.60,
    "body_atr_min": 0.6, "need_above_ema": True,
    # entry: context before the spike (None = off)
    "quiet_max": 1.2, "pre_er_max": 0.6,
    # entry: confirmation
    "confirm_bars": 1, "confirm_cvd_min": 0.0, "max_ext_atr": 2.5,
    # entry: rotation (None = off)
    "rank_min": None,
    # risk
    "stop_buffer_atr": 0.2, "min_stop_atr": 1.0, "max_stop_pct": 8.0,
    # profit lock
    "lock": True, "lock_atr": 2.5, "lock_pct": None, "lock_frac": 0.5,
    "trail_atr": 2.0, "breakeven_after_lock": True,
    # cash out
    "flow_exit": True, "flip_recent": 1, "max_hold_bars": 96,
    # second chance
    "reentry": True, "reentry_window": 48, "reentry_pullback": 0.38, "reentry_persist": 0.6,
    "reentry_min_bars": 2,
    "max_reentries": 1,
    # misc
    "cooldown_bars": 8, "cost_pct": 0.15,
}

NONE_OK = {"quiet_max", "pre_er_max", "rank_min", "lock_pct", "max_ext_atr", "max_stop_pct"}


def params(user: Optional[Dict] = None) -> Dict[str, Any]:
    p = dict(DEFAULTS)
    for k, v in (user or {}).items():
        if str(k).startswith("_"):
            continue
        if k not in DEFAULTS:
            raise ValueError(f"rules.{k} is not a known setting")
        p[k] = v
    for k, v in p.items():
        if v is None and k not in NONE_OK:
            raise ValueError(f"rules.{k} cannot be null")
    for k in ("confirm_bars", "max_hold_bars", "reentry_window", "max_reentries",
              "cooldown_bars", "flip_recent", "reentry_min_bars"):
        p[k] = int(p[k])
        if p[k] < 0:
            raise ValueError(f"rules.{k} must be >= 0")
    if not 0 < float(p["lock_frac"]) <= 1:
        raise ValueError("rules.lock_frac must be in (0, 1]")
    if not 0 < float(p["reentry_pullback"]) < 1:
        raise ValueError("rules.reentry_pullback must be in (0, 1)")
    if not 0 <= float(p["imb_min"]) < 1:
        raise ValueError("rules.imb_min must be in [0, 1)")
    return p


def _v(S: Dict[str, np.ndarray], k: str, i: int) -> Optional[float]:
    if i < 0 or i >= len(S[k]):
        return None
    x = float(S[k][i])
    return x if math.isfinite(x) else None


# ----------------------------------------------------------------------------
#  pure checks (also used by the dashboard to explain a coin)
# ----------------------------------------------------------------------------
def spike_ok(S: Dict[str, np.ndarray], j: int, p: Dict[str, Any]) -> Tuple[bool, str]:
    """Is candle j a qualifying cash-in spike? (ok, reason if not)"""
    g = lambda k: _v(S, k, j)
    sp, pc, imb, cl, body = g("spike"), g("vol_pct"), g("imb"), g("close_loc"), g("body_atr")
    if sp is None or pc is None:
        return False, "no volume baseline yet"
    if sp < p["spike_min"]:
        return False, f"volume {sp:.1f}x < {p['spike_min']:g}x"
    if pc < p["pct_min"]:
        return False, f"volume percentile {pc:.0f} < {p['pct_min']:g}"
    if imb is None or imb < p["imb_min"]:
        return False, f"taker buys {((imb or 0) + 1) * 50:.0f}% < {(p['imb_min'] + 1) * 50:.0f}%"
    if S["close"][j] <= S["open"][j]:
        return False, "red candle"
    if cl is None or cl < p["close_loc_min"]:
        return False, "close not near the high"
    if body is None or body < p["body_atr_min"]:
        return False, "small body"
    if p["need_above_ema"] and not (_v(S, "ema", j) and S["close"][j] > S["ema"][j]):
        return False, "closed below the EMA"
    if p["quiet_max"] is not None:
        q = g("quiet")
        if q is None or q > p["quiet_max"]:
            return False, "not quiet before"
    if p["pre_er_max"] is not None:
        e = g("pre_er")
        if e is None or e > p["pre_er_max"]:
            return False, "was trending before (not a range)"
    return True, ""


def confirm_ok(S: Dict[str, np.ndarray], j: int, i: int, p: Dict[str, Any]) -> Tuple[bool, str]:
    """Do candles j+1..i confirm the spike at j?"""
    if i == j:
        return True, ""
    mid = (S["high"][j] + S["low"][j]) / 2
    if np.any(S["close"][j + 1:i + 1] < mid):
        return False, "closed below the spike's middle"
    q = S["qv"][j + 1:i + 1].sum()
    cvd = S["delta"][j + 1:i + 1].sum() / q if q > 0 else 0.0
    if cvd < p["confirm_cvd_min"]:
        return False, f"buying faded after the spike (flow {cvd:+.2f})"
    if not (_v(S, "ema", i) and S["close"][i] > S["ema"][i]):
        return False, "lost the EMA"
    return True, ""


def entry_signal(S: Dict[str, np.ndarray], i: int, p: Dict[str, Any],
                 rank: Optional[float] = None) -> Tuple[Optional[Dict], str]:
    """A fresh entry at the close of candle i? (signal or None, reason)"""
    j = i - p["confirm_bars"]
    if j < 1:
        return None, "too early"
    ok, why = spike_ok(S, j, p)
    if not ok:
        return None, why
    ok, why = confirm_ok(S, j, i, p)
    if not ok:
        return None, why
    atr = _v(S, "atr", i)
    if atr is None or atr <= 0:
        return None, "no ATR"
    if p["max_ext_atr"] is not None and S["close"][i] > S["close"][j] + p["max_ext_atr"] * atr:
        return None, "already ran away (not chasing)"
    if p["rank_min"] is not None and (rank is None or rank < p["rank_min"]):
        return None, f"net-flow rank {rank if rank is not None else '?'} < {p['rank_min']:g}"
    stop = min(S["low"][j] - p["stop_buffer_atr"] * atr, S["close"][i] - p["min_stop_atr"] * atr)
    if p["max_stop_pct"] is not None and stop < S["close"][i] * (1 - p["max_stop_pct"] / 100):
        return None, "stop too far"
    return {"action": "enter", "kind": "spike", "spike_i": j, "stop": float(stop),
            "spike": _v(S, "spike", j), "imb": _v(S, "imb", j), "rank": rank,
            "score": (rank or 0) * 1000 + (_v(S, "spike", j) or 0)}, ""


def candidates(S: Dict[str, np.ndarray], p: Dict[str, Any]) -> np.ndarray:
    """Candles that could be a spike (cheap pre-filter; spike_ok decides)."""
    with np.errstate(invalid="ignore"):
        return (np.nan_to_num(S["spike"]) >= p["spike_min"]) & \
               (np.nan_to_num(S["vol_pct"]) >= p["pct_min"])


# ----------------------------------------------------------------------------
#  the per-coin state machine
# ----------------------------------------------------------------------------
class CoinBook:
    IDLE, IN, WATCH, COOL = "IDLE", "IN", "WATCH", "COOL"

    def __init__(self, coin: str, p: Dict[str, Any]):
        self.coin, self.p = coin, p
        self.state = self.IDLE
        self.frac = 0.0                     # share of the original position still held
        self.entry = self.stop = self.atr0 = 0.0
        self.entry_i = -1
        self.locked = False
        self.peak_close = self.peak_high = 0.0
        self.kind = ""
        self.move: Dict[str, Any] = {}      # the move a re-entry belongs to
        self.until = -1                     # COOL / WATCH end
        self.pending: Optional[Dict] = None
        self.entry_fn = entry_signal          # swapped for random entries in the baseline test

    # -- fills ---------------------------------------------------------------------
    def entered(self, price: float, i: int, atr: float, signal: Dict) -> None:
        self.state, self.frac, self.entry, self.entry_i = self.IN, 1.0, float(price), i
        self.atr0 = float(atr)
        self.stop = float(signal["stop"])
        self.locked = False
        self.peak_close = self.peak_high = float(price)
        self.kind = signal.get("kind", "spike")
        if self.kind == "spike":
            self.move = {"start": float(price), "floor": float(signal["stop"]), "reentries": 0}
        elif self.move:
            self.move["reentries"] = self.move.get("reentries", 0) + 1
        self.pending = None

    def _lock_price(self) -> Optional[float]:
        p = self.p
        lv = []
        if p["lock_atr"] is not None:
            lv.append(self.entry + p["lock_atr"] * self.atr0)
        if p["lock_pct"] is not None:
            lv.append(self.entry * (1 + p["lock_pct"] / 100))
        return min(lv) if lv else None

    def intrabar(self, i: int, o: float, h: float, l: float) -> List[Tuple[float, float, str]]:
        """Stop / lock fills inside candle i. Conservative: if one candle
        touches both, the stop is assumed to come first."""
        if self.state != self.IN or self.frac <= 0:
            return []
        fills: List[Tuple[float, float, str]] = []
        self.peak_high = max(self.peak_high, h)
        if l <= self.stop:
            px = min(o, self.stop)                         # gapped through: the open
            reason = "stop" if not self.locked else ("breakeven" if self.stop <= self.entry * 1.01
                                                       else "trail")
            fills.append((self.frac, px, reason))
            self.frac = 0.0
            return fills
        if self.p["lock"] and not self.locked:
            lp = self._lock_price()
            if lp is not None and h >= lp:
                px = max(o, lp)                            # gapped above: the open
                part = self.frac * float(self.p["lock_frac"])
                fills.append((part, px, "lock"))
                self.frac -= part
                self.locked = True
                if self.p["breakeven_after_lock"]:
                    self.stop = max(self.stop, self.entry * (1 + 2 * self.p["cost_pct"] / 100))
        return fills

    def exited(self, price: float, i: int, reason: str) -> None:
        """The position is fully closed (by intrabar fills or an exit order)."""
        profit = price > self.entry * (1 + 2 * self.p["cost_pct"] / 100) or self.locked
        self.frac = 0.0
        self.pending = None
        if reason == "stop" and not self.locked:
            self.state, self.until = self.COOL, i + self.p["cooldown_bars"]
        elif (self.p["reentry"] and profit and self.move
              and self.move.get("reentries", 0) < self.p["max_reentries"]):
            self.state, self.until = self.WATCH, i + self.p["reentry_window"]
            self.move["peak"] = max(self.move.get("peak", 0.0), self.peak_high)
            self.move["pulled"] = False
            self.move["low"] = float("inf")
        else:
            self.state, self.until = self.IDLE, -1

    # -- the close of candle i ------------------------------------------------------
    def on_close(self, i: int, S: Dict[str, np.ndarray], rank: Optional[float] = None
                 ) -> Optional[Dict]:
        p = self.p
        c = float(S["close"][i])
        if self.state == self.IN and self.frac > 0:
            self.peak_close = max(self.peak_close, c)
            atr = _v(S, "atr", i) or self.atr0
            if self.locked:
                self.stop = max(self.stop, self.peak_close - p["trail_atr"] * atr)
            fd, fa = _v(S, "flow_dir", i), _v(S, "flip_ago", i)
            ema = _v(S, "ema", i)
            if (p["flow_exit"] and fd == -1 and fa is not None and fa <= p["flip_recent"]
                    and ema is not None and c < ema):
                return {"action": "exit", "reason": "cash-out"}
            if not self.locked and p["max_hold_bars"] and i - self.entry_i >= p["max_hold_bars"]:
                return {"action": "exit", "reason": "time"}
            return None
        if self.state == self.COOL:
            if i < self.until:
                return None
            self.state = self.IDLE
        if self.state == self.WATCH:
            if i > self.until:
                self.state = self.IDLE
            else:
                sig = self._reentry(i, S, rank)
                if sig:
                    return sig
                # a brand-new spike still counts while watching
        if self.state in (self.IDLE, self.WATCH):
            cand = S.get("_cand")
            j = i - p["confirm_bars"]
            if cand is not None and (j < 0 or not cand[j]):
                return None                                # fast path: no spike to confirm
            sig, _ = self.entry_fn(S, i, p, rank)
            return sig
        return None

    def _reentry(self, i: int, S: Dict[str, np.ndarray], rank: Optional[float]) -> Optional[Dict]:
        p, m = self.p, self.move
        c, low = float(S["close"][i]), float(S["low"][i])
        if c < m["floor"]:
            self.state = self.IDLE                         # the move is broken
            return None
        if float(S["high"][i]) > m["peak"]:            # new high after the exit:
            m["peak"], m["low"], m["pulled"] = float(S["high"][i]), float("inf"), False
        if low < m["low"]:
            m["low"], m["low_i"] = low, i
        span = m["peak"] - m["start"]
        if span > 0 and m["peak"] - m["low"] >= p["reentry_pullback"] * span:
            m["pulled"] = True
        if not m["pulled"]:
            return None
        ema = _v(S, "ema", i)
        if ema is None or c <= ema:
            return None
        # buying must come back AFTER the pullback low (older flow doesn't count)
        a = m.get("low_i", i) + 1
        if i - a + 1 < p["reentry_min_bars"]:
            return None
        d = S["delta"][a:i + 1]
        q = S["qv"][a:i + 1].sum()
        cvd = d.sum() / q if q > 0 else 0.0
        per = float((d > 0).mean())
        fd, fa = _v(S, "flow_dir", i), _v(S, "flip_ago", i)
        flipped = fd == 1 and fa is not None and i - fa >= a
        if not (cvd > 0 and (flipped or per >= p["reentry_persist"])):
            return None
        atr = _v(S, "atr", i) or 0.0
        stop = min(m["low"] - p["stop_buffer_atr"] * atr, c - p["min_stop_atr"] * atr)
        stop = max(stop, m["floor"])
        if p["max_stop_pct"] is not None and stop < c * (1 - p["max_stop_pct"] / 100):
            return None
        return {"action": "enter", "kind": "reentry", "stop": float(stop), "rank": rank,
                "score": (rank or 0) * 1000 + 1}

    _SAVE = ("state", "frac", "entry", "stop", "atr0", "entry_i", "locked", "peak_close",
             "peak_high", "kind", "move", "until")

    def to_dict(self) -> Dict[str, Any]:
        d = {k: getattr(self, k) for k in self._SAVE}
        d["move"] = {k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                     for k, v in (self.move or {}).items()}
        return d

    def load(self, d: Dict[str, Any]) -> None:
        for k in self._SAVE:
            if k in d:
                setattr(self, k, d[k])
        if self.move and self.move.get("low") is None:
            self.move["low"] = float("inf")

    def shift(self, d: int) -> None:
        """The live candle window moved forward by d candles: index 0 is now
        what index d was. Keep every stored candle index pointing at the same
        candle."""
        if not d:
            return
        self.entry_i -= d
        self.until -= d
        if self.move and "low_i" in self.move:
            self.move["low_i"] -= d

    def view(self) -> Dict[str, Any]:
        return {"state": self.state, "frac": round(self.frac, 3), "entry": self.entry,
                "stop": self.stop, "locked": self.locked, "kind": self.kind,
                "reentries": self.move.get("reentries", 0) if self.move else 0}
