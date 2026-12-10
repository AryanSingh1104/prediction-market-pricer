# Prediction Market Pricer

Research software for modeling contract settlement probabilities on Kalshi and Polymarket. The data collectors use public APIs, and the project records forecasts and displayed prices for evaluation.

The [performance report](reports/performance.md) contains the December 7 Musk forecasts, the Tuesday-window transfer test, the independent-date Kalshi weather replay, and the historical quote checks. The [initial study](reports/initial-study.md) gives the original four-family benchmark.

The [post-count signal report](reports/post-signal-validation.md) compares Polymarket and Kalshi across tracked accounts, tests the two-hour burst feature, and gives commands for the six-hour live paper recorder and settlement grading.

The [post momentum and $100 paper replay](reports/post-momentum-paper-2026-12-09.md) compares a seven-day growth feature with the clock baseline, measures how archived depth and trading costs affect the results, and gives commands for refreshing public market snapshots.

## Run the tests

Python 3.10 or newer is enough for the pricer, live snapshot and tests. The optional chart generator uses Matplotlib. The macro collector uses curl.

```sh
python3 -m unittest discover -s tests -v
python3 price.py example_distribution.json
```

The pricer accepts masses on a contract's settlement grid and inclusive YES ranges. A contract paying on more than 80°F uses `[81, null]` for whole-degree settlement. Optional bid and ask bands fit a coherent distribution anchored to the input forecast. The reported fair prices reflect an assumed $1 payout unless one is supplied.

## Record a forecast and check it after settlement

```sh
mkdir -p data
python3 sources/tweets/download.py --output data/tweets_history.json
python3 sources/tweets/live.py --output data/musk_live_snapshot.json
python3 sources/tweets/score_snapshot.py data/musk_live_snapshot.json
```

Preserve the original snapshot and rerun the last command after settlement. The recorder stores tracker counts, all predicted brackets, and available CLOB bid/ask, size, and timestamps. The scorer matches the event and condition IDs to Polymarket’s official resolution. An open contract reports `pending`. An incomplete market ladder still gets a model score after settlement.

To grade a paper exit between two previously recorded live books, run `python3 sources/tweets/paper_snapshots.py data/entry.json data/exit.json`. It reports hypothetical ask-to-bid results and leaves unsupported exit marks blank.

## Rebuild the historical comparisons

```sh
python3 sources/tweets/download_transfer.py --input data/tweets_history.json \
    --output data/tuesday_history.json
python3 sources/tweets/validate_tweets.py --friday data/tweets_history.json \
    --tuesday data/tuesday_history.json --output data/transfer_metrics.json
python3 sources/macro/macro_backtest.py --output-dir data
python3 sources/macro/threshold_audit.py data/macro_predictions.csv
python3 sources/tweets/backtest.py --data data/tweets_history.json --output data
python3 sources/tweets/kalshi.py --download --data data/kalshi_tweets_history.json --output data
python3 sources/weather/weather_backtest.py download
python3 sources/weather/weather_backtest.py backtest --output data
python3 normalize.py data --output data/normalized_predictions.csv
python3 matched_backtest.py data/normalized_predictions.csv
```

The [weather replication instructions](sources/weather/WEATHER_REPLICATION.md) explain how to use the original weather fit and fetch disjoint dates. [Macro methods](sources/macro/MACRO.md) and [Musk methods](sources/tweets/TWEETS.md) document inputs and timings. Aggregate results are in [results](results/). Run artifacts and venue archive data stay in the local `data/` directory.

The historical order-book examples also use DuckDB. After generating the original Musk prediction CSV, run `python3 -m pip install duckdb`, then follow the [order-book entry replay](sources/tweets/BOOK_REPLAY.md) and [fixed-exit replay](sources/tweets/ROUNDTRIP.md). The archive’s own license applies to the data.

The [24-hour price movement experiment](sources/tweets/MOVEMENT.md) compares price-history changes against a no-change baseline and documents its training and evaluation cutoffs.
