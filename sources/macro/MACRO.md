# Weekly macro pricing on Kalshi

The three pilot series are **US regular gasoline** (`KXAAAGASW`), **US retail diesel** (`KXDIESELW`) and **seasonally adjusted initial jobless claims** (`KXJOBLESSCLAIMS`). The fuel contracts use AAA values. The labor contract uses the first official Department of Labor release. Distinct older contracts used EIA fuel data. Using a historical EIA series as the settlement label for the AAA contracts would measure a different outcome. [Kalshi gasoline contract](https://assets.kalshi.com/contract_terms/AAAGAS.pdf) · [Kalshi weekly diesel market](https://kalshi.com/markets/kxdieselw/diesel-price-week/kxdieselw-26dec14) · [Kalshi jobless claims contract](https://assets.kalshi.com/contract_terms/JOBLESS.pdf) · [DOL release archive](https://oui.doleta.gov/unemploy/claims_arch.asp)

## Replay

Run `python3 macro_backtest.py --output-dir . --cache-dir macro_cache` from this directory. Python 3.10 or newer and curl are required. This calls public Kalshi market and candle endpoints and stores a local replay cache. Once populated, rerun with `--offline` using the same cache. The derived CSV is included so the scores can be audited without network access. Use a fresh cache when extending the end date. [Current candles](https://docs.kalshi.com/api-reference/market/get-market-candlesticks) · [Historical candles](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks)

- Dates default to January 1 through December 7, 2026, with data as early as January 2025 for warm-up. Each event needs eight prior published numerical settlements before scoring. The diesel series started in August 2026 and therefore has a short score window.
- Each prediction uses the previous whole UTC hourly boundary at least 24 hours before the earliest archived close for its series event. A contract has to have opened by that boundary. The replay uses as-of exchange settlement times to gate every past observation and every residual update. Archival close times do not establish when any historical schedule changes were announced.
- The model and baseline use the exchange's reported numerical settlement value. The target comes from the recorded binary result and must agree with the numerical result and strike rules. The selection takes the middle five eligible strikes on the open ladder. Invalid and non-numerical settlements are excluded.
- The exchange benchmark is the midpoint of valid two-sided hourly YES candle closing quotes ending exactly at the as-of cutoff. Market rows are unavailable if either side is absent or a boundary value. Candle closes carry no order sizes. These are probability forecasts and quote comparisons. A midpoint score measures calibration and discrimination, while realized trading profit would require depth, placement and execution assumptions.
- Lower Brier and logarithmic scores are better. Give each event equal weight and keep strikes from one event together in uncertainty estimates. Model formulas were specified for this exploratory pass. An untouched forward evaluation is still needed.

## Pricing models

The baseline centers a Gaussian distribution on the latest settled weekly value. The jobless model combines 40% latest advance print with 60% of the median of the last four advance prints. Residual scale uses recent forecast errors that were already observable at the historical cutoff. A broad normal component captures occasional large errors, and the strike computation reflects the $0.0001 fuel and 1,000-claim print grids. Both the model and baseline share a scale prior early in each series.

The gasoline model uses the latest already settled daily AAA national regular gasoline value and a damped short-term price trend as a bridge to the weekly print. The diesel model starts with last week's diesel settlement and adds 75% of the available gasoline change since that week. The 75% coefficient is a heuristic. Test this specific proxy, its absence on some weeks, and a separately timestamped retail diesel input as individual ablations.

## Research directions

- A fuel extension could estimate asymmetric retail pass-through of wholesale RBOB and ULSD moves, with separate coefficients by horizon, direction and holiday. Train on historical inputs with documented release timestamps and predict the specific AAA print. The wholesale-to-retail asymmetry has empirical precedents. [Borenstein, Cameron and Gilbert](https://www.nber.org/papers/w4138) · [EIA pump-price components](https://www.eia.gov/petroleum/gasdiesel/pump_methodology.php)
- A labor extension could use pseudo-real-time first-release vintages to estimate calendar-specific errors, then measure incremental gains from claimant search terms or lagged state data. Current revised histories can misstate what was known at the forecast boundary. Search data has documented signal and should be archived as collected before validation. [Google researchers on predicting initial claims](https://research.google/blog/predicting-initial-claims-for-unemployment-benefits/) · [ALFRED vintages](https://fred.stlouisfed.org/docs/api/fred/alfred.html)
- A contract-specific hypothesis is to test the previous daily AAA print before and after its publication and measure how quickly the weekly gasoline ladder absorbs it. Restrict comparisons to a fixed set of quote freshness, spread and listing-age rules. Compare to a market-only baseline and hold the gain threshold fixed for a later chronological holdout. Any apparent gain could reflect stale or sparse quotes.

## Backtest result

The replay produced 502 eligible contract probabilities across 104 events. The table uses the 269 contracts with a valid exchange quote and gives each event equal weight.

| Series | Quote-matched events / contracts | Candidate Brier | Persistence Brier | Kalshi midpoint Brier |
| --- | ---: | ---: | ---: | ---: |
| Initial jobless claims | 46 / 179 | 0.1770 | 0.1808 | 0.1559 |
| US regular gasoline | 30 / 83 | 0.1915 | 0.3221 | 0.0462 |
| US retail diesel | 3 / 7 | 0.2580 | 0.2942 | 0.0618 |

The daily gasoline bridge improved on weekly persistence. Kalshi midpoints scored better on these matched rows in all three series, and the diesel comparison includes just three independent release events. The claims model's log loss was 0.5335 against 0.4833 for Kalshi, gasoline's was 0.5587 against 0.1794, and diesel's was 0.7085 against 0.2021.
