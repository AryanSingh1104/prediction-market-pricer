# Post momentum and the $100 paper replay

December 9, 2026

The seven-day growth feature lowered historical log loss on 48-hour Musk markets. The clock model earned more in the standard $100 replay, and a single October winner drove nearly all of the growth model’s simulated profit. The results leave a repeatable trading edge unproven.

## Forecast quality

The target is the official winning post-count bracket. The forecast uses the market ladder, posts received by six hours before the end of the counting window, and a distribution of remaining posts estimated from comparable clock hours. The new feature compares the last seven days with the preceding seven days. It adds five to each count, takes the log ratio, and clips the ratio’s magnitude to a factor of two. The fit learned a small negative adjustment on 115 markets that ended before October 1. The same weight applies to all five evaluation cohorts.

| Venue and market | Events | Market log loss | Clock | Clock + 2h burst | Clock + 7d growth |
| --- | ---: | ---: | ---: | ---: | ---: |
| Polymarket Musk 48h | 29 | 0.5795 | 0.5709 | 0.5769 | **0.5635** |
| Polymarket Musk weekly | 9 | **0.8001** | 0.8254 | 0.8205 | 0.8318 |
| Polymarket Trump weekly | 5 | 0.4744 | 0.4295 | **0.4252** | 0.4306 |
| Kalshi Trump daily | 20 | 1.1522 | 1.1268 | **1.1018** | 1.1190 |
| Kalshi Trump weekly | 1 | 1.1659 | 1.1753 | **1.0477** | 1.2093 |

Lower log loss rewards assigning more probability to the eventual winner. On Musk 48h, growth improved by 0.0075 versus the clock. The paired difference, growth minus clock, had a 95% block-bootstrap interval of [−0.0157, −0.0010]. The interval against the market was [−0.0375, +0.0110]. Both intervals are descriptive because these historical markets were already used for model research. The clock and growth models each ranked the winner first in 21 of 29 events.

Kalshi forecasts use XTracker counts as a proxy for the contract’s Roll Call feed and grade against official settlement. Historical price comparisons use complete candle midpoints. The Kalshi daily burst improvement over the market had an interval of [−0.1007, +0.0038]. Available Kalshi data support forecast scoring only. [Kalshi historical data](https://docs.kalshi.com/getting_started/historical_data) · [XTracker API](https://xtracker.polymarket.com/docs)

## Historical paper account

Each strategy starts with $100 in cash. It can buy one YES bracket per event, subject to at least 1¢ of probability uplift over the historical reference and 2¢ of modeled value after costs. The replay checks the displayed ask five seconds after the decision and applies the original limit. It sizes whole shares from the available cash, per-event cap, and displayed ask depth. The account releases payouts at the later of archived market close and the end of the observation window, a proxy for when cash becomes available. The historical fee assumption is 1% × price × (1 − price) per share. The cost stress tightens selection by 1¢ and charges that amount on every simulated share. [Archived order-book credits](https://archive.pendulumflow.com/credits) · [Polymarket fee mechanics](https://docs.polymarket.com/trading/fees)

| Replay | Clock ending cash | Growth ending cash |
| --- | ---: | ---: |
| Standard, 29 events | $475.77 (7 fills, 6 wins) | $457.05 (6 fills, 5 wins) |
| With 1¢ added cost | $453.10 (2 fills, 2 wins) | $456.57 (3 fills, 3 wins) |
| Largest winner removed, cash recomputed | $128.39 | $111.31 |
| $20 maximum per event | $201.33 | $197.68 |
| Latest 30 days, 14 events | $116.19 (1 fill) | $116.19 (1 fill) |
| Complete two-sided book at decision, 1 event | $121.12 (1 fill) | $121.12 (1 fill) |
| Complete book with 1¢ added cost | $100.00 (0 fills) | $100.00 (0 fills) |

The October 19–21 event contributed $340.51 of the growth account’s $357.05 profit. The replay filled 416 simulated shares of the winning 65–89 YES at 18¢. The displayed depth for that quote had last changed about 92 seconds before the recheck. The standard replay uses an indicative price-history ladder for its forecast, while the strict replay rebuilds the forecast from a complete two-sided order book. Only one of the 29 historical events met that standard. Displayed depth bounds modeled size, and the replay cannot establish actual fills, queue position, or whether quotes would survive an order.

## Live paper snapshot

The December 9 snapshot at 9:14 p.m. Central observed 305 Musk posts in the December 4–11 market and five Trump posts in the Kalshi daily proxy. The December 10–12 Musk count window had yet to open. The weekly Musk growth model showed one bracket above its indicative screen, 320–339 YES at 11¢ against 13.26% modeled probability. The live fees and available depth implied 221 mock shares costing $24.53, with expected profit of $4.78 under that probability. Settlement profit would be $196.47 if YES and the loss would be $24.53 if NO. An extra 1¢ per share put it below the screen. Weekly Musk growth also lagged the historical market baseline. The Kalshi live ladder was incomplete. The snapshot generated zero qualifying paper entries because it verifies neither the six-hour decision nor the five-second recheck.

Keep growth as a parallel research forecast. The prospective six-hour recorder can score clock, burst and growth on identical complete books across fresh windows. [Polymarket live market fee endpoint](https://docs.polymarket.com/api-reference/markets/get-clob-market-info) · [Kalshi fee rounding](https://docs.kalshi.com/getting_started/fee_rounding)

## Reproduce

Use the [collector and quote-replay commands](post-signal-validation.md#reproduce-and-run-forward) to build the local post corpus, cached Kalshi candles and two timestamped quote exports. This run used an expanded replay with some book coverage at both timestamps for all 29 Musk events. Coverage can vary by available archive files. The [frozen coefficients](../results/post_signal_parameters.json) and [aggregate results](../results/post_momentum_summary.json) ship with the code.

```sh
python3 sources/tweets/post_trend_backtest.py --data data/post_signals \
    --output data/post_signals/momentum_models.json
python3 sources/tweets/post_trend_bankroll.py \
    --trend-report data/post_signals/momentum_models.json \
    --corpus data/post_signals/poly_post_corpus.json \
    --quotes data/post_signals/post_quotes_0s.csv \
    --delayed-quotes data/post_signals/post_quotes_5s.csv \
    --output data/post_signals/momentum_bankroll.json
python3 sources/tweets/post_trend_live.py --corpus data/post_signals/poly_post_corpus.json \
    --cash 100 --output data/post_signals/momentum_live.json
```
