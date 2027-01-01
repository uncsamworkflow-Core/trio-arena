# TRIO Arena

36 strategies, holdings and desks, one engine, live Binance prices, paper money. Your original TRIO is not changed: this is a new program beside it.

## Start

1. Python 3.11 or newer must be installed.
2. Windows: double-click `start_windows.bat`. Mac or Linux: run `./start_mac_linux.sh`.
3. The page opens at http://127.0.0.1:8020. The first start loads candles for one to three minutes.

No key is needed. The program only reads public market data and cannot send an order.

| Command (after the first start) | What it does |
| --- | --- |
| `python -m arena` | live prices |
| `python -m arena demo` | the same program with invented prices, for looking around (about two minutes to prepare) |
| `python -m arena check` | recalculates every stored number and reports |

Leave it running. Daily strategies decide at 00:00 UTC. If the computer was off, they still act up to 12 hours later, at the price of that moment, and the trade shows it. Hourly signals wait 20 minutes, 15-minute signals 4 minutes. Older ones are listed as missed. Stops, targets and resting orders that were reached while the program was off are worked out from 1-minute candles and marked as estimates.

To update from an earlier version, see `docs/CHANGES.md`.

## Pages

| Page | What you see |
| --- | --- |
| Competition | every account side by side, net of all costs, with a verdict on how much the record proves |
| Strategies | rules from signal to exit, what is being checked right now, positions, orders, trades |
| Signals | how far price went for and against the trades, and how much the exits kept |
| Trades | every position, order and finished trade; open one to see it step by step |
| Events | everything that happened, with every stored value |
| Desk | your own trades, and trades that Claude proposes |
| Controls | margin %, risk %, leverage and limits for each strategy |
| Checks | the separate recalculation, and the state of the data |

## Files

`arena/engine.py` orders and fills. `arena/money.py` the ledger. `arena/audit.py` the second calculation. `arena/live.py` Binance. `arena/strategies/` one class per strategy. `var/arena.db` your records (copy this file to back them up). `config/arena.json` port and paper account size.

`docs/PLAN.md` explains how it is built, `docs/FACTS.md` lists every number and its source.

## Tests

`pip install -r requirements-tests.txt`, then `python -m pytest -q tests` (about ten minutes).
