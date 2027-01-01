"""
strategy.py - the trading rules as pure functions (no network, no files).

Kept separate so the live engine, the tests and the backtest share ONE
implementation.

Entry  : multi-timeframe price movement. Each entry timeframe has its OWN
         threshold (entry.timeframes[i] pairs with entry.enter_above_pct[i]);
         every timeframe's change must be above its threshold:
             rolling mode : price now vs price one window ago
             candle mode  : price now vs the open of the CURRENT candle
Exit   : momentum reversal - same form: every exit timeframe's change is
         below MINUS its own exit_below_pct, after a minimum hold.
         Protection: a hard stop-loss on the position PnL, replaced by a tiered
         trailing stop once the peak gain reaches the first trail tier. The
         distance from the peak is the one of the HIGHEST tier reached
         (e.g. starts [10,20,30,40] / distances [5,10,15,20]).
Monitoring is virtual (no coins are bought to watch a market); only the
trade lot is ever bought and an exit sells exactly that position.
Re-entry after an exit: a cooldown of "lowest_tf" (one window of the fastest
entry timeframe), "next_month", a number of hours, or 0 (at once).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple, Union

MINUTE_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000

# Rolling window length per timeframe. 1M is 30 days, 1w 7 days.
WINDOWS_MS = {
    "5m": 5 * MINUTE_MS, "15m": 15 * MINUTE_MS, "30m": 30 * MINUTE_MS,
    "1h": HOUR_MS, "2h": 2 * HOUR_MS, "4h": 4 * HOUR_MS, "6h": 6 * HOUR_MS,
    "8h": 8 * HOUR_MS, "12h": 12 * HOUR_MS, "1d": DAY_MS, "3d": 3 * DAY_MS,
    "1w": 7 * DAY_MS, "1M": 30 * DAY_MS,
}
WEEK_OFFSET_MS = 4 * DAY_MS          # epoch was a Thursday; weeks open on Monday
TF_ORDER = list(WINDOWS_MS)          # fastest -> slowest


# ----------------------------------------------------------------------------
#  Calendar
# ----------------------------------------------------------------------------
def month_start_ms(ms: int) -> int:
    """00:00 UTC on the 1st of the month containing `ms`."""
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return int(datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp() * 1000)


def next_month_start_ms(ms: int) -> int:
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)


def month_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m")


def sort_timeframes(tfs: Sequence[str]) -> List[str]:
    return sorted(tfs, key=TF_ORDER.index)


def period_start_ms(tf: str, ms: int) -> int:
    """Open time of the candle of timeframe `tf` that contains `ms` (UTC,
    aligned like Binance: days at 00:00, weeks on Monday, months on the 1st)."""
    if tf == "1M":
        return month_start_ms(ms)
    if tf == "1w":
        return (ms - WEEK_OFFSET_MS) // WINDOWS_MS["1w"] * WINDOWS_MS["1w"] + WEEK_OFFSET_MS
    w = WINDOWS_MS[tf]
    return ms // w * w


def reference_time(tf: str, now: int, mode: str) -> int:
    """The moment whose price a timeframe's change is measured against."""
    return period_start_ms(tf, now) if mode == "candle" else now - WINDOWS_MS[tf]


def lookback_ms(tf: str, mode: str) -> int:
    """How much price history this timeframe needs (worst case)."""
    if mode == "candle" and tf == "1M":
        return 31 * DAY_MS
    return WINDOWS_MS[tf]


# ----------------------------------------------------------------------------
#  Signals
# ----------------------------------------------------------------------------
def change(price, reference):
    """0.02 = +2 %. None without usable prices."""
    if not price or not reference or reference <= 0 or price <= 0:
        return None
    return price / reference - 1


Thresholds = Union[float, Dict[str, float]]


def _level(th: Thresholds, tf: str) -> float:
    return th[tf] if isinstance(th, dict) else th


def per_timeframe(tfs: Sequence[str], values, name: str = "value") -> Dict[str, float]:
    """Pair a threshold list with its timeframe list, IN CONFIG ORDER, as
    fractions: (["1d", "1w"], [10, 0.5]) -> {"1d": 0.10, "1w": 0.005}.
    A single number applies to every timeframe."""
    if isinstance(values, (list, tuple)):
        if len(values) != len(tfs):
            raise ValueError(f"{name} has {len(values)} value(s) for {len(tfs)} "
                             f"timeframe(s) {list(tfs)} - give one per timeframe")
        vals = [float(v) for v in values]
    else:
        vals = [float(values)] * len(tfs)
    if any(v < 0 for v in vals):
        raise ValueError(f"{name} values must be >= 0")
    return {tf: v / 100 for tf, v in zip(tfs, vals)}


def aligned(changes: Dict[str, Optional[float]], tfs: Sequence[str],
            above: Thresholds) -> bool:
    """Entry: every timeframe's change is known and above its threshold."""
    return all(changes.get(tf) is not None and changes[tf] > _level(above, tf) for tf in tfs)


def momentum_down(changes: Dict[str, Optional[float]], tfs: Sequence[str],
                  below: Thresholds) -> bool:
    """Exit: every exit timeframe's change is known and below MINUS its threshold."""
    return all(changes.get(tf) is not None and changes[tf] < -_level(below, tf) for tf in tfs)


# ----------------------------------------------------------------------------
#  Tiered trailing stop
# ----------------------------------------------------------------------------
TrailTiers = List[Tuple[object, object]]      # [(start, distance)] as fractions, ascending


def trail_tiers(starts, distances, cast=float) -> TrailTiers:
    """[10, 20, 30, 40] + [5, 10, 15, 20] (percent) ->
    [(0.10, 0.05), (0.20, 0.10), ...]. None = no trailing stop. A single number
    is one tier; a single distance with several starts applies to every tier."""
    if starts is None:
        return []
    starts_l = list(starts) if isinstance(starts, (list, tuple)) else [starts]
    if isinstance(distances, (list, tuple)):
        dist_l = list(distances)
    else:
        dist_l = [distances] * len(starts_l)
    if not starts_l:
        return []
    if len(dist_l) != len(starts_l):
        raise ValueError(f"trail_start_pct has {len(starts_l)} tier(s) but "
                         f"trail_distance_pct has {len(dist_l)} - give one distance per tier")
    tiers = [(cast(str(a)) / 100, cast(str(d)) / 100) for a, d in zip(starts_l, dist_l)]
    if any(a <= 0 or d <= 0 for a, d in tiers):
        raise ValueError("trail_start_pct and trail_distance_pct values must be above 0")
    if any(tiers[i][0] >= tiers[i + 1][0] for i in range(len(tiers) - 1)):
        raise ValueError("trail_start_pct tiers must be in increasing order")
    return tiers


def trail_distance(peak, tiers: TrailTiers):
    """Distance of the highest tier the peak has reached (None below the first)."""
    dist = None
    for start, d in tiers:
        if peak >= start:
            dist = d
    return dist


def trail_tier_index(peak, tiers: TrailTiers) -> int:
    """1-based number of the highest tier reached, 0 = none."""
    return sum(1 for start, _ in tiers if peak >= start)


def strength(changes: Dict[str, Optional[float]], tfs: Sequence[str]) -> float:
    """Sum of the changes over the timeframes: the strongest mover ranks first.
    e.g. 1d +12% + 1w +20% = +32%."""
    return sum(float(changes[tf]) for tf in tfs if changes.get(tf) is not None)


REENTRY_WORDS = ("lowest_tf", "next_month")


def reentry_blocked_until(exit_ms: int, rule: Union[str, float, int, None],
                          lowest_tf_ms: int = HOUR_MS) -> int:
    """When a coin that exited at `exit_ms` may be upgraded again.
    "lowest_tf" -> one window of the fastest entry timeframe (1h -> 1 hour);
    "next_month" -> start of the following month; a number -> hours."""
    if rule is None:
        return 0
    if isinstance(rule, str):
        word = rule.strip().lower()
        if word == "lowest_tf":
            return exit_ms + lowest_tf_ms
        if word == "next_month":
            return next_month_start_ms(exit_ms)
        rule = float(rule)
    return exit_ms + int(float(rule) * HOUR_MS)


# ----------------------------------------------------------------------------
#  Exit decision
# ----------------------------------------------------------------------------
@dataclass
class ExitCheck:
    action: str                 # HOLD, TRAIL, SL, MOMENTUM, TIME
    gain: object                # current gain vs entry (0.12 = +12 %)
    peak: object                # best gain seen, including now
    armed: bool                 # trailing is active (stop-loss replaced)
    stop: object                # active stop level as a gain, None if none
    tier: int = 0               # trailing tier in force (1-based), 0 = none


def check_exit(gain, peak, armed, tiers: TrailTiers, stop_loss=None,
               age_hours: float = 0.0, max_hold_hours: Optional[float] = None,
               momentum: bool = False, min_hold_hours: float = 0.0,
               signal: Optional[str] = None) -> ExitCheck:
    """All values are fractions (0.10 = 10 %); Decimal or float. Pure: the
    caller stores peak/armed. tiers [] = no trailing stop.
    Once the peak reaches the first tier the hard stop-loss is replaced by
    the trailing stop: peak minus the distance of the HIGHEST tier reached.
    (A higher tier with a wider distance may sit below the previous stop -
    that is the configured behaviour.)
    Priority: stop (trailing or stop-loss) > signal (thesis / fade / momentum /
    rank / stall, after the minimum hold) > time."""
    peak = max(peak, gain)
    armed = bool(tiers) and (armed or peak >= tiers[0][0])
    dist = trail_distance(peak, tiers) if armed else None
    if armed and dist is None:           # armed under other (edited) tiers: use the first
        dist = tiers[0][1]
    tier = max(1, trail_tier_index(peak, tiers)) if armed else 0
    if armed:
        stop = peak - dist
        if gain <= stop:
            return ExitCheck("TRAIL", gain, peak, True, stop, tier)
    else:
        stop = -stop_loss if stop_loss is not None else None
        if stop is not None and gain <= stop:
            return ExitCheck("SL", gain, peak, False, stop)
    if signal and age_hours >= min_hold_hours:          # THESIS / FADE / MOMENTUM / ...
        return ExitCheck(signal, gain, peak, armed, stop, tier)
    if momentum and age_hours >= min_hold_hours:
        return ExitCheck("MOMENTUM", gain, peak, armed, stop, tier)
    if max_hold_hours is not None and not armed and age_hours >= max_hold_hours:
        return ExitCheck("TIME", gain, peak, armed, stop, tier)
    return ExitCheck("HOLD", gain, peak, armed, stop, tier)


# ============================================================================
#  v9: the LAYERED TRAP (entry) and the trap-release signals (exit)
# ============================================================================
LAYERS = ("CONTEXT", "MOMENTUM", "ACCELERATION", "TIMING", "QUALITY", "RANK")
HOUR_F = float(HOUR_MS)


def _pct_map(raw, name: str, allow_negative: bool = True) -> Dict[str, float]:
    """{"1d": 5, "4h": 2} (percent) -> {"1d": 0.05, "4h": 0.02}, validated."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be an object like {{\"1d\": 5, \"4h\": 2}}")
    out = {}
    for tf, v in raw.items():
        if tf not in WINDOWS_MS:
            raise ValueError(f"{name}: unknown timeframe {tf!r} (use {', '.join(WINDOWS_MS)})")
        v = float(v)
        if v < 0 and not allow_negative:
            raise ValueError(f"{name}: {tf} must be >= 0")
        out[tf] = v / 100
    return out


def _on(block) -> bool:
    """A layer / signal is on when its block exists and isn't "enabled": false.
    An omitted block is OFF."""
    return isinstance(block, dict) and bool(block) and bool(block.get("enabled", True))


@dataclass
class EntrySpec:
    context: Dict[str, float]                   # tf -> change must be ABOVE
    momentum: Dict[str, float]                  # tf -> change must be ABOVE
    accel: Optional[Tuple[str, str, float]]     # (fast tf, slow tf, min ratio of paces)
    timing_min: Dict[str, float]                # tf -> change must be ABOVE
    timing_max: Dict[str, float]                # tf -> change must be BELOW
    quality: Optional[Tuple[str, float]]        # (window tf, min efficiency 0..1)
    rank_tfs: List[str]                         # [] = rank layer off
    rank_top_n: Optional[int]
    rank_min_vs_median: Optional[float]         # fraction

    @property
    def strength_tfs(self) -> List[str]:
        """Timeframes whose summed change is a coin's 'strength' (ranking, fade)."""
        return sort_timeframes(list(self.momentum))

    def timeframes(self) -> List[str]:
        tfs = set(self.context) | set(self.momentum) | set(self.timing_min) | \
            set(self.timing_max) | set(self.rank_tfs)
        if self.accel:
            tfs |= {self.accel[0], self.accel[1]}
        if self.quality:
            tfs.add(self.quality[0])
        return sort_timeframes(list(tfs))

    def enabled(self) -> List[str]:
        on = []
        if self.context:
            on.append("CONTEXT")
        on.append("MOMENTUM")
        if self.accel:
            on.append("ACCELERATION")
        if self.timing_min or self.timing_max:
            on.append("TIMING")
        if self.quality:
            on.append("QUALITY")
        if self.rank_tfs:
            on.append("RANK")
        return on


def parse_entry(en: Dict) -> EntrySpec:
    """The `entry` block of config.json. A v8 entry (timeframes +
    enter_above_pct) becomes the momentum layer alone."""
    if "timeframes" in en and "momentum" not in en:                   # v8 format
        tfs = list(en["timeframes"])
        lv = per_timeframe(tfs, en.get("enter_above_pct", 0), "entry.enter_above_pct")
        return EntrySpec({}, lv, None, {}, {}, None, [], None, None)
    mom = en.get("momentum") or {}
    if not _on(mom) or not mom.get("min_pct"):
        raise ValueError("entry.momentum must be enabled with at least one timeframe "
                         "(it is the core of the trap)")
    ctx = en.get("context") or {}
    acc = en.get("acceleration") or {}
    tim = en.get("timing") or {}
    qua = en.get("quality") or {}
    rnk = en.get("rank") or {}
    momentum = _pct_map(mom.get("min_pct"), "entry.momentum.min_pct")
    accel = None
    if _on(acc):
        fast, slow = acc.get("fast", "4h"), acc.get("slow", "1d")
        if fast not in WINDOWS_MS or slow not in WINDOWS_MS or WINDOWS_MS[fast] >= WINDOWS_MS[slow]:
            raise ValueError("entry.acceleration: fast must be a shorter timeframe than slow")
        accel = (fast, slow, float(acc.get("min_ratio", 1.0)))
    quality = None
    if _on(qua):
        window = qua.get("window", "1d")
        if window not in WINDOWS_MS or WINDOWS_MS[window] < HOUR_MS:
            raise ValueError("entry.quality.window must be 1h or longer")
        eff = float(qua.get("min_efficiency", 0.3))
        if not 0 <= eff <= 1:
            raise ValueError("entry.quality.min_efficiency must be between 0 and 1")
        quality = (window, eff)
    rank_tfs, top_n, vs_median = [], None, None
    if _on(rnk):
        rank_tfs = sort_timeframes(list(rnk.get("timeframes") or momentum))
        bad = [tf for tf in rank_tfs if tf not in WINDOWS_MS]
        if bad:
            raise ValueError(f"entry.rank.timeframes: unknown {bad}")
        top_n = int(rnk["top_n"]) if rnk.get("top_n") else None
        vs_median = (float(rnk["min_vs_median_pct"]) / 100
                     if rnk.get("min_vs_median_pct") is not None else None)
        if top_n is None and vs_median is None:
            raise ValueError("entry.rank needs top_n and/or min_vs_median_pct")
    return EntrySpec(
        context=_pct_map(ctx.get("min_pct"), "entry.context.min_pct") if _on(ctx) else {},
        momentum=momentum, accel=accel,
        timing_min=_pct_map(tim.get("min_pct"), "entry.timing.min_pct") if _on(tim) else {},
        timing_max=_pct_map(tim.get("max_pct"), "entry.timing.max_pct") if _on(tim) else {},
        quality=quality, rank_tfs=rank_tfs, rank_top_n=top_n, rank_min_vs_median=vs_median)


def pace(change: float, tf: str) -> float:
    """% per hour of a rolling change (0.04 over 4h -> 0.01/h)."""
    return change / (WINDOWS_MS[tf] / HOUR_F)


def efficiency(path: Sequence[Optional[float]]) -> Optional[float]:
    """Net move / total distance travelled, signed: +1 = a perfectly steady
    climb, ~0 = chop, -1 = a steady fall. None without a full path."""
    if len(path) < 3 or any(p is None or p <= 0 for p in path):
        return None
    travelled = sum(abs(path[i] - path[i - 1]) for i in range(1, len(path)))
    if travelled <= 0:
        return 0.0
    return (path[-1] - path[0]) / travelled


def relative_strength(changes: Dict[str, Optional[float]], medians: Dict[str, float],
                      tfs: Sequence[str]) -> Optional[float]:
    """Sum over `tfs` of (coin change - median change of all watched coins)."""
    if any(changes.get(tf) is None or tf not in medians for tf in tfs):
        return None
    return sum(changes[tf] - medians[tf] for tf in tfs)


@dataclass
class TrapResult:
    ok: bool
    passed: int                 # layers passed, in order
    total: int                  # layers enabled
    blocked_by: Optional[str]   # first layer that failed (None when ok)
    note: str = ""


def trap(spec: EntrySpec, changes: Dict[str, Optional[float]], eff: Optional[float] = None,
         rs: Optional[float] = None, rank_pos: Optional[int] = None) -> TrapResult:
    """Walk the layers in order; stop at the first one that fails."""
    order = spec.enabled()
    total = len(order)
    need = spec.timeframes()
    if any(changes.get(tf) is None for tf in need if tf not in spec.rank_tfs or tf in spec.momentum):
        return TrapResult(False, 0, total, "NO_HISTORY", "price memory not ready")
    passed = 0

    def fail(layer: str, note: str) -> TrapResult:
        return TrapResult(False, passed, total, layer, note)

    for layer in order:
        if layer == "CONTEXT":
            bad = [tf for tf, lv in spec.context.items() if not changes[tf] > lv]
            if bad:
                return fail(layer, f"{bad[0]} {changes[bad[0]] * 100:+.2f}% not above "
                                   f"{spec.context[bad[0]] * 100:+g}%")
        elif layer == "MOMENTUM":
            bad = [tf for tf, lv in spec.momentum.items() if not changes[tf] > lv]
            if bad:
                return fail(layer, f"{bad[0]} {changes[bad[0]] * 100:+.2f}% not above "
                                   f"{spec.momentum[bad[0]] * 100:+g}%")
        elif layer == "ACCELERATION":
            fast, slow, ratio = spec.accel
            pf, ps = pace(changes[fast], fast), pace(changes[slow], slow)
            if not (pf > 0 and pf >= ratio * ps):
                return fail(layer, f"{fast} {pf * 100:+.3f}%/h vs {slow} {ps * 100:+.3f}%/h")
        elif layer == "TIMING":
            low = [tf for tf, lv in spec.timing_min.items() if not changes[tf] > lv]
            if low:
                return fail(layer, f"{low[0]} {changes[low[0]] * 100:+.2f}% not above "
                                   f"{spec.timing_min[low[0]] * 100:+g}%")
            high = [tf for tf, lv in spec.timing_max.items() if not changes[tf] < lv]
            if high:
                return fail(layer, f"{high[0]} {changes[high[0]] * 100:+.2f}% spiked above "
                                   f"{spec.timing_max[high[0]] * 100:+g}%")
        elif layer == "QUALITY":
            if eff is None or eff < spec.quality[1]:
                return fail(layer, f"efficiency {eff if eff is not None else float('nan'):.2f} "
                                   f"< {spec.quality[1]:g}")
        elif layer == "RANK":
            if rs is None or rank_pos is None:
                return fail(layer, "no rank yet")
            if spec.rank_top_n is not None and rank_pos > spec.rank_top_n:
                return fail(layer, f"rank #{rank_pos} (top {spec.rank_top_n} needed)")
            if spec.rank_min_vs_median is not None and not rs > spec.rank_min_vs_median:
                return fail(layer, f"{rs * 100:+.2f}% vs the market median")
        passed += 1
    return TrapResult(True, passed, total, None, "all layers passed")


# ----------------------------------------------------------------------------
#  Exit signals: the trap releases
# ----------------------------------------------------------------------------
@dataclass
class ExitSpec:
    tiers: TrailTiers
    stop_loss: Optional[float]
    max_hold_h: Optional[float]
    min_hold_h: float
    momentum_below: Dict[str, float]            # tf -> change below MINUS this
    momentum_min_count: int
    thesis: Dict[str, float]                    # tf -> exit when change drops BELOW this
    thesis_mode: str                            # any | all
    fade_keep: Optional[float]                  # 0.4 = exit below 40 % of peak strength
    stall_hours: Optional[float]
    stall_max_gain: Optional[float]
    rank_exit_below: Optional[int]

    def timeframes(self) -> List[str]:
        return sort_timeframes(list(set(self.momentum_below) | set(self.thesis)))


def parse_exits(ex: Dict, cast=float) -> ExitSpec:
    """The `exits` block. v8 keys (exit_timeframes + exit_below_pct) become the
    momentum signal with all timeframes required."""
    mom = ex.get("momentum")
    if mom is None and "exit_timeframes" in ex:                       # v8 format
        tfs = list(ex["exit_timeframes"])
        below = per_timeframe(tfs, ex.get("exit_below_pct", 0), "exits.exit_below_pct")
        count = len(below)
    elif _on(mom):
        below = _pct_map(mom.get("below_pct"), "exits.momentum.below_pct", allow_negative=True)
        if not below:
            raise ValueError("exits.momentum.below_pct needs at least one timeframe")
        count = int(mom.get("min_count") or len(below))
        if not 1 <= count <= len(below):
            raise ValueError("exits.momentum.min_count must be between 1 and the number of "
                             "timeframes")
    else:
        below, count = {}, 0
    th = ex.get("thesis") or {}
    thesis = _pct_map(th.get("min_pct"), "exits.thesis.min_pct") if _on(th) else {}
    mode = str(th.get("mode", "any")).lower()
    if mode not in ("any", "all"):
        raise ValueError("exits.thesis.mode must be any or all")
    fd = ex.get("fade") or {}
    fade = None
    if _on(fd):
        fade = float(fd.get("keep_pct_of_peak", 40)) / 100
        if not 0 < fade < 1:
            raise ValueError("exits.fade.keep_pct_of_peak must be between 0 and 100")
    st = ex.get("stall") or {}
    stall_h = float(st.get("hours", 24)) if _on(st) else None
    stall_gain = float(st.get("max_gain_pct", 3)) / 100 if _on(st) else None
    rk = ex.get("rank") or {}
    rank_below = int(rk.get("exit_below_top", 60)) if _on(rk) else None
    sl = ex.get("stop_loss_pct")
    return ExitSpec(
        tiers=trail_tiers(ex.get("trail_start_pct"), ex.get("trail_distance_pct"), cast),
        stop_loss=(cast(str(sl)) / 100) if sl is not None else None,
        max_hold_h=float(ex["max_hold_hours"]) if ex.get("max_hold_hours") is not None else None,
        min_hold_h=float(ex.get("min_hold_minutes") or 0) / 60,
        momentum_below=below, momentum_min_count=count, thesis=thesis, thesis_mode=mode,
        fade_keep=fade, stall_hours=stall_h, stall_max_gain=stall_gain,
        rank_exit_below=rank_below)


SIGNAL_ORDER = ("THESIS", "FADE", "MOMENTUM", "RANK", "STALL")


def exit_signal(spec: ExitSpec, changes: Dict[str, Optional[float]],
                strength_now: Optional[float], peak_strength: Optional[float],
                rank_pos: Optional[int], hours_since_peak: float,
                gain: float) -> Tuple[Optional[str], str]:
    """The first trap-release signal that fires, in SIGNAL_ORDER, with a note.
    (Price stops and the time stop are handled by check_exit.)"""
    if spec.thesis:
        broken = [tf for tf, lv in spec.thesis.items()
                  if changes.get(tf) is not None and changes[tf] < lv]
        known = [tf for tf in spec.thesis if changes.get(tf) is not None]
        fired = broken if spec.thesis_mode == "any" else \
            (broken if known and len(broken) == len(spec.thesis) else [])
        if fired:
            tf = fired[0]
            return "THESIS", (f"thesis broken: {tf} {changes[tf] * 100:+.2f}% < "
                              f"{spec.thesis[tf] * 100:+g}%")
    if (spec.fade_keep is not None and strength_now is not None and peak_strength
            and peak_strength > 0 and strength_now < spec.fade_keep * peak_strength):
        return "FADE", (f"momentum faded: strength {strength_now * 100:+.2f}% < "
                        f"{spec.fade_keep * 100:g}% of its peak {peak_strength * 100:+.2f}%")
    if spec.momentum_below:
        down = [tf for tf, lv in spec.momentum_below.items()
                if changes.get(tf) is not None and changes[tf] < -lv]
        if len(down) >= spec.momentum_min_count:
            return "MOMENTUM", (f"momentum reversed on {len(down)}/{len(spec.momentum_below)} "
                                f"timeframes ({', '.join(down)})")
    if spec.rank_exit_below is not None and rank_pos is not None \
            and rank_pos > spec.rank_exit_below:
        return "RANK", f"fell to rank #{rank_pos} (exit below top {spec.rank_exit_below})"
    if (spec.stall_hours is not None and hours_since_peak >= spec.stall_hours
            and gain < spec.stall_max_gain):
        return "STALL", (f"no new high for {hours_since_peak:.1f}h at {gain * 100:+.2f}% "
                         f"(< +{spec.stall_max_gain * 100:g}%)")
    return None, ""
