# Polymarket Musk 24-hour price-movement pilot

The model predicts how many cents a bracket's recorded Yes price changes between the snapshot 48 hours before the weekly count ends and the snapshot 24 hours before it ends. The settlement forecast remains an input. The model target is the later market mark minus the earlier market mark.

## Run it

From the root of the prediction-market-pricer bundle, use Python 3.10 or later.

```sh
python3 sources/tweets/backtest_movement.py --data data/movement_history.json --output .
```

To re-fetch the official 48-hour history and reconstruct the Tuesday transfer archive, run this with Internet access.

```sh
python3 sources/tweets/collect_movement.py --history data/tweets_history.json --include-tuesday --output movement_history.json
python3 sources/tweets/backtest_movement.py --data movement_history.json --output .
```

Some macOS Python installations need `SSL_CERT_FILE=/etc/ssl/cert.pem` for the download. No exchange account, API key, or Python packages are required.

## Inputs and evaluation

- The comparison baseline forecasts zero change. The market-only ridge uses the entry price and the 24-hour momentum observed up to entry, with a missing-data flag. The full model adds the negative-binomial fair-price gap, posting-rate surprises over six and 24 hours, and the effect on fair price of advancing the count by 10 posts with the remainder distribution held fixed.
- The 22 earlier Friday events and their 111 eligible brackets fit the models and feature scaling. The split uses the event start date of September 4, 2026. Every training outcome completed before the first holdout decision. The held-out Tuesday starts are a separate transfer check with the Friday model held fixed. Some Tuesday and Friday posting windows overlap, so their results are not pooled.
- Each mark is the latest Polymarket history observation in the 15 minutes at or before its cutoff. The cutoffs are 24 hours apart. Both marks must be observed while the contract is open. The main cohort uses a 2–98¢ entry filter applied to the earlier price alone. Four of 79 interior Friday candidates and two of 67 interior Tuesday candidates closed before the target mark and are absent from the complete-case scores. Each event receives equal total weight.
- Historical CLOB price observations do not give contemporaneous bid/ask, liquidity or fills at both decision times. All metrics below describe forecasting error in cents or squared price changes. The analysis did not simulate trading.

## Held-out results

Positive relative R² means lower mean squared error than forecasting zero change. Ordinary centered R², three-week block bootstrap intervals, directional coverage, and a sensitivity score without the interior filter appear in `movement_metrics.json`.

| Test cohort | Forecast | R² relative to zero change | RMSE | MAE |
|---|---|---:|---:|---:|
| Friday, 13 events and 75 brackets | Zero change | 0.000 | 14.03¢ | 10.62¢ |
| Friday | Market features | −0.030 | 14.23¢ | 11.51¢ |
| Friday | Market plus tracker | −0.180 | 15.24¢ | 11.80¢ |
| Tuesday, 11 events and 65 brackets | Zero change | 0.000 | 14.64¢ | 11.20¢ |
| Tuesday | Market features | +0.006 | 14.59¢ | 11.97¢ |
| Tuesday | Market plus tracker | −0.162 | 15.78¢ | 13.17¢ |

The tracker-augmented forecast was worse than zero change on both cohorts. It called the Friday direction correctly on 46.2% of material moves when counting small or flat forecasts as misses. On calls above 0.5¢ it was correct 46.7% of the time. The market-only fit's small Tuesday RMSE improvement came with worse MAE, and all non-baseline relative R² bootstrap intervals cover zero. Including near-zero and near-one entry prices did not improve either fitted model relative to zero change.

`movement_predictions.csv` includes exact timestamped inputs, fitted and zero-change forecasts, and observed changes. All quoted dates are UTC. [Polymarket price history](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history) · [XTracker API](https://xtracker.polymarket.com/docs)
