# New York weather replication

The first New York weather comparison used every third calendar date beginning January 1, 2026. This replication shifts the same schedule forward one day and evaluates the disjoint outcome dates from April onward. The script checks the dates against the entire original quoted sample.

The underlying contracts, model, 12:00 UTC decision time, station and measurement rules are identical to the original. The program reproduces the fit using only the original 2025 training dates and checks its saved parameters. The original January–March calibration assigned the model zero weight in the quote blend, and the replication keeps that weight.

The input filter requires an exhaustive Central Park National Weather Service daily climate ladder and matching payout labels. The price comparison uses actual two-sided bid/ask candle closes at the fixed decision hour. Day-level weights and paired moving-block intervals follow the original method. The replication dates sit alongside the first sample in the same calendar period and city. That tests sensitivity to the date selection while leaving cross-city and settlement-source generalization open. Hourly candle closes support a probability comparison. Exact quote age, displayed size and fills require separate records. The forecast and observation archives identify nominal lead and valid times. Their actual first-publication times remain approximate. [Kalshi historical candles](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks) · [Kalshi weather settlement](https://help.kalshi.com/en/articles/13823837-weather-markets)

## Results

The replication scored 163 matched contract quotes across 37 new weather dates from April 5 to August 12, 2026. The eligible sample had 228 contracts across 38 dates.

| Forecast | Brier | Log loss |
| --- | ---: | ---: |
| Seasonal climatology | 0.2046 | 0.6730 |
| GFS and ECMWF with fixed residuals | 0.1798 | 0.5923 |
| Weather model with varying forecast uncertainty | 0.1730 | 0.5695 |
| Weather model with morning observations | 0.1686 | 0.5437 |
| Kalshi midpoint | 0.1290 | 0.3942 |

The updated weather model's Brier score was 0.0396 higher than the midpoint's. The paired 95% interval was +0.0200 to +0.0606. Adding morning observations lowered the weather model’s score by 0.0044, with a paired interval for the change of −0.0093 to +0.0017. The blend repeated the midpoint because it carried forward the original calibration's zero model weight.

## Reproduce

Use Python 3.10 or newer and the files from the original pricing package. From the directory containing this Markdown file and the replication script, set `PRICING_PACKAGE` to the absolute path of the unzipped original package.

```sh
run_weather_replication() {
    python3 replicate_weather.py "$1" \
        --original-model "$PRICING_PACKAGE/sources/weather/weather_backtest.py" \
        --original-metrics "$PRICING_PACKAGE/data/weather_metrics.json" \
        --original-predictions "$PRICING_PACKAGE/data/weather_predictions.csv" \
        --fundamentals-cache ./weather-fundamentals-cache \
        --quotes-cache ./weather-quotes-cache \
        --output ./weather-replication-results
}
run_weather_replication download
run_weather_replication score
```

The downloader can also reuse the original weather fundamentals cache. It retrieves only the replication-date candles and keeps successful responses between runs.
