# Musk post-count pricing

## Run the backtests

Python 3.10 or later with an installed IANA time-zone database. No Python packages or exchange credentials are required.

```sh
python3 backtest.py --data tweets_history.json --output .
python3 kalshi.py --data kalshi_tweets_history.json --output .
```

To download the public Polymarket and Kalshi archives again, run from this folder with Internet access.

```sh
python3 download.py --through 2026-12-05 --output tweets_history.json
python3 kalshi.py --download --data kalshi_tweets_history.json --output .
```

On macOS, if a standalone Python install cannot find trusted certificates, point `SSL_CERT_FILE` to `/etc/ssl/cert.pem` when running the download.

## Polymarket

The sample contains all 35 archived Friday-to-Friday events in the study window beginning March 20, 2026, and ending December 4, 2026. The Friday schedule avoids overlapping target weeks. The first 22 events form the development period and the last 13 form the chronological holdout. Each forecast is reconstructed at 72 hours, 24 hours and 6 hours before the count window ends.

- A post enters the known count only after XTracker's recorded import timestamp. Its creation timestamp determines which contract window it belongs to. The compressed research archive includes timestamps without post text. It contains 14,764 records from December 1, 2025, through December 4, 2026.
- Gamma supplies contract identities, bucket bounds and resolved Yes/No outcomes. Full-window XTracker counts agree with the winning Gamma bucket in every sampled event. The cached Gamma event count is unsuitable as an as-of feature.
- The reference series uses the latest official Polymarket CLOB history observation within 15 minutes of the decision time. A quote comparison requires the bucket to have been open at that time. The archive covers all 1,958 active contract/time pairs. Historical prices provide a forecasting benchmark. Order depth, bid/ask and fill evidence are unavailable from this endpoint.

The pace baseline projects the trailing seven-day posting rate with Poisson uncertainty. The clock model estimates the remaining count from the past 16 matching New York clock windows, weighting observations with a five-week half-life. A negative binomial distribution accommodates bursts and narrower or wider dispersion. The main model uses the previous 36 hours of imported activity to update the mean, with ridge shrinkage to limit the influence of noisy samples. Historical windows include a correction for posts created before the simulated decision but imported afterwards. Each model sums the probability of the final integer count landing in each exact settlement bucket. An 80% market and 20% main-model blend is a separate, fixed experiment.

The primary score computes binary Brier and log loss on matched active buckets, averaging within each event before averaging across weeks. The full-ladder score normalizes exchange prices across each complete event and fills a missing market observation with zero only when the as-of count already makes that bucket impossible. The full-ladder blend therefore remains a coherent bucket distribution. Log-loss probabilities are clipped at one part per million. The three-week block bootstrap gives a descriptive uncertainty interval for paired main-model and market Brier differences.

| Holdout horizon | Active observations | Pace Poisson Brier / log loss | Main model Brier / log loss | Market Brier / log loss | 80/20 blend Brier / log loss |
|---|---:|---:|---:|---:|---:|
| 72 h | 272 | .05591 / .29368 | .04163 / .16245 | .04214 / .15904 | .04189 / .15944 |
| 24 h | 223 | .05717 / .29242 | .04761 / .19577 | .04480 / .13815 | .04418 / .13782 |
| 6 h | 195 | .04309 / .25780 | .02843 / .12477 | .02852 / .09795 | .02786 / .09529 |

The model beats the simple Poisson in all three horizons. The standalone model has worse held-out log loss than the exchange in all three horizons, and every paired Brier interval spans zero. At 6 hours the fixed blend reduces the complete-ladder Brier score from .41348 to .40522 and the winning-bucket log loss from .79910 to .78625. The 13-week holdout leaves substantial uncertainty about that improvement.

Historical data sources include the tracker API, the market's actual settlement wording, Gamma event metadata and Polymarket's price-history endpoints. [XTracker API](https://xtracker.polymarket.com/docs) · [Example weekly contract](https://polymarket.com/event/elon-musk-of-tweets-january-13-january-20/elon-musk-of-tweets-january-13-january-20-740plus) · [Gamma event API](https://docs.polymarket.com/api-reference/events/get-event-by-slug) · [CLOB history](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history)

## Kalshi

Kalshi's `KXELONTWEETS` standard markets endpoint yielded no markets. Its historical endpoint yielded 111 settled contracts from nine events closing February 21 through April 18, 2025. The official public XTracker tracking archive begins in November 2025, and the April 11–18, 2025 posts query returned no records. Kalshi used its own X API counting rules, which explicitly excluded replies for these contracts. Polymarket's sample rules allow main-feed replies captured by its tracker.

The exchange-specific pilot predicts the count from earlier settled winning intervals, without post data. It uses the probability of each historical count interval under a grid of discretized lognormal distributions. The main prior weights earlier results with a two-week half-life and the baseline weights them equally. Training uses only actual settlement timestamps at or before the issue cutoff. A four-event burn-in leaves five evaluation weeks. At 72 hours before expected expiration, 20 of 63 modeled contracts have a timestamp-bounded candle bid/ask close pair. The observed bid and ask are included in the CSV and their midpoint is the score reference. Candle closes do not contain sizes.

| Kalshi Musk 72-hour pilot | Brier | Log loss |
|---|---:|---:|
| Settlement prior, recency weighted | .25343 | .77634 |
| Settlement prior, equal weights | .28587 | .97547 |
| Historical Kalshi midpoint | .19009 | .56620 |

The 2025 Kalshi experiment covers a different period and a different information set from the 2026 Polymarket replay. The two studies do not establish a synchronized cross-venue signal. A potential cross-venue test would require overlapping markets, comparing exact window, eligible post types and independent capture latency before using one venue's information to price the other. An additional Polymarket test could compare a marked Hawkes or quiet/burst state model against the clock model on weeks captured after this holdout. Published self-exciting tweet models have forecast retweet cascades, a different target from the future posting activity of one account. [Kalshi archived series](https://external-api.kalshi.com/trade-api/v2/series/KXELONTWEETS) · [Kalshi historical market candles](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks) · [Hawkes](https://doi.org/10.1093/biomet/58.1.83) · [SEISMIC](https://snap.stanford.edu/seismic/)

## Outputs

`tweet_probabilities.csv` and `kalshi_tweet_probabilities.csv` contain contract identifiers, UTC issue and close times, outcomes and model probabilities. Blank bid/ask cells show unavailable fields. The JSON result files contain holdout scores and coverage counts.
