"""What every strategy must beat, plus the two desks where trades are placed by hand."""
from __future__ import annotations

import hashlib

import numpy as np

from .base import BASE, DAY, DESK, Order, Strategy, atr_sma, row, rsi_wilder, sma
from .yours import S1, TRIO


class Baseline(Strategy):
    group, label, owner = BASE, "Baseline", "Nobody"


class Hold(Baseline):
    """Buys one coin once and never sells. One account per coin; the list is in config/arena.json and on the Controls page."""
    market, side, reference = "spot", "long only", True
    need = {"1d": 2}
    late = 10 ** 9                        # starts with the first run, at any hour
    defaults = {"max_margin_pct": 100}

    def __init__(self, coin="BTC", **o):
        super().__init__(**o)
        coin = coin.upper().removesuffix("USDT")
        self.id, self.name, self.short, self.universe = f"hold-{coin.lower()}", f"Buy and hold {'Bitcoin' if coin == 'BTC' else coin}", f"Hold {coin}", [coin + "USDT"]
        self.card = dict(idea=f"Buying {'Bitcoin' if coin == 'BTC' else coin} once and doing nothing. A strategy that cannot beat this has not earned its work.", signal="None.", entry="Market order as soon as the account opens.", stop="None.", manage="None.", exit="Never.", size="The whole account.", open="Nothing.", sources=[])

    def plan(self, ctx, me):
        return [] if me.pos or me.closed else [Order(self.universe[0], "enter", 1, qty=1.0, why="buy once and hold")]

    def watch(self, ctx, me):
        return [row(self.universe[0], [("Holding", "yes" if me.pos else "no", "yes", bool(me.pos))], "long", "in a trade" if me.pos else "")]


class RandomEntry(Baseline):
    id, name, short = "random", "Random entries", "Random"
    need = {"1d": 40}
    defaults = TRIO
    card = dict(idea="A coin toss with proper risk control. It shows what the exits and the sizing do without any signal.", signal="Each day, each coin has a 10% chance of a trade, long or short with equal odds.", entry="Market order right after the daily close.",
                stop="2 average ranges (14 days) from the entry.", manage="None.", exit="After 10 days, or stopped.", size="0.5% of the account at risk, with the same limits as your TRIO strategies.", open="Nothing.", sources=[],
                note="The coin toss is a fixed formula of coin and date, so it can be repeated and checked.")

    @staticmethod
    def toss(symbol, day):
        h = hashlib.sha256(f"{symbol}|{day}".encode()).digest()
        return (int.from_bytes(h[:8], "big") / 2 ** 64 < .10), (1 if h[8] & 1 else -1)

    def plan(self, ctx, me):
        out = []
        for k, s in sorted(ctx.s.items(), key=lambda x: hashlib.sha256(f"{x[0]}{ctx.now}".encode()).digest()):
            p = me.pos.get(k)
            if p:
                if ctx.now // DAY - p.t // DAY >= 10:
                    out.append(Order(k, "close", why="10 days have passed"))
                continue
            go, d = self.toss(k, ctx.now // DAY)
            if go and s.n > 16:
                out.append(Order(k, "enter", d, qty=.05, stop=float(s.C[-1] - d * 2 * atr_sma(s, 14)), why="coin toss"))
        return out

    def watch(self, ctx, me):
        return [row(k, [("Coin toss tomorrow", "hidden until the close", "10% chance", False)], "", "in a trade" if k in me.pos else "") for k in ctx.s]


class S1Old(S1):
    group, label, owner = BASE, "Baseline", "You"
    id, name, short, universe = "s1-v10", "20-day breakout, BTC and ETH", "S1 (BTC, ETH)", ["BTCUSDT", "ETHUSDT"]
    card = {**S1.card, "entry": "Market order right after the daily close.", "sources": [("Your TRIO playbook, S1-v1.0", "")], "note": "TRIO's first strategy. The 14-coin version must beat it to justify the extra coins."}


class RSI35(Baseline):
    id, name, short, every, side = "rsi35", "RSI 35 dip buying", "RSI 35", "15m", "long only"
    owner = "You"
    need = {"15m": 160}
    defaults = {**TRIO, "max_open_risk_pct": 1.5}
    card = dict(idea="The simplest dip-buying rule: buy when the RSI says oversold in a volatile coin.", signal="The 14-candle RSI on 15 minutes is below 35, and the coin moves at least 1.8% per 15-minute candle on average over 24 hours.",
                entry="Market order, at most once an hour per coin.", stop="2 average ranges (14 candles) below the entry.", manage="None.", exit="At +3R, or after 2 hours.", size="0.5% of the account at risk, at most 3 positions.", open="Nothing.",
                sources=[("Your Spot Accumulator, BENCH-RSI35", "")])

    def look(self, s):
        if len(s.c) < 120:
            return None
        pc = np.r_[s.c[0], s.c[:-1]]; tr = np.maximum(s.h - s.l, np.maximum(abs(s.h - pc), abs(s.l - pc)))
        return float(rsi_wilder(s.c, 14)[-1]), float(100 * tr[-96:].mean() / s.c[-1]), float(tr[-14:].mean())

    def plan(self, ctx, me):
        out, last = [], me.mem.setdefault("last", {})
        for k, s in ctx.s.items():
            p = me.pos.get(k)
            if p:
                if ctx.now - p.t >= 7200:
                    out.append(Order(k, "close", why="2 hours have passed"))
                continue
            x = self.look(s)
            if x and x[0] < 35 and x[1] >= 1.8 and ctx.now - last.get(k, 0) >= 3600:
                last[k] = ctx.now
                out.append(Order(k, "enter", 1, qty=.05, stop=s.price - 2 * x[2], target=s.price + 6 * x[2], why=f"RSI {x[0]:.0f}", facts={"RSI (14)": round(x[0], 1), "24-hour volatility per candle": f"{x[1]:.2f}%"}))
        return out

    def watch(self, ctx, me):
        out = []
        for k, s in ctx.s.items():
            x = self.look(s)
            if x:
                out.append(row(k, [("RSI (14, 15 minutes)", f"{x[0]:.0f}", "below 35", x[0] < 35), ("Average candle range, 24 h", f"{x[1]:.2f}%", "1.8% or more", x[1] >= 1.8)], "long", "in a trade" if k in me.pos else ""))
        return sorted(out, key=lambda r: -r["passed"])


class Desk(Strategy):
    group, every, universe, need, oco = DESK, None, "liquid", {}, False
    defaults = {"size_mode": "risk", "risk_pct": 1.0, "leverage": 10}

    def plan(self, ctx, me):
        return []


class MyDesk(Desk):
    id, name, short, owner, label = "my-desk", "Your desk", "Your desk", "You", "Yours"
    card = dict(idea="Your own trades, placed by hand, with the same fees, slippage and funding as every strategy.", signal="Your judgement.", entry="Market, limit or stop order from the Desk page.", stop="You set it.", manage="Move the stop or target, or close a part, on the Desk page.",
                exit="Stop, target or your click.", size="Risk %, margin % and leverage, or a direct share of the account.", open="Everything.", sources=[])


class ClaudeDesk(Desk):
    id, name, short, owner, label = "claude-desk", "Claude's desk", "Claude's desk", "Claude", "Claude"
    card = dict(idea="Single trades that Claude proposes in a conversation. You paste them in; the Arena checks and tracks them.", signal="Claude's reasoning, stored with the trade.", entry="Market, limit or stop order, as written in the proposal.", stop="Required.", manage="By a new proposal, or by hand.",
                exit="Stop, target, or a close instruction.", size="Risk % from the proposal, at most 2% per trade.", open="The Arena does not call an AI by itself.", sources=[])


BASELINES = [Hold, RandomEntry, S1Old, RSI35]
DESKS = [MyDesk, ClaudeDesk]
