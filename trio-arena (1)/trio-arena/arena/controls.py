"""How much each strategy may use. Every value can be changed on the Controls page; every change is logged.

size_mode
  rule     the strategy's own published or designed size (times size_mult)
  risk     lose risk_pct % of the account if the stop fills at its price:  notional = risk_pct x entry / |entry - stop|
  margin   lock margin_pct % of the account as margin per entry:           notional = margin_pct x leverage
All limits are % of the strategy's own account equity. None = no limit.
"""
from __future__ import annotations

FIELDS = {
    "on": (bool, None, None), "size_mode": (("rule", "risk", "margin"), None, None),
    "size_mult": (float, 0.05, 5), "risk_pct": (float, 0.01, 10), "margin_pct": (float, 0.1, 100),
    "leverage": (int, 1, 20), "max_coin_pct": (float, 1, 1000), "max_gross_pct": (float, 1, 2000),
    "max_margin_pct": (float, 1, 100), "max_positions": (int, 1, 500), "max_open_risk_pct": (float, 0.1, 100),
    "daily_loss_pct": (float, 0.1, 100), "max_dd_pct": (float, 1, 100), "max_slip_bp": (float, 1, 1000),
}
OPTIONAL = {"max_coin_pct", "max_positions", "max_open_risk_pct", "daily_loss_pct", "max_dd_pct"}
DEFAULTS = {"on": True, "size_mode": "rule", "size_mult": 1.0, "risk_pct": 1.0, "margin_pct": 10.0, "leverage": 5,
            "max_coin_pct": None, "max_gross_pct": 300.0, "max_margin_pct": 95.0, "max_positions": None,
            "max_open_risk_pct": None, "daily_loss_pct": None, "max_dd_pct": None, "max_slip_bp": 50.0}
SIZING = ("size_mode", "size_mult", "risk_pct", "margin_pct", "max_coin_pct", "max_gross_pct", "max_positions", "max_open_risk_pct")


def clean(changes: dict) -> dict:
    out = {}
    for k, v in changes.items():
        if k not in FIELDS:
            raise ValueError(f"unknown control: {k}")
        typ, lo, hi = FIELDS[k]
        if v in (None, "") and k in OPTIONAL:
            out[k] = None; continue
        if isinstance(typ, tuple):
            if v not in typ:
                raise ValueError(f"{k} must be one of {', '.join(typ)}")
        elif typ is bool:
            if not isinstance(v, bool):
                raise ValueError(f"{k} must be true or false")
        else:
            try:
                f = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number")
            if not (lo <= f <= hi):                 # also refuses NaN
                raise ValueError(f"{k} must be between {lo} and {hi}")
            if typ is int and f != int(f):
                raise ValueError(f"{k} must be a whole number")
            v = typ(f)
        out[k] = v
    return out


class Controls:
    def __init__(self, db, defaults: dict):
        """defaults: strategy id -> its own starting values, laid over DEFAULTS."""
        self.db = db
        self.base = {k: {**DEFAULTS, **v} for k, v in defaults.items()}
        self.user = db.get("controls", {}) or {}

    def get(self, sid) -> dict:
        return {**self.base[sid], **self.user.get(sid, {})}

    def set(self, sid, changes) -> tuple[dict, dict]:
        ch = clean(changes)
        old = self.get(sid)
        u = {**self.user.get(sid, {}), **ch}
        self.user[sid] = {k: v for k, v in u.items() if v != self.base[sid][k]}
        self.db.set("controls", self.user)
        return {k: old[k] for k in ch if old[k] != ch[k]}, {k: v for k, v in ch.items() if old[k] != v}

    def modified(self, sid) -> list:
        """Sizing controls that differ from the strategy's own values (a proven trader with any of these is 'Modified')."""
        u = self.user.get(sid, {})
        return [k for k in SIZING if k in u]
