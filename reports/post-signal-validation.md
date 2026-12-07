# Post-count signal validation across Polymarket and Kalshi

December 7, 2026

**Keep the six-hour Musk clock correction as the paper baseline. Run the two-hour burst feature alongside it as an experiment.** The simpler model scored better on the Musk test. The burst model improved the point estimate on Kalshi Trump daily forecasts, but the paired interval includes zero and those candles cannot verify execution. The tests establish a candidate signal, with insufficient evidence of a repeatable trading edge.

## Target and validation

The target is the official settlement bracket, a mutually exclusive distribution over eligible posts in the contract's exact observation window. The features are the count visible by six hours before the window ends, same-local-clock history, the last 12 hours of eligible activity, and the market ladder. The candidate adds the last two hours of activity relative to the historical two-hour share of the 12-hour count. The posting-rate surprise changes the distribution of remaining posts, so its effect depends on where the count sits relative to the brackets.

The frozen baseline learned one bounded coefficient on 115 pre-October two-day Musk markets. The candidate freezes that baseline and fits one bounded, regularized burst coefficient on the same development events. Coefficients are 0.2054 and 0.1774 on clipped log-ratio scales. A market-only temperature control selected 1.0 on development, so it matches the unchanged market. All extension results use these same coefficients. The October 1 split keeps training before evaluation. Each account/window length uses nonoverlapping event windows. The 29-event Musk evaluation reuses an earlier study's known holdout, and the new feature is a retrospective test. A fresh paper cohort remains necessary. Lower log loss and Brier are better. Intervals resample four contiguous event observations for paired probabilities and two contiguous weeks for the descriptive Sharpe. [Proper scoring rules](https://doi.org/10.1198/016214506000001437)

## Polymarket

The tracker catalog contained 790 tracking records for nine real accounts plus a test account. The scan resolved 635 of 639 linked listings and expanded the associated Gamma series. It found 865 closed ladders that passed the structural checks. There were 536 nonoverlapping account/window observations across all dates, 395 of which had usable tracker data and complete as-of price ladders. The six-hour October–December comparison below uses 79 events across eight accounts and nine account/window cohorts. The archive checks final XTracker counts against payouts and reports exclusions for missing history, missing prices and count mismatches. Andrew Tate's series yielded one matched earlier event and zero matched holdout events. [XTracker API](https://xtracker.polymarket.com/docs) · [Polymarket market history API](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history)

| Account and window | Events | Market log loss | Clock correction | Clock plus burst |
| --- | ---: | ---: | ---: | ---: |
| Musk 48 hours | 29 | 0.5795 | **0.5709** | 0.5769 |
| Musk weekly | 9 | **0.8001** | 0.8254 | 0.8205 |
| Trump Truth Social weekly | 5 | 0.4744 | 0.4295 | **0.4252** |
| Ted Cruz weekly | 6 | 0.7057 | 0.5980 | **0.5879** |
| CZ weekly | 7 | 0.2954 | 0.2576 | **0.2568** |
| Zelenskyy weekly | 6 | 0.1570 | **0.1302** | 0.1714 |
| New York City Mayor weekly | 7 | 0.0385 | **0.0288** | 0.0307 |
| Khamenei account weekly | 7 | 0.0270 | **0.0252** | 0.0290 |
| White House weekly | 3 | **0.2340** | 0.2868 | 0.3122 |

On Musk 48-hour events, the paired difference for clock vs. market was −0.0085, with a 95% interval of [−0.0340, +0.0238]. Adding the burst changed log loss by +0.0060 vs. the clock, with an interval of [−0.0356, +0.0456]. The matching two-sided book brackets gave event-averaged binary Brier of 0.1185 for the raw midpoint, 0.1146 for the clock correction, and 0.1163 for the burst. Only one of the 29 events had two fresh sides across every feasible bracket, so the complete same-book categorical comparison has one observation. The small transfer cohorts also share calendar weeks. Treat each row as descriptive and avoid ranking accounts by the small differences.

### Paper execution and Sharpe

The policy selects at most one YES bracket per event and variant. The signal requires at least 1¢ of probability uplift over the market, 2¢ of estimated net value at the displayed ask, and five displayed shares. Quotes and reconstructed depth must be no older than 120 seconds. The delay replay keeps the original limit and checks the order book again five seconds later. Each event with no usable signal on a covered tape contributes zero. P&L is reported for one share per signal held to settlement, using an illustrative 1% quadratic fee. The last row for each model reruns selection and deducts 1¢ per share as a cost stress. Sharpe is weekly mean P&L divided by weekly standard deviation, unannualized, with idle calendar weeks included and a zero cash benchmark. The statistics are quote-based paper estimates. [Pendulum Flow archive attribution](https://archive.pendulumflow.com/credits) · [Polymarket fees](https://docs.polymarket.com/trading/fees)

| Musk 48-hour rule | Events with data at both reads | Simulated entries | Wins | Net per share summed | Weekly Sharpe |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clock, five-second check | 18 | 7 | 6 | +$1.70 | 0.46 |
| Burst, five-second check | 18 | 7 | 6 | +$1.32 | 0.53 |
| Clock, five-second check and +1¢ | 18 | 2 | 2 | +$1.45 | 0.45 |
| Burst, five-second check and +1¢ | 18 | 5 | 5 | +$1.46 | 0.64 |

At the original cutoff the archive covered all 29 Musk events and the stricter policy produced 7 clock and 12 burst signals. The five-second comparison uses the 18 available in both archive hours. Across all accounts, the order-book replay covered 53 of 79 events at decision time and 38 at both reads. The seven non-Musk account cohorts had 16 events with both reads and zero qualifying delayed entries. The Musk weekly burst had three simulated wins on four covered events. Its 1.02 weekly Sharpe spans four weeks and has no interval estimate. The older entry-and-exit experiment found no usable exit bids for its two blended trades. The current replay holds to settlement. [Earlier fixed-exit study](../sources/tweets/ROUNDTRIP.md)

The clock rule's seven delayed Musk entries had about $0.20 of projected net profit at signal time. The realized $1.70 was eight times that projection. The two survivors under the 1¢ stress earned $1.45 together. Those results and the missing archive hours are material when interpreting the Sharpe.

## Kalshi

The scan checked 17,533 series titles and tickers, queried both market tiers and found 1,465 settled post-related contracts across 186 events. The catalog includes Musk, Trump, the Fed, the IMF, WEF, Hunter Biden, the Pope, Graham Platner, Nicki Minaj and Roaring Kitty, along with topic-specific and deleted-post contracts. It includes the 111 older Musk contracts across nine events. The archive for those Musk contracts predates the available point-in-time XTracker data, and their eligible-post rules differ. The Federal Reserve, IMF, WEF and other untracked subjects also lack a matched point-in-time feed in this study. Topic and deletion contracts require different target labels. The full per-series audit is in the [Kalshi results](../results/post_signal_kalshi.json). [Kalshi historical API](https://docs.kalshi.com/getting_started/historical_data)

Trump Truth Social daily and weekly use Roll Call. The experiment uses XTracker as a timestamped proxy for the predictor and official Kalshi payouts as targets. It keeps both sides of the comparison even if a full-window proxy count would disagree with the winner. In the evaluated October–December windows, the final proxy count agreed with the payout bracket for 67 daily and nine weekly events. Six-hour candles supplied a complete midpoint ladder for 20 daily events and one weekly event. The Kalshi baseline retains all midpoint brackets because a proxy count cannot rule out an official outcome.

| Kalshi Trump | Complete events | Midpoint log loss | Clock correction | Clock plus burst |
| --- | ---: | ---: | ---: | ---: |
| Truth Social daily | 20 | 1.1522 | 1.1268 | **1.1018** |
| Truth Social weekly | 1 | 1.1659 | 1.1753 | **1.0477** |

The daily burst-vs-market difference was −0.0504, with a 95% interval of [−0.1007, +0.0038]. Its hit count was 13 of 20 vs. 11 of 20 for the midpoint. No Kalshi execution Sharpe is available. Minute candles provide price closes without displayed size or a five-second book replay. A contemporaneous cross-venue trade would also require matching both exchanges' eligible posts and exact clocks. [Kalshi candle API](https://docs.kalshi.com/api-reference/market/batch-get-market-candlesticks) · [Kalshi legacy Musk series](https://external-api.kalshi.com/trade-api/v2/series/KXELONTWEETS)

## What public work supports

- **Pace and late-window calibration.** Terry Lee's practitioner study reports pacing, momentum and news-driven bursts. A published tracker repository implements a simple blend of historical activity and live pace. TheTapeTest's paper agent uses a seven-day rate, negative-binomial uncertainty and an explicit ask-plus-fee hurdle. These are testable recipes. Their published descriptions do not establish the same edge on our two-day cohort. The local test favors a modest market-relative correction over the standalone pace model. [Tweet Quant](https://news.polymarket.com/p/tweet-quant) · [Musk Tweet Tracker repository](https://github.com/karcharodon/musk-tweet-tracker) · [TheTapeTest paper agent](https://thetapetest.tech/bots/post-count-elon)
- **Timing and execution have stronger evidence.** Felix McCuaig's Musk market analysis uses the time around posts and order-book behavior. Grégoire and coauthors find that successful Polymarket traders tend to supply liquidity. A separate Kalshi working paper documents favorite–longshot bias and differences between makers and takers. These findings support measuring quote response, costs and exposure. A passive limit strategy would need its own queue-aware fill model. [Musk market microstructure](https://www.felixmccuaig.com/articles/inside-polymarket-elon-musk-tweet-markets) · [Who Wins and Who Loses in Prediction Markets?](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6443103) · [Makers and Takers on Kalshi](https://doi.org/10.65864/s9kc4p0b7t)
- **Forward logs are more informative than agent marketing.** A public random-forest paper bot reports that its forward outcomes failed to validate its apparent historical edge. A skill-weighted wallet replication likewise reports no gain over price. Our paper recorder freezes signals before settlement and keeps missed or skipped decisions in the ledger. Holiday and Fear & Greed features stay out after the earlier inconclusive tests. [Random-forest paper trading log](https://github.com/BallesJr/polymarket-edge-model) · [Skill-weighted wallet replication](https://github.com/bradca0/polymarket-pnl)

## Reproduce and run forward

From the repository root with Python 3.10+, curl and an optional isolated DuckDB install for the order-book replay:

```sh
mkdir -p data/post_signals
python3 sources/tweets/collect_post_markets.py polymarket --output data/post_signals
python3 sources/tweets/collect_post_markets.py kalshi --output data/post_signals
python3 -m pip install 'duckdb>=1.3,<2'
python3 sources/tweets/archive_post_books.py --musk data/post_signals/musk48_corpus.json \
    --transfer data/post_signals/poly_post_corpus.json \
    --output data/post_signals --cache data/post_signals/archive
python3 sources/tweets/post_signal.py --transfer data/post_signals/poly_post_corpus.json \
    --quotes data/post_signals/post_quotes_0s.csv --delayed-quotes data/post_signals/post_quotes_5s.csv \
    --output data/post_signals/polymarket_results.json
python3 sources/tweets/kalshi_post_transfer.py --catalog data/post_signals/kalshi_post_catalog.json \
    --tracker data/post_signals/poly_post_corpus.json --params data/post_signals/polymarket_results.json \
    --candle-cache data/post_signals/kalshi_candles.json --output data/post_signals/kalshi_results.json
```

The public collectors default to the December 7 research cutoff. Vendor backfills and available archive hours can change when rerun. Raw data and tape remain local.

Use the [frozen parameters](../results/post_signal_parameters.json) with the paper recorder. Run `list` for the active 48-hour windows and their cutoffs. `next` selects the earliest-finishing upcoming window that does not overlap the existing ledger. The process waits to begin polling and saves its last pre-cutoff tracker and book observations. Posts seen after the cutoff cannot enter the saved decision. The first fresh book at least five seconds after the cutoff can qualify at the original limit. The ledger stores the actual fee schedule published by the exchange and the market, clock and burst forecasts. No API key is needed.

```sh
python3 sources/tweets/paper_post_signal.py list
python3 sources/tweets/paper_post_signal.py probe --event elon-musk-of-tweets-december-7-december-9-2026
python3 sources/tweets/paper_post_signal.py next --history data/post_signals/musk48_corpus.json
python3 sources/tweets/paper_post_signal.py settle
```

The live smoke test read 28 tracker posts, ten book records and the fee schedule from the December 7–9 market. A full forward decision and later settlement are needed to turn that connectivity check into a scored observation. For promotion, look for paired log-loss improvement versus the same-clock market and the simpler model, plus positive paper returns across fresh time blocks after added costs and after removing the largest winner. [Polymarket CLOB market info](https://docs.polymarket.com/api-reference/markets/get-clob-market-info)
