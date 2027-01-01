# How the Arena is built

## The idea
Every strategy gets its own account, the same start amount and the same costs. The only difference between two accounts is the decision making.

## What changed from TRIO

| TRIO | Arena |
| --- | --- |
| several paper engines with their own cost rules | one engine, one ledger for everything |
| fees on, slippage and funding only in parts | fees, slippage, funding and liquidation on every trade |
| results stored as totals | every step stored as an event; totals are always calculated from the events |
| records can be edited without a trace | each event carries the hash of the one before it |
| futures stream address that Binance switched off on 23 April 2026 | the current `/market` address |
| rules spread over playbooks and code | one class per strategy, with its card, its checks and its test |

## Path of a trade
1. A candle closes. The runner loads it and asks each strategy that is due.
2. The strategy sees closed candles only and returns orders. It never sees the account's money, only shares of it.
3. The engine sizes the order by the rule or by your controls, then applies the limits. Each cut is written on the trade.
4. A market order walks through the live order book. A resting order waits until price reaches it.
5. Fees are taken at every fill, funding at every settlement, liquidation is watched on the mark price.
6. The exit closes the trade and writes its net result, in % of the account and in R.

## Order of work inside one price update
Stops first, then targets, then new entries, then added units. When one candle reaches both a stop and a target, the stop counts.

## How each strategy was checked
Each has its own test in `tests/test_strategies.py`. The test calculates the rule a second time with different code and compares it with what the engine did: levels, stops, sizes, exits. Money Flow is compared with your own simulator. Nothing in these tests judges whether a trader's system earns money.

## Added in 1.1
Three Engines, its dip engine alone, and a random-entry control (`arena/strategies/engines.py`, unchanged from the file that came with the brief). They need up to 10,000 hourly candles per coin, so the candle store keeps 11,000 in memory and 450 days on disk, and a history that is too short after a restart is loaded again once. `tests/test_engines.py` computes all their rules a second time.

## What was left out, and why
- Liquidation-cascade fade: its thresholds need liquidation history that is not available.
- Order-flow models (Fabio, Pulcini, Deep-V): they need tick data and stay in your Spot Accumulator.
- Traders who decide by judgement (Druckenmiller, Hayes and others): code cannot copy that. Use Claude's desk.
- Same-price hedges, SITE OMEGA+, Super Intelligente, Pantheon, Apex, the old spot harvest: faults or no edge, as reported to you before.
