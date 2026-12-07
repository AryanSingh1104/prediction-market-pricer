# Musk quote entry-and-exit replay

This uses the frozen YES entries from the six-event Polymarket Musk quote pilot. Each hypothetical entry is at the 24-hour YES ask. The scheduled exit is 18 hours later, six hours before the published counting window ends. The same 2¢ minimum fee-adjusted entry gap and one YES candidate per strategy and event apply. No exit rule uses the final bucket outcome.

For still-open contracts, the sell-side check finds the last YES bid received at or before the scheduled exit, with tape event time also at or before that cutoff. It requires a positive, uncrossed bid, age of at most 120 seconds, and reconstructed displayed depth of at least five shares. The replay charges the illustrative Culture fee at each side's quoted price, using 0.01 × price × (1 − price) per share, rounded to five decimals. If the contract has closed, the bid is too small, or the quote is unavailable, there is no simulated sale. Its entry cost stays in the ledger and its observed settlement is used instead. The comparison normalizes each entry to one share. Actual execution, quote persistence after the cutoff, and order-size or notional requirements at submission are outside this historical replay. [Pendulum Flow V3.1 format and license](https://archive.pendulumflow.com/formats/v3.1) · [Polymarket fees](https://docs.polymarket.com/trading/fees)

| Entry probability | Entries | Qualified exit quotes | Failed exits | Net on quoted exits | Full cohort, exit or settle | Full cohort, hold to settlement |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 80% midpoint + 20% domain model | 2 | 0 | 2 | — | −0.12617 | −0.12617 |
| Unblended domain model | 6 | 3 | 3 | +1.13984 | +0.99145 | +1.47539 |

The values are sums of per-share payoffs in USDC. Both blend selections stopped trading before the planned exit and settled NO. Under the raw model, two stopped trading early and a third had only 0.49 shares displayed at its 0.002 bid. Those three fallback settlements lost 0.14839 USDC in total. The three qualified exit quotes were 0.514–6.543 seconds old. A 0.070 entry and 0.108 exit on November 5–6 yielded a simulated gain even though that bucket eventually settled NO. The largest gains in the replay were concentrated in two weeks.

## Reproduce

Use Python 3.10 or later, DuckDB 1.4.2 and curl. Run this command with the archived-book entry results, the original Polymarket model snapshots, and the companion history of YES token identities. Place `replay_books.py` from the entry pilot beside `roundtrip.py` in a standalone distribution.

```bash
python3 roundtrip.py \
  --entry /path/to/book_replay_metrics.json \
  --predictions /path/to/tweet_probabilities.csv \
  --history /path/to/tweets_history.json \
  --cache cache --output .
```

After verifying four relevant hourly files against the public manifest checksums, the script writes a JSON ledger and a derived position CSV. The JSON includes exact source links and hashes. Archive license is CC BY-NC 4.0. [Archive attribution](https://archive.pendulumflow.com/credits)
