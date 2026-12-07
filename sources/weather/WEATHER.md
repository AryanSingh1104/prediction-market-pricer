# New York daily-high price model

The Python program retrieves three public archives and scores one bid–ask midpoint per matched Kalshi bracket at 12:00 UTC on each selected New York climate date. New York's NWS climate day begins at 05:00 UTC through the year. The selection keeps complete, exhaustive integer ladders whose rules explicitly name the National Weather Service and whose published numeric settlement values agree with every contract's payout. Weather Company rule text belongs to a separate settlement regime.

## Reproduce

Run with Python 3.10 or newer and internet access. The program uses the Python standard library and public endpoints.

```sh
python3 weather_backtest.py download
python3 weather_backtest.py backtest
```

The public archived candle endpoint is rate-limited. The downloader caches successful responses and can be rerun after a transient failure. A Python installation without a configured trust bundle can point `SSL_CERT_FILE` to the system trust bundle, such as `/etc/ssl/cert.pem` where present on macOS.

The default comparisons sample every third calendar date from January 1, 2026, using `--event-stride 3`, which keeps the API pull manageable and spreads forecast evaluation across weekdays. Use `--event-stride 1` for all eligible dates. Pass identical date and stride options to the download and backtest commands. `--cache` sets the cache directory, and `--output` sets where the program writes the predictions and aggregate metrics.

## Inputs and timing

- Market labels, settlement timestamps, rules, strike bounds and intervals come from Kalshi's public market manifests. Each bid and ask comes from the quote closes of the hourly candle ending at the analysis cutoff. A midpoint requires both a positive YES bid and a YES ask below $1. The bid must be at most the ask. Execution would require additional information about available depth, queue priority and quote age within the hour. The matched set can overrepresent liquid or competitive buckets. [Kalshi market archive](https://docs.kalshi.com/api-reference/historical/get-historical-markets) · [Kalshi candle archive](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks)
- Hourly 2 m temperatures for forecast grid points around Central Park use the Open-Meteo GFS and ECMWF previous-day offset at each valid hour, so each value uses the nominal 24-hour offset. Taking the maximum across the 24 climate hours reconstructs the grid-level daily forecast. The latest nominal model input time is approximately 04:00 UTC on the decision date, leaving an eight-hour margin at the cutoff for model production and publication. The archive provides nominal lead times for the model cycles. [Open-Meteo Previous Runs](https://open-meteo.com/en/docs/previous-runs-api)
- The same-morning adjustment uses KNYC routine METAR readings with valid times from 07:00 UTC until before 11:00 UTC. The one-hour buffer allows for publication latency. The archive records observation valid time. The historical arrival time is inferred from the buffer. An event with fewer than two morning readings uses the unadjusted weather model. [Iowa Environmental Mesonet ASOS](https://mesonet.agron.iastate.edu/request/download.phtml) · [Kalshi weather settlement and climate dates](https://help.kalshi.com/en/articles/13823837-weather-markets)

## Models and scores

The program fits only 2025 dates settled before the first calibration prediction. It freezes the fit across both 2026 periods. January through March calibrates the blend, using outcomes published before the first test cutoff. April onward is the holdout. Sample counts and actual first and last test dates appear in the output JSON.

- `p_climatology` uses recent seasonal highs, weighted by proximity of day of year inside the 2025 training window.
- `p_baseline` averages GFS and ECMWF daily maxima, then adds a fixed mean and standard deviation estimated from settled training errors.
- `p_weather_only` adapts residual bias and spread by time of year and the disagreement between the two forecast models. Shrinkage toward the global residual reduces sensitivity to small samples.
- `p_model` adds one fitted adjustment for the morning discrepancy between archived forecast and station observations. Each fundamental model integrates a Gaussian over integer settlement bins, using half-degree cutoffs. Probabilities across the complete integer ladder sum to one before the quote filter. [Ensemble model output statistics](https://sites.stat.washington.edu/raftery/Research/PDF/gneiting2005.pdf)
- `market_price` is the observed YES midpoint. `p_blend` is a convex combination of the midpoint and the nowcast. The calibration sample picks a single weight on a 0.05 grid. The weight freezes for the holdout.
- Brier score and log loss average over valid brackets inside each climate date and then weight each date equally. When comparing each forecast against the midpoint, the interval uses paired moving blocks spanning approximately a week of sampled observations. The paired analysis preserves the dependence between brackets in the same event.

## Holdout result

The reference run scored 183 two-sided quotes across 41 New York climate dates from April 1 through August 11, 2026. The same-morning update lowered Brier from 0.1647 to 0.1623. The market midpoint scored 0.1395 and the calibration sample selected a 0% model weight for the blend. The nowcast minus midpoint difference was 0.0228 Brier with a paired 95% interval of −0.0033 to 0.0498. Market-minus-model log loss favored the midpoint by 0.1192. This sample covers one station and one historical settlement rule.

## Existing work and a follow-up experiment

Independent prior work found that market-aggregated weather predictions beat the best tested single weather forecast and that a separate observational residual-warming strategy lost money in its own paper replay. The approach here tests a narrower question about whether a simple morning observation update adds information to a lagged two-model forecast. Related products also test timestamped source latency and order-book replay. [Kalshi vs. public products study](https://arxiv.org/abs/2609.23969) · [Preregistered temperature strategy test](https://github.com/anaborne/kalshi-temperature-calibration) · [Weather Latency Lab](https://github.com/lpdanko/weather-latency-lab)

A different experiment could fit a joint station forecast for Central Park and LaGuardia, conditioned on local wind and cloud regimes, then test whether the venue residual survives pricing the difference in stations and measurement methods. Kalshi's historic NYC rule uses Central Park's climate report. A Polymarket contract used LaGuardia's NOAA hourly data, while an earlier one named Weather Underground at LaGuardia. Match on station, report type, day boundary and revision cutoff before comparing ladder prices. [Kalshi archived HIGH terms](https://kalshi-public-docs.s3.amazonaws.com/contract_terms/HIGH.pdf) · [Polymarket September rule](https://polymarket.com/event/highest-temperature-in-nyc-on-september-13-2026) · [Polymarket July rule](https://polymarket.com/event/highest-temperature-in-nyc-on-july-26-2026)
