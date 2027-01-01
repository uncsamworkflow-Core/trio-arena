"""The market as the engine sees it. LiveMarket (live.py) and ReplayMarket (replay.py) fill in the blanks."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal as D

from .money import d, walk_book

STABLE = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "EURI", "AEUR", "USDE", "PYUSD", "USD1", "XUSD", "BFUSD", "RLUSD",
          "USDS", "GBP", "TRY", "BRL", "U", "RWUSD", "USDG", "GHO", "FRAX", "LUSD", "USTC", "PAXG", "XAUT", "WBTC", "WBETH", "BNSOL", "USDF"}
_f = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "stock_tokens.json")
STOCKS = set(json.load(open(_f, encoding="utf-8"))["binance"]) if os.path.exists(_f) else set()
FEES = {"perp": {"taker": D("0.0005"), "maker": D("0.0002")}, "spot": {"taker": D("0.001"), "maker": D("0.001")}}


@dataclass
class Rules:
    """Exchange limits of one symbol."""
    tick: D = D("0.0001")
    step: D = D("0.001")
    min_qty: D = D("0.001")
    min_notional: D = D(5)
    mmr: D = D("0.025")         # maintenance margin rate


@dataclass
class Exec:
    price: D
    mid: D
    source: str                 # order book | estimate | limit
    levels: int = 0
    spread_bp: float | None = None


def estimate_bp(quote_volume_24h) -> float:
    """Assumed distance from mid when no live order book is available (replays, offline catch-up, a failed request)."""
    v = quote_volume_24h or 0
    return 1.5 if v >= 5e8 else 4.0 if v >= 5e7 else 10.0 if v >= 5e6 else 25.0


def from_book(book, buy: bool, qty) -> Exec | None:
    bids, asks = book.get("bids") or [], book.get("asks") or []
    if not bids or not asks:
        return None
    bb, ba = d(bids[0][0]), d(asks[0][0])
    if ba <= bb:
        return None
    mid = (bb + ba) / 2
    px, done, used = walk_book(asks if buy else bids, qty)
    if px is None or done < d(qty):
        return None
    return Exec(px, mid, "order book", used, float((ba - bb) / mid * 10000))


class Market:
    """universe(name, market) -> [symbols]; bars(market, symbol, tf) -> Bars; rules(market, symbol) -> Rules;
    volume(market, symbol) -> 24h quote volume; book(market, symbol, limit) -> {bids, asks} or None"""

    def book(self, market, symbol, limit=100):
        return None

    def volume(self, market, symbol):
        return 0.0

    def rules(self, market, symbol) -> Rules:
        return Rules()

    def estimate(self, market, symbol, buy, base) -> Exec:
        base = d(base)
        bp = estimate_bp(self.volume(market, symbol))
        return Exec(base * (1 + (1 if buy else -1) * d(bp) / 10000), base, "estimate", 0, None)

    def execute(self, market, symbol, buy, qty, base, live) -> Exec:
        """A market order now. Live: walk the real order book. Otherwise: base price +/- the assumed slippage."""
        if live:
            for limit in (100, 1000):
                b = self.book(market, symbol, limit)
                x = from_book(b, buy, qty) if b else None
                if x:
                    return x
        return self.estimate(market, symbol, buy, base)
