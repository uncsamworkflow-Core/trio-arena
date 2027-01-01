# Version 1.2 (1 January 2027)

Joins two versions that were both called 1.1: the one with the fixes from the first live run, and the one with Three Engines (28 December 2026).

## To update (from 1.0 or either 1.1)
1. Stop the Arena.
2. Unzip over the old folder and accept "replace". Your records (`var` folder) are not in the zip and stay as they are.
3. Start it as before. The first start takes a few minutes longer: Three Engines needs about 10,000 hourly candles for each of 30 coins.

## New
- **Highest and lowest price of every entry**, with the time, in price, in % and in R. On the trade page for each entry, in the lists for each trade, and as a file (`entries.csv`).
- **Signals page**: signal strength (best moves / worst moves) beside risk control (how much of the best move the exits kept).
- **Coins to hold**: BTC, ETH, SOL, BNB and XRP to start with. Add or hide coins on the Controls page, or in `config/arena.json` (`hold_coins`).
- **vs Hold BTC** now compares over the same days, so an account that opens later is not judged on days before it existed.
- From the 28 December version, rules unchanged: **Three Engines**, **Dip in an uptrend**, **Random entry in an uptrend**; a stricter verdict (the range is widened for the number of strategies); elimination limits set before the start. An elimination is now final in the engine too.

## Limits of the highs and lows
- Trades opened before this version: only the high and low of the whole trade are known, without times.
- After a gap in the data, highs and lows come from 1-minute candles. A candle that began before the entry counts with its close only.
- They are market prices. The fill itself can be worse because of slippage.

# Version 1.1 (1 January 2027)

## Faults of 1.0 that are fixed
| Fault | Effect in 1.0 | Now |
| --- | --- | --- |
| At each restart one account value was written before prices had arrived | false points in the curves, so "Max fall" could be wrong | nothing is written until every open position has a price; the old false points are removed once, at the first start of 1.1 |
| Prices and decisions carried two different clocks | two fills stamped 1 and 9 seconds too early; the time-order check failed | a fill is never stamped before the previous one; if the price was older, its own time is stored as `price_time` |
| Binance's stock tokens were treated as coins | Layered bought SOXSB, a 3x fund on semiconductor shares | stock tokens are left out of the coin lists (`config/stock_tokens.json` plus two signs in Binance's own data) |
| The web socket closed itself when an answer to its own ping was late | short gaps of 5 to 42 seconds | own pings are off (Binance sends its own); the line is renewed after 15 seconds without data |
| Heavy arithmetic ran while the engine was locked | stops of other accounts could wait a few seconds | it runs before the lock |
| An hourly market entry did not shrink when price had run since the signal | planned risk of 1.0% became about 1.2% (Shock, Kotegawa, Minervini) | the size shrinks, so that the planned risk stays the same |

No signal, stop or exit rule of any strategy was changed.

## New
- Competition: "Download report for analysis" gives one zip with trades, events, curves, controls, checks and the log.
- `var/arena.log` keeps the program's messages.
- Checks: price delay, and the reason for the last failed request.
- Strategies without a trade are not ranked and say "No trade yet".
- Pages print completely.
