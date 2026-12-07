# Prediction Market Pricer Performance on December 7 2026

The Musk model sometimes improves probability estimates. It has yet to show a repeatable market advantage in probability scores, 24-hour price changes or trading after costs. The strongest forecast result is a small improvement in six-hour winner log loss on both weekly schedules. The broader scores disagree, and the separate-date weather replay favors Kalshi’s midpoint.

## Prediction targets and features

| Target | Inputs known at the decision time | Baseline and score |
|---|---|---|
| Which bracket ultimately pays $1 | Posts imported by XTracker, time left, recent posting pace, historical same-clock counts and the available market ladder | Same-time exchange benchmark. Use categorical Brier, winner log loss, calibration and favorite hit rate. |
| Change in the YES price over the next 24 hours | Entry price, lagged momentum, count-model gap to the entry price and posting-activity surprises | No price change. Use out-of-sample R² relative to that baseline, RMSE and MAE in cents. |
| Payoff from buying a share or exiting early | Model probabilities or expected future bid, current ask, quote age, displayed depth, and fee assumptions | No trade. Measure per-share net payoff, missing exits and the distribution across independent events. |

For 0/1 settlement, Brier is the mean squared error between probabilities and outcomes. On the same binary rows, ordinary R² with a constant base-rate reference rescales the same squared error and gives the same model ranking. **Brier skill against the exchange** gives a more relevant comparison here: 1 minus model Brier divided by market Brier. Log loss reveals whether the model puts dangerously little probability on things that happen. Ranked probability score, also reported in the results, credits near misses on an ordered count ladder. For continuous price movement, the out-of-sample R² here uses zero price change as its benchmark. Negative values mean the model had higher squared error than that baseline. A bracket already trading near 95¢ can be easy to classify correctly and still offer little value at its ask. [Proper scoring rules](https://doi.org/10.1198/016214506000001437) · [Out-of-sample return evaluation](https://academic.oup.com/rfs/article-abstract/21/4/1509/1567518)

## Musk contracts this week

At **4:01 PM Central on December 7**, the December 5–7 event was final. **115–139 won, with 125 posts** on XTracker. The weekly windows below were still open. A listed price can move considerably while the count window is open. [Settled Polymarket event](https://polymarket.com/event/elon-musk-of-tweets-december-5-december-7-2026)

| Polymarket window | Official count | Model forecast | Exchange book |
|---|---:|---|---|
| Dec 1–8, ends Tue 11 a.m. CT | 342 | 360-379 leads at 53.3%. Central 80% range 353–386. | 360-379 leads at 43.1–44.5¢ bid–ask. |
| Dec 4–11, ends Fri 11 a.m. CT | 221 | 320-339 leads at 20.1%. Central 80% range 300–402. | 380-399 leads at 15.2–15.7¢ bid–ask. |
| Dec 7–9, ends Wed 11 a.m. CT | 27 | 65-89 leads at 43.5% | 90-114 leads at 32–33¢ bid–ask. |

The December 4–11 forecast was issued about 91 hours before the window ended, beyond the 6–72 hour tested range. The December 7–9 event is shorter than the weekly validation window. The monthly tracker showed 364 posts and the 1,400+ book was 65–68¢. The weekly model did not issue a monthly forecast. [December 2026 monthly market](https://polymarket.com/event/elon-musk-of-tweets-december-2026)

XTracker is the primary settlement source named by these Polymarket contracts. Main-feed posts, quote posts, reposts, and qualifying main-feed replies count under the rule. The official tracker total matched the timestamp-filtered reconstruction for the windows above. Kalshi’s `KXELONTWEETS` market listing returned zero contracts at the snapshot. Worm lists a Dec 7–9 contract with the same XTracker basis and can source market activity from connected venues, so it adds a view of the market rather than an independent settlement count. [XTracker](https://xtracker.polymarket.com/user/elonmusk) · [Polymarket December 1–8](https://polymarket.com/event/elon-musk-of-tweets-december-1-december-8-2026) · [Polymarket December 4–11](https://polymarket.com/event/elon-musk-of-tweets-december-4-december-11-2026) · [Polymarket December 7–9](https://polymarket.com/event/elon-musk-of-tweets-december-7-december-9-2026) · [Kalshi market listing](https://external-api.kalshi.com/trade-api/v2/markets?series_ticker=KXELONTWEETS) · [Worm December 7–9](https://www.worm.wtf/event/elon-musk-of-tweets-december-7-december-9-2026) · [Worm’s market sources](https://www.worm.wtf/learn/leveraged-prediction-markets)

## Musk backtest against the market

The new comparison uses 11 Tuesday-to-Tuesday windows from September 8 through December 1 and the historical 13-Friday comparison. Each cohort contains nonoverlapping weekly windows. The two cohorts overlap in calendar time and share Musk’s underlying posting behavior. The Tuesday evaluation tests transfer across contract schedules. It does not establish independent replication. Market-calibration parameters were selected using 22 earlier Friday windows, ending before September 5. The 80/20 market and count-model weight was frozen. All 11 Tuesday and 13 Friday events could be scored for every tested horizon.

At each cutoff the program compares whole outcome ladders. The market benchmark renormalizes archived price observations and sets brackets below the already-imported tracker count to zero. It requires a recent price for every still-feasible bracket. Observations were 8–53 seconds before the target cutoff, from a history endpoint requested at one-minute fidelity. They are forecasting marks. The historical order-book replay below uses a separate source. [Polymarket batch price history](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history) · [Proper scoring rules](https://sites.stat.washington.edu/people/raftery/Research/PDF/Gneiting2007jasa.pdf)

| Cohort and lead | Events | Market Brier | 80/20 Brier | Market log loss | 80/20 log loss |
|---|---:|---:|---:|---:|---:|
| Friday, 72 h | 13 | 0.8791 | 0.8741 | 2.3873 | 2.3993 |
| Friday, 24 h | 13 | 0.7423 | 0.7330 | 1.4239 | 1.4311 |
| Friday, 6 h | 13 | 0.4135 | 0.4052 | 0.7990 | 0.7862 |
| Tuesday, 72 h | 11 | 0.7645 | 0.7689 | 1.6242 | 1.6140 |
| Tuesday, 24 h | 11 | 0.7793 | 0.7617 | 1.6023 | 1.5438 |
| Tuesday, 6 h | 11 | 0.4744 | 0.4782 | 0.7485 | 0.7271 |

The Tuesday 24-hour blend improved both scores, with a paired 95% interval for the log-loss difference of **−0.1249 to +0.0042**. At six hours, the blend improved log loss on both schedules, while the Tuesday Brier score worsened from **0.4744 to 0.4782**. The market favorite won **7 of 11** Tuesday six-hour events and the blend favorite won **6 of 11**. The Tuesday six-hour log-loss difference interval was **−0.0711 to +0.0208**. Short samples, several comparisons, and overlapping calendars limit confidence in these differences. The market-only temperature calibration worsened both scores at all three Tuesday horizons. The historical analog model sometimes improved a score, with no consistent gain over the simpler blend.

## Blend weights and overfitting

The original 25% weight was a conservative baseline picked before its historical comparison. It was a heuristic. This follow-up compares weights from 0% to 100% and separately selects a weight using only the 22 earlier Friday development events. The development data favor **100% model at both 24 and six hours**. At 24 hours that choice worsens Friday holdout log loss from **1.4239 to 2.4572**, even though it improves Tuesday log loss from **1.6023 to 1.5082**. Six-hour Friday scores also worsen materially at 100%. Development tuning picked an unstable weight.

| Cohort and lead | 0% model | 20% model | 25% model | 50% model | 100% model |
|---|---:|---:|---:|---:|---:|
| Friday, 24 h log loss | 1.4239 | 1.4311 | 1.4361 | 1.4802 | 2.4572 |
| Friday, 6 h log loss | 0.7990 | 0.7862 | 0.7854 | 0.7945 | 1.1301 |
| Tuesday, 24 h log loss | 1.6023 | 1.5438 | 1.5332 | 1.4979 | 1.5082 |
| Tuesday, 6 h log loss | 0.7485 | 0.7271 | 0.7235 | 0.7129 | 0.7285 |

The best-looking weight varies between schedules and horizons. Picking it after seeing this table would turn these comparisons into tuning data. A useful follow-up would predeclare one candidate, one horizon and one nonoverlapping weekly cohort. Keep whole events together in paired chronological blocks and report the effect and interval. With only 11 Tuesday weeks, the pilot variation implies roughly 61 independent weeks to detect a 0.02 absolute Brier gain at 80% power under an optimistic one-sided normal approximation. That is a planning illustration. Serial dependence, multiple comparisons and uncertainty in the pilot variance matter. [Dependent predictive-accuracy tests](https://doi.org/10.1080/07350015.1995.10524599) · [Multiple testing with dependence](https://www.ssc.wisc.edu/~bhansen/718/RomanoWolf2005.pdf)

## 24 Hour Price Movement

The target is the change in observed YES price from 48 hours to 24 hours before the weekly count window ends. The data pull matched 1,178 bracket observations across 67 weekly events before the primary active-price filters. Both fitted ridge models used only 22 earlier Friday weeks. The full model added the negative-binomial fair-value gap, recent tracker-pace surprises, and sensitivity to ten extra posts. The primary test uses 75 earlier-to-later price pairs across 13 Friday weeks and 65 across 11 Tuesday weeks, weighted equally by event. Some brackets ended early and had no price at the second cutoff. The paper exit analysis tracks such cases separately.

| Test | No-change RMSE | Market-only RMSE / R² | Market + tracker RMSE / R² |
|---|---:|---:|---:|
| Friday | 14.03¢ | 14.23¢ / -0.030 | 15.24¢ / -0.180 |
| Tuesday | 14.64¢ | 14.59¢ / +0.006 | 15.78¢ / -0.162 |

The market-only Tuesday fit improved RMSE by about 0.04¢ while worsening MAE from 11.20¢ to 11.97¢. Paired block intervals include zero. These are price-history changes. The executable side of the market is assessed in the order-book replays.

## Archived bid and ask replay

The replay recovered all 103 active bracket quote records for six Friday events, with 44 interior, timely two-sided quotes used for scoring. On these matched brackets the midpoint scored **0.11773 Brier**, the unblended model **0.10591**, and the 80/20 midpoint/model blend **0.11363**. Both paper entries based on the blend lost. The book was sampled 24 hours before the count window ended. [Pendulum Flow V3.1 archive](https://archive.pendulumflow.com/formats/v3.1)

The paper policy picked at most one YES per event with a model edge of at least 2¢ after a fee assumption. The planned exit was 18 hours later at the available YES bid and sufficient displayed depth. When the planned exit was unavailable, the position stayed in the ledger at its observed settlement. Fees were charged on both quoted legs where applicable, using a fixed illustrative 1% coefficient applied to price × (1 − price). Payoffs are expressed on a one-share basis and use displayed quotes.

| Forecast used to enter | Paper entries | Qualified exits | Exit or settle per-share payoff, summed | Hold-only payoff, summed |
|---|---:|---:|---:|---:|
| 80/20 blend | 2 | 0 | −$0.12617 | −$0.12617 |
| Unblended model | 6 | 3 | +$0.99145 | +$1.47539 |

Both blended entries stopped trading before the scheduled exit and settled NO. The positive unblended result was concentrated in two weeks. Six weeks and simulated fills are insufficient to establish that the strategy would make money.

**Live paper wiring check.** Two recorded December 7 books let the paper tool mark the December 7–9 65–89 bracket from a **21¢ buy ask at about 3:47 p.m.** to a **20¢ sell bid around 4:01 p.m. Central**. The assumed after-fee result was **−1.33¢ per share**. The entry model showed about **+4¢ of expected value if held to settlement**. That expected payout does not forecast the next bid. The short window and brief holding period mean this was a test of the live capture and exit calculation, separate from the strategy backtest. [Polymarket fee schedule](https://docs.polymarket.com/trading/fees)

For a share held to settlement, expected value is model YES probability minus the buy ask and entry fee. For an early exit it is the expected future executable bid, less exit fees, minus the current ask and entry fees. A position that cannot exit needs an explicit fallback and remains in performance totals.

## Kalshi weather and macro

**Weather.** Holding the model and training fit fixed, the second replay scored 163 real Kalshi quote observations across 37 previously unused NYC dates. The weather model with morning observations scored **0.1686 Brier** and Kalshi’s midpoint **0.1290**. The paired difference was **+0.0396**, with a 95% interval from **+0.0200 to +0.0606**. The independent forecast improved from 0.1730 when the morning update was added, while the original calibration still favored zero independent-model weight. This is a same-city test on different dates. Forecast publication times are approximated using source timestamps and buffers. [Kalshi historical candles](https://docs.kalshi.com/api-reference/historical/get-historical-market-candlesticks) · [Seven-city comparison](https://arxiv.org/abs/2609.23969) · [Public weather bot backtest](https://github.com/mifisher/kalshi-weather-bot)

**Claims, gasoline, and diesel.** The original standalone models trailed matched Kalshi midpoints. A follow-up audit fit nonincreasing prices across cumulative strikes, weighting tighter quotes more. It corrected inversions in 3 of 45 eligible claims ladders and 2 of 23 gasoline ladders. The repair improved claims Brier from **0.15907 to 0.15784** on the same audit sample and made almost no difference to gasoline. Diesel showed zero inversions in three eligible events. This is a coherence adjustment to a quote, with the original data and no independent after-cost result. [Federal Reserve macro market study](https://www.federalreserve.gov/econres/feds/kalshi-and-the-rise-of-macro-markets.htm)

## Research methods tested

- [NicheRadar](https://github.com/DJKuuki/NicheRadar) documents negative-binomial count pricing, exact XTracker identity matching, and a quote-aware paper log. This project tests a clock-matched version with archived import times and records an immutable forecast for later scoring.
- Temperature scaling is useful in some prediction settings, and prediction-market calibration varies by domain and horizon. The local test applied one power per horizon to market probabilities and compared it against the unadjusted normalized ladder. The alternative count model used ideas from ensemble dressing, smoothing several observed same-clock outcomes and retaining negative-binomial tail mass. [Temperature scaling paper](https://proceedings.mlr.press/v70/guo17a.html) · [Prediction-market calibration code](https://github.com/namanhzz/prediction-market-calibration) · [Analog ensemble paper](https://journals.ametsoc.org/abstract/journals/mwre/139/6/2010mwr3542.1.xml)
- The open-source weather and exchange replays show why a better forecast is only part of the test. Spreads, depth, timing and fees can absorb small gains. A separate Kalshi live study reported encouraging returns for its own strategy and event selection, with a large contribution from a handful of trades. Those results apply to the strategy it tested. [Open exchange replay](https://github.com/RasmusCodes/prediction-markets) · [Kalshi live pilot](https://arxiv.org/abs/2607.06166) · [Polymarket fee schedule](https://docs.polymarket.com/trading/fees)

## Forward test

The December 7 snapshot freezes the count model and quotes before official resolution. The settlement scorer uses the saved event and bracket IDs and produces Brier, log loss, and favorite hits once each window resolves. A market comparison appears only if the original snapshot held a complete, fresh ladder. Re-snapshot new weekly events at 24 and 6 hours, save each version, and record book depth and actual fee schedules before comparing a hypothetical fill at the ask. Use the same rule across weeks and report losses and skips along with wins. Keep evaluating the pricing and execution decisions on future outcomes.

Start the next feature test with remaining hours by weekday, holidays and weekends, then add Tesla earnings and publicly announced SpaceX launch or scrub windows as separate experiments. These are candidates for incremental signal. Store the announcement or update timestamp and when it first entered the system. A calendar backfilled with actual launch times would leak information into earlier forecasts. Compare each addition with the same-clock count model and the exchange on the same events. Order-book depth and lagged imbalance are reasonable price-movement candidates. Evidence for short-term price impact in equities does not establish a 24-hour prediction-market signal. [Federal holiday calendar](https://www.opm.gov/policy-data-oversight/pay-leave/federal-holidays/) · [Tesla investor events](https://ir.tesla.com/) · [Dated NASA launch reschedule](https://www.nasa.gov/blogs/spacestation/2026/02/09/nasa-spacex-adjust-crew-12-launch-date-due-to-weather/) · [Order flow research](https://arxiv.org/abs/1011.6402)
