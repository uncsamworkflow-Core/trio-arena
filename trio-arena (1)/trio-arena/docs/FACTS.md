# Every number and where it comes from

Checked in December 2026.

## Costs and market rules

| Number | Value | Source |
| --- | --- | --- |
| USD-M futures fee, regular tier | 0.05% taker, 0.02% maker | [Binance fee page](https://www.binance.com/en/support/faq/360033544231) |
| Spot fee, regular tier | 0.10% taker and maker | Binance fee schedule |
| Futures market stream | `wss://fstream.binance.com/market` | Binance USD-M WebSocket documentation; the old `/ws` and `/stream` addresses ended on 23 April 2026 |
| Spot market stream | `wss://data-stream.binance.vision` | Binance spot WebSocket documentation |
| Funding rate and time | read live, settled by Binance's own time and mark price | mark price stream, `/fapi/v1/fundingRate` |
| Tick, quantity step, minimum order | read live per coin | `exchangeInfo` |
| Maintenance margin rate | the rate listed in `exchangeInfo` (2.5% if none) | the first tier of large coins is lower, so liquidation comes slightly too early here, never too late |
| Liquidation price | (margin - side x qty x entry) / (qty x rate - side x qty) | Binance's isolated-margin formula, first tier |

## Assumptions of the Arena (choices, not facts)

| Choice | Value |
| --- | --- |
| Slippage when no live book is available (program off, demo) | 1.5 bp above 500 million USDT of 24 h volume, 4 bp above 50 million, 10 bp above 5 million, else 25 bp |
| Limit orders | fill only when price trades through them |
| Leverage | lowered until liquidation is at least 1.5 times as far away as the stop; 1x without a stop (Three-speed trend: 2x) |
| Entry after price has run (Shock, Kotegawa, Minervini) | the size shrinks so that the planned risk stays the same |
| Verdict | needs 30 closed trades and 60 days; the range is widened for the number of strategies (Bonferroni) |
| Elimination | Three Engines at -20% from its peak, Dip in an uptrend at -25%, or after 200 trades below zero or below its control; set on 28 December 2026 |
| Signal strength | average best move / average worst move between entry and exit. Random trades on 10 coins, June 2018 to December 2026: 1.50 and 1.39 in the two halves (1,606 trades) |
| 95% range | Student's t on the results per trade |

## Your rule files, copied unchanged

| File | SHA-256 (first 16) |
| --- | --- |
| signals.py | e3d8c19a2fbd3e33 |
| flowta.py | ac13cb0e944a292f |
| rotation.py | d4e086536f6bf769 |
| ta.py | cc86b967a9ad02c5 |
| layered.py | 3a4c72f3da4b5bea |

## The strategies

### Turtles, System 1 (turtle-1)
Owner: Richard Dennis's Turtles. Perpetuals, long and short. Decides: daily.

- Signal: Price breaks the highest high or lowest low of the last 20 days. The signal is skipped when the last 20-day breakout was a winner; then the 55-day break is used.
- Entry: A resting stop order one tick beyond the level, long and short.
- Stop: 2N from the entry. N is the 20-day average true range. After each added unit, every earlier stop moves up by half N.
- In the trade: Adds one unit each time price moves half N from the last fill, up to 4 units per coin.
- Exit: All units leave when price breaks the opposite 10-day extreme.
- Size: One unit loses 1% of the account per 1N move. At most 10 units in one direction. The account size used is fixed each January: gains do not enlarge it within the year, and every 10% loss cuts it by 20%.
- Left open by the source: All coins count as loosely correlated (10-unit limit). At the turn of the year the size restarts from current equity; Dennis set it by judgement.
- Sources: [The Original Turtle Trading Rules (PDF)](https://therobusttrader.com/wp-content/uploads/OriginalTurtle-Trading-Rules.pdf), [Rule summary with the N formula](https://ryanoconnellfinance.com/turtle-trading-rules-and-backtests/)

### Turtles, System 2 (turtle-2)
Owner: Richard Dennis's Turtles. Perpetuals, long and short. Decides: daily.

- Signal: Price breaks the highest high or lowest low of the last 55 days. Every breakout is taken.
- Entry: A resting stop order one tick beyond the level, long and short.
- Stop: 2N from the entry. N is the 20-day average true range. After each added unit, every earlier stop moves up by half N.
- In the trade: Adds one unit each time price moves half N from the last fill, up to 4 units per coin.
- Exit: All units leave when price breaks the opposite 20-day extreme.
- Size: One unit loses 1% of the account per 1N move. At most 10 units in one direction. The account size used is fixed each January: gains do not enlarge it within the year, and every 10% loss cuts it by 20%.
- Left open by the source: All coins count as loosely correlated (10-unit limit). At the turn of the year the size restarts from current equity; Dennis set it by judgement.
- Sources: [The Original Turtle Trading Rules (PDF)](https://therobusttrader.com/wp-content/uploads/OriginalTurtle-Trading-Rules.pdf), [Rule summary with the N formula](https://ryanoconnellfinance.com/turtle-trading-rules-and-backtests/)

### Seykota, average crossover (seykota-cross)
Owner: Ed Seykota. Perpetuals, long only. Decides: daily.

- Signal: The 15-day exponential average crosses above the 150-day one, on daily closes.
- Entry: Market order right after the close.
- Stop: None. The source describes no stop.
- In the trade: Nothing is changed while the averages stay crossed.
- Exit: The 15-day average falls below the 150-day one.
- Size: Heat x account / (5 x average true range), with 10% heat split evenly over the coins.
- Left open by the source: His example trades one market, so the 10% heat is split over all coins. 20-day average true range. It waits for a fresh cross instead of joining a running trend.
- Sources: [Seykota's Exponential Average Crossover project](http://www.seykota.com/tribe/TSP/EA/index.htm)

### Seykota, support and resistance (seykota-breakout)
Owner: Ed Seykota. Perpetuals, long and short. Decides: daily.

- Signal: The trend is up once price trades above the 140-day high, and down once it trades below the 140-day low.
- Entry: In an up-trend: a resting buy stop just above the 20-day high. Mirror image for shorts.
- Stop: Just beyond the opposite 20-day line.
- In the trade: The stop follows the 20-day line after every close, and only tightens.
- Exit: The 20-day stop is hit.
- Size: Risk budget / distance between entry and stop.
- Left open by the source: Risk budget = 5% of the account, split evenly over the coins.
- Sources: [Seykota's Support and Resistance project](http://www.seykota.com/tribe/TSP/SR/index.htm)

### Peter Brandt, chart patterns (brandt)
Owner: Peter Brandt. Perpetuals, long and short. Decides: daily.

- Signal: A rectangle or right-angle triangle of 28 to 120 days with at least 3 touches of the flat side.
- Entry: A resting stop order half an average true range beyond the boundary. Two halves: a trading part and a position part.
- Stop: Last Day Rule: the breakout day's low, if at least half of that day's bar is still inside the boundary; otherwise the low of the last full day inside the pattern (mirror image for shorts).
- In the trade: Trading part: 3-day trailing stop from the start, stop to entry after a gain of 1R. Position part: 3-day trailing stop after 70% of the target.
- Exit: Trading part: at the pattern's height, or stopped. Position part: stopped, or when the 8-day average turns and a full bar closes beyond it.
- Size: 0.6% of the account at risk, half in each part.
- Left open by the source: His eye for quality is not reproduced: code finds the patterns. Pattern lengths, the 3 touches, break-even at 1R and the 0.6% are my settings.
- Sources: [Brandt on the Last Day Rule](https://peterlbrandt.com/wp-content/uploads/2016/03/3-Day-Trailing-Stop-Rule-3DTSR.pdf), [The 3-day trailing stop explained](https://www.tradingview.com/chart/KC1!/qS4qmfJ0-Education-Three-Day-Trailing-Stop-Rule-3DTSR)

### Kristjan Kullamägi, momentum (kullamagi)
Owner: Kristjan Kullamägi. Perpetuals, long and short. Decides: hourly.

- Signal: Breakout: a run of 30%+ within 3 months, then 2 weeks to 2 months of orderly rest with higher lows. Parabolic short: up 50%+ within 5 days with 3 up days in a row.
- Entry: Breakout: a buy stop at the opening-range high as the range breaks. Parabolic short: a sell stop at the opening-range low.
- Stop: The low of the day (high of the day for shorts), never wider than the average daily range.
- In the trade: After 4 days in profit: sell a third and move the stop to the entry.
- Exit: The rest leaves on a daily close under the 10-day average. Shorts cover at the 10-day and 20-day averages.
- Size: 0.5% of the account at risk, at most 25% of the account per coin.
- Left open by the source: Opening range = first hour after 00:00 UTC. He scans the top 1-2% of stocks; here it is the top 10% of the coin list over 30, 90 or 180 days. His third setup, the episodic pivot, needs a news flag that you set on the Desk page. The 0.5% risk is my setting.
- Sources: [His own page: 3 timeless setups](https://qullamaggie.com/my-3-timeless-setups-that-have-made-me-tens-of-millions/)

### Mark Minervini, volatility contraction (minervini)
Owner: Mark Minervini. Perpetuals, long only. Decides: hourly.

- Signal: All 8 trend-template tests, then a contraction: each pullback smaller than the last while volume dries up.
- Entry: Market order when price clears the 15-day high (at most 5% above it) on 24-hour volume at least 50% above average.
- Stop: Under the 5-day low, never more than 8% away.
- In the trade: At +3R: sell half and move the stop to the entry.
- Exit: The rest leaves on a daily close under the 50-day average.
- Size: 1.25% of the account at risk, scaled from 25% to 100% by the last 4 trades (bigger only after wins). At most 25% of the account per coin.
- Left open by the source: The contraction is measured over three 15-day windows. Selling half at 3R, the 50-day exit and the 4-trade scale are my settings. Relative strength is a 126-day return rank within the coin list.
- Sources: [The 8-point trend template](https://www.chartmill.com/documentation/stock-screener/technical-analysis-trading-strategies/496-Mark-Minervini-Trend-Template-A-Step-by-Step-Guide-for-Beginners), [Trend template, all thresholds](https://www.mql5.com/en/articles/22790)

### Linda Raschke, Holy Grail (raschke-grail)
Owner: Linda Raschke. Perpetuals, long and short. Decides: daily.

- Signal: The 14-day ADX is above 30 and rising, then price pulls back to the 20-day exponential average.
- Entry: A resting stop order beyond the high of the day that touched the average (low, for shorts).
- Stop: At the newly formed swing low (high, for shorts).
- In the trade: Half leaves at the earlier swing extreme. The rest trails the 3-day low or high.
- Exit: Target for one half, trailing stop for the other.
- Size: 1% of the account at risk, at most 30% of the account per coin.
- Left open by the source: The order stays for 2 days. 'First pullback' = no touch in the 5 days before. The 3-day trail and the 1% risk are my settings.
- Sources: [Raschke's buy rules, restated](https://therighttrader.com/learn/trading-strategies/holy-grail-setup), [Rule summary](https://www.ebc.com/forex/holy-grail-trading-setup)

### Raschke and Connors, Turtle Soup (raschke-soup)
Owner: Linda Raschke and Larry Connors. Perpetuals, long and short. Decides: hourly.

- Signal: Today makes a new 20-day low, and the previous 20-day low is at least 4 days old (mirror image for highs).
- Entry: A buy stop slightly above the previous 20-day low, good today only.
- Stop: Just under today's low.
- In the trade: After the first day: the stop trails the previous day's low, and moves to the entry once in profit.
- Exit: The trailing stop.
- Size: 0.5% of the account at risk, at most 30% of the account per coin.
- Left open by the source: The book's 5 to 10 ticks become 3% of the average daily range. The trail and the 0.5% risk are my settings.
- Sources: [Turtle Soup buy rules](https://technical.traders.com/tradersonline/display.asp?art=2414)

### Takashi Kotegawa (BNF), rebound (kotegawa)
Owner: Takashi Kotegawa. Perpetuals, long only. Decides: hourly.

- Signal: Price fell 20% to 35% below its 25-day average within the last day.
- Entry: Market order at the first hourly close above the last 6 hours' high.
- Stop: 1.5 average daily ranges below the entry.
- In the trade: None.
- Exit: Back at the 25-day average, or after 7 days.
- Size: 1% of the account at risk, at most 30% of the account per coin.
- Left open by the source: His entry trigger and stop are not documented, so both are my settings. Drops down to 45% are accepted, because the low is often deeper than the entry.
- Sources: [Kotegawa's 25-day average method](https://www.ebc.com/forex/takashi-kotegawa-strategy-how-to-win-big-in-the-stock-market)

### Rob Carver, Starter System (carver)
Owner: Rob Carver. Perpetuals, long and short. Decides: daily.

- Signal: The 16-day average of closes is above the 64-day average: long. Below: short.
- Entry: Market order right after the daily close.
- Stop: Trailing: half of the coin's yearly volatility away from the best close since the entry.
- In the trade: The trailing gap is fixed at the entry. The size is not changed while the trade runs.
- Exit: A daily close beyond the trailing stop, or the averages cross the other way. After a stop, the same direction is not taken again until the averages have crossed.
- Size: 12% x the coin's share of the account / its yearly volatility, so about 6% of that share is at risk.
- Left open by the source: The account is split evenly over the coins, without his diversification multiplier. Volatility over 252 days (or the coin's whole history, at least 64 days).
- Sources: [Starter System rules, chapter summary](https://the7circles.uk/leveraged-trading-3-the-starter-system/), [Starter System in code](https://raposa.trade/blog/a-complete-starter-system-for-new-traders/), [Carver's own yearly results](https://qoppac.blogspot.com/2026/04/annual-performance-update-year-12.html)

### King Keltner, daily (kk-1d)
Owner: You. Perpetuals, long and short. Decides: daily.

- Signal: The daily close is above the 40-day average price plus one average range (long), or below it minus one average range (short).
- Entry: Market order right after the daily close.
- Stop: 2 average ranges (14 days) from the entry.
- In the trade: None. The stop stays where it is.
- Exit: A daily close back through the 40-day average.
- Size: 0.5% of the account at risk, at most 3 positions and 25% of the account per coin.
- Left open by the source: Nothing.
- Note: Inspired by Chester Keltner. His own system used 10 days; the 40-day form is yours.
- Sources: Your TRIO playbook v0.5, KK-1d, [Keltner channel, the original idea](https://en.wikipedia.org/wiki/Keltner_channel)

### 20-day breakout, 14 coins (s1-v21)
Owner: You. Spot, long only. Decides: daily.

- Signal: The daily close is above the highest close of the 20 days before, and above the 100-day average.
- Entry: Market order right after the daily close. The strongest coin over 28 days goes first.
- Stop: 2 average ranges (14 days) below the entry.
- In the trade: None. The stop stays where it is.
- Exit: A daily close below the lowest close of the 10 days before.
- Size: 0.5% of the account at risk, at most 3 positions and 25% of the account per coin.
- Left open by the source: Nothing.
- Note: Inspired by Donchian and the Turtles.
- Sources: Your TRIO playbook, S1-v2.1

### Weekly rotation, top 3 (a-s4)
Owner: You. Spot, long only. Decides: daily.

- Signal: Once a week, on Monday at 00:00 UTC: Bitcoin above its 100-day average, then the 3 coins with the best positive 28-day return.
- Entry: Market orders: one third of the account per coin.
- Stop: None.
- In the trade: A coin is only traded when its weight is off by more than 20% of the target or 2 points.
- Exit: A coin leaves when it drops out of the top 3. Everything is sold when Bitcoin closes the week below its average.
- Size: One third of the account per coin.
- Left open by the source: Nothing.
- Sources: Your TRIO playbook v0.5, A-S4

### Funding squeeze (s7)
Owner: You. Perpetuals, long only. Decides: daily.

- Signal: The 3-day average funding rate falls below -10% a year for the first time.
- Entry: Market order right after the daily close.
- Stop: 2 average ranges (14 days) below the entry.
- In the trade: None.
- Exit: After 7 days.
- Size: 0.5% of the account at risk, at most 3 positions.
- Left open by the source: The funding rate is added up per UTC day, as in TRIO.
- Note: A study: TRIO's own test showed only a thin result.
- Sources: Your TRIO playbook v0.4, S7-v0.1

### Money Flow (money-flow)
Owner: You. Perpetuals, long only. Decides: every 15 minutes.

- Signal: A 15-minute candle with 5x normal volume (top 2%), at least 65% taker buying, a strong green body, above the 20-candle average, after a quiet and sideways stretch. One more candle must confirm it.
- Entry: Market order right after the confirming candle.
- Stop: Under the spike candle's low, at least 1 average range away and at most 8%.
- In the trade: At +2.5 average ranges: sell half, move the stop to break-even plus costs, then trail 2 average ranges under the highest close.
- Exit: The flow detector turns to selling and the close is below the 20-candle average, or 96 candles (24 h) without reaching the first target. One re-entry after a pullback of 38%.
- Size: Five equal slots of one fifth of the account. When all are full, a coin with a flow rank of 90 or more replaces the weakest held coin ranked 40 or less.
- Left open by the source: Traded on perpetuals instead of spot: fees are half. Your rule files are used unchanged.
- Sources: Your files: signals.py, flowta.py, rotation.py

### Layered momentum (layered)
Owner: You. Spot, long only. Decides: every 15 minutes.

- Signal: Up over a week and a month. Up more than 5% in a day and 2% in 4 hours. The 4-hour pace is at least the daily pace. The last hour is up, but less than 8%. Path efficiency of 0.3 or more. Top 20 and above the market median.
- Entry: Market order at the 15-minute check.
- Stop: None until +10%.
- In the trade: Trailing stop in steps: from +10% it trails by 5%, from +20% by 10%, from +30% by 15%, from +40% by 20%.
- Exit: After 1 hour, the first of: the day's gain is under 1% or 4 hours under -1%, strength fell below 40% of its peak, all four short timeframes turned down, or 24 hours without a new high under +3%.
- Size: 5% of the account per trade, at most 20 trades.
- Left open by the source: Your bot buys a fixed amount and checks every 2 seconds; here it is 5% of the account and entries are checked every 15 minutes.
- Note: It has no stop-loss, as you built it. The twin 'Layered with a stop' measures what a stop changes.
- Sources: Your files: strategy.py and config.json

### Layered with a stop (layered-stop)
Owner: You. Spot, long only. Decides: every 15 minutes.

- Signal: Up over a week and a month. Up more than 5% in a day and 2% in 4 hours. The 4-hour pace is at least the daily pace. The last hour is up, but less than 8%. Path efficiency of 0.3 or more. Top 20 and above the market median.
- Entry: Market order at the 15-minute check.
- Stop: 8% below the entry, until the trailing stop takes over at +10%.
- In the trade: Trailing stop in steps: from +10% it trails by 5%, from +20% by 10%, from +30% by 15%, from +40% by 20%.
- Exit: After 1 hour, the first of: the day's gain is under 1% or 4 hours under -1%, strength fell below 40% of its peak, all four short timeframes turned down, or 24 hours without a new high under +3%.
- Size: 5% of the account per trade, at most 20 trades.
- Left open by the source: Your bot buys a fixed amount and checks every 2 seconds; here it is 5% of the account and entries are checked every 15 minutes.
- Note: Same rules as Layered plus one change: the 8% maximum loss that your Money Flow rules use.
- Sources: Your files: strategy.py and config.json

### Pairs, return to the mean (pairs)
Owner: You. Perpetuals, long and short. Decides: daily.

- Signal: The gap between two coins is more than 2.5 standard deviations wide over 120 days, and a cointegration test (5% level) says the gap tends to close.
- Entry: Market orders in both coins right after the daily close.
- Stop: Both legs close when the gap reaches 4 standard deviations.
- In the trade: None.
- Exit: The gap is back within 0.5 standard deviations or crossed zero, or 45 days have passed.
- Size: 20% of the account per pair, both legs together, at most 5 pairs. A coin is used by one pair at a time.
- Left open by the source: Your v14 file ran one pair on 1-minute candles with a price ratio. This form uses all 91 pairs, daily candles and a regression ratio.
- Note: A study. I tested 20 forms of this idea on 2020 to 2023: 19 lost clearly after costs, and this one came out at about zero.
- Sources: Your file: SITE v14.0, The Arbitrageur Engine

### Grid, lot by lot (grid)
Owner: You. Perpetuals, long only. Decides: every 15 minutes.

- Signal: 25 price levels across 20% around the starting price, about 0.84% apart.
- Entry: A resting buy limit at every level below the price.
- Stop: 6 levels below its own entry (about 4.9%).
- In the trade: Each lot is closed with its own sell order. A sold level is bought again from the next 15-minute check.
- Exit: A sell limit one level above the lot's own entry.
- Size: 0.5% of the account per level, at most 12.5% per coin.
- Left open by the source: Your trailing exit started after 2 levels of profit, so with exact lots it can never trigger and is left out. Riding is left out too.
- Note: Your bot sold the oldest lot instead of the one that was due. Here every lot has its own stop and target. Limit orders only fill when price trades through them.
- Sources: Your files: gridbot

### Three-speed trend (c-trend)
Owner: Claude. Perpetuals, long and short. Decides: daily.

- Signal: Daily closes beyond the last 20, 55 and 100 closes. Each speed votes long, short or flat.
- Entry: Market order right after the daily close, one third of the full size per vote.
- Stop: None at the exchange. Each speed leaves on its own.
- In the trade: Position size follows volatility. It is only adjusted when it is off by more than 2% of the account.
- Exit: Each speed leaves on a close beyond the opposite extreme of half its length (10, 27 and 50 days).
- Size: 35% yearly volatility target per coin, divided by the number of coins to the power 0.6. Shorts at half size.

### Healthy-market rotation (c-rotation)
Owner: Claude. Perpetuals, long only. Decides: daily.

- Signal: Strength is the average of the 30, 60 and 90-day returns, each divided by the coin's volatility. A coin must be positive and above its 50-day average.
- Entry: Market orders right after the daily close.
- Stop: None. The market health score cuts the size.
- In the trade: The size is only adjusted when it is off by more than 5% of the account.
- Exit: A coin leaves when it is no longer in the top 3 or closes below its 50-day average.
- Size: 45% volatility target per coin, scaled by market health: Bitcoin above its 200-day average, above its 100-day average, and more than half of the coins above theirs, one third each.

### Shock breakout (c-shock)
Owner: Claude. Perpetuals, long and short. Decides: hourly.

- Signal: An hourly candle with 3 times the normal range and 3 times the normal volume closes beyond the 20-day extreme, on the right side of the 50-day average.
- Entry: Market order right after that hour.
- Stop: One average daily range (20 days) from the entry.
- In the trade: At +3R a third is sold. The stop follows the 5-day low (high for shorts).
- Exit: The trailing stop, or after 15 days.
- Size: 1% of the account at risk, at most 30% per coin.

### Three Engines (three-engines)
Owner: Claude. Perpetuals, long and short. Decides: hourly.

- Signal: Dip: price is above its 100-day average and fell over 24 hours by more than 2 normal days. Quiet breakout: 5-day volatility was in the calmest 20% of the past year and price closes outside its 5-day range. Trend: price against 1, 4 and 12 weeks ago, one vote each.
- Entry: Market order right after the hourly close. The trend votes only at the daily close.
- Stop: Dip: when price has touched 20% below entry, it leaves at that hourly close. The other two leave on their own rule.
- In the trade: Quiet breakout and trend are smaller when the market is wild (30% yearly volatility, never above full size). Small drifts below 10% of a coin's share are not traded.
- Exit: Dip: after 72 hours. Quiet breakout: a close beyond the opposite 5-day extreme. Trend: when the votes are no longer positive.
- Size: The account is split evenly over the coins, and each coin evenly over the three engines. No leverage.
- Note: Exam on 32 coins it had never seen: 30 made money. The edge was thinner in 2025 and 2026.

### Dip in an uptrend (dip-uptrend)
Owner: Claude. Perpetuals, long only. Decides: hourly.

- Signal: Price is above its 100-day average and fell over 24 hours by more than 2 normal days.
- Entry: Market order right after the hourly close.
- Stop: 20% below the entry, never moved. It is there for disasters.
- In the trade: None.
- Exit: After 72 hours.
- Size: The account divided by the number of coins. No leverage.
- Note: The dip engine of Three Engines on its own, so that its trades can be counted one by one.

### Random entry in an uptrend (dip-control)
Owner: Claude. Perpetuals, long only. Decides: hourly.

- Signal: Price is above its 100-day average, and a fixed lottery picks the hour.
- Entry: Market order right after the hourly close.
- Stop: 20% below the entry, never moved. It is there for disasters.
- In the trade: None.
- Exit: After 72 hours.
- Size: The account divided by the number of coins. No leverage.
- Note: Same coins, holding time, stop and size as Dip in an uptrend.

### Buy and hold Bitcoin (hold-btc)
Owner: Nobody. Spot, long only. Decides: daily.

- Signal: None.
- Entry: Market order as soon as the account opens.
- Stop: None.
- In the trade: None.
- Exit: Never.
- Size: The whole account.
- Left open by the source: Nothing.

### Buy and hold ETH (hold-eth)
Owner: Nobody. Spot, long only. Decides: daily.

- Signal: None.
- Entry: Market order as soon as the account opens.
- Stop: None.
- In the trade: None.
- Exit: Never.
- Size: The whole account.
- Left open by the source: Nothing.

### Buy and hold SOL (hold-sol)
Owner: Nobody. Spot, long only. Decides: daily.

- Signal: None.
- Entry: Market order as soon as the account opens.
- Stop: None.
- In the trade: None.
- Exit: Never.
- Size: The whole account.
- Left open by the source: Nothing.

### Buy and hold BNB (hold-bnb)
Owner: Nobody. Spot, long only. Decides: daily.

- Signal: None.
- Entry: Market order as soon as the account opens.
- Stop: None.
- In the trade: None.
- Exit: Never.
- Size: The whole account.
- Left open by the source: Nothing.

### Buy and hold XRP (hold-xrp)
Owner: Nobody. Spot, long only. Decides: daily.

- Signal: None.
- Entry: Market order as soon as the account opens.
- Stop: None.
- In the trade: None.
- Exit: Never.
- Size: The whole account.
- Left open by the source: Nothing.

### Random entries (random)
Owner: Nobody. Perpetuals, long and short. Decides: daily.

- Signal: Each day, each coin has a 10% chance of a trade, long or short with equal odds.
- Entry: Market order right after the daily close.
- Stop: 2 average ranges (14 days) from the entry.
- In the trade: None.
- Exit: After 10 days, or stopped.
- Size: 0.5% of the account at risk, with the same limits as your TRIO strategies.
- Left open by the source: Nothing.
- Note: The coin toss is a fixed formula of coin and date, so it can be repeated and checked.

### 20-day breakout, BTC and ETH (s1-v10)
Owner: You. Spot, long only. Decides: daily.

- Signal: The daily close is above the highest close of the 20 days before, and above the 100-day average.
- Entry: Market order right after the daily close.
- Stop: 2 average ranges (14 days) below the entry.
- In the trade: None. The stop stays where it is.
- Exit: A daily close below the lowest close of the 10 days before.
- Size: 0.5% of the account at risk, at most 3 positions and 25% of the account per coin.
- Left open by the source: Nothing.
- Note: TRIO's first strategy. The 14-coin version must beat it to justify the extra coins.
- Sources: Your TRIO playbook, S1-v1.0

### RSI 35 dip buying (rsi35)
Owner: You. Perpetuals, long only. Decides: every 15 minutes.

- Signal: The 14-candle RSI on 15 minutes is below 35, and the coin moves at least 1.8% per 15-minute candle on average over 24 hours.
- Entry: Market order, at most once an hour per coin.
- Stop: 2 average ranges (14 candles) below the entry.
- In the trade: None.
- Exit: At +3R, or after 2 hours.
- Size: 0.5% of the account at risk, at most 3 positions.
- Left open by the source: Nothing.
- Sources: Your Spot Accumulator, BENCH-RSI35

### Your desk (my-desk)
Owner: You. Perpetuals, long and short. Decides: by hand.

- Signal: Your judgement.
- Entry: Market, limit or stop order from the Desk page.
- Stop: You set it.
- In the trade: Move the stop or target, or close a part, on the Desk page.
- Exit: Stop, target or your click.
- Size: Risk %, margin % and leverage, or a direct share of the account.
- Left open by the source: Everything.

### Claude's desk (claude-desk)
Owner: Claude. Perpetuals, long and short. Decides: by hand.

- Signal: Claude's reasoning, stored with the trade.
- Entry: Market, limit or stop order, as written in the proposal.
- Stop: Required.
- In the trade: By a new proposal, or by hand.
- Exit: Stop, target, or a close instruction.
- Size: Risk % from the proposal, at most 2% per trade.
- Left open by the source: The Arena does not call an AI by itself.
