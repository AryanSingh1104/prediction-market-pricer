# Archived Polymarket Musk quote replay

This checks the existing 24-hour Musk count forecasts on all six active Friday windows with forecast cutoffs from October 27 through December 3, 2026. The cutoff was 16:00 UTC October 29 and 17:00 UTC November 5, 12, 19, 26 and December 3. The odds and displayed sizes come from archived Polymarket market-channel messages recorded by Pendulum Flow. [Pendulum Flow V3.1 format and license](https://archive.pendulumflow.com/formats/v3.1)

At each cutoff the replay takes the latest visible YES-token bid and ask from original `best_bid_ask` or `price_change` records in the preceding hourly pop-culture partition. The venue and receive times must be at or before the cutoff. Both prices must be interior, the bid cannot exceed the ask, and the quote cannot be older than 120 seconds. The latest ask size is reconstructed at the selected level from earlier same-token book snapshots and absolute size updates in the partition. It represents displayed size as the recorder saw it. Fees use the conservative illustrative culture formula of 0.01 × price × (1 − price) for one share, rounded to five decimal places. Historical results hold that scenario fixed across the six windows. Archived quote depth and a settlement payoff do not establish a fill. [Polymarket fee documentation](https://docs.polymarket.com/trading/fees)

## Result

All 103 active buckets returned a historical quote record. The matched scoring sample contains 44 valid interior quote pairs and gives every event equal weight. The oldest accepted quote was 32.711 seconds before its cutoff. All 44 valid quote pairs had reconstructed ask size of at least one share.

| Price estimate | Brier | Log loss | YES signals | Modeled net per one-share signal, summed |
| --- | ---: | ---: | ---: | ---: |
| Bid–ask midpoint | 0.117730 | 0.374394 | — | — |
| 80% midpoint + 20% domain model | 0.113626 | 0.361718 | 2 | −$0.12617 |
| Domain model | 0.105905 | 0.343310 | 6 | +$1.47539 |

The frozen quote scenario selects at most one YES per event, choosing the largest probability excess over the YES ask and fee, with a minimum 2¢ net gap and at least one displayed share. The blend's two selected buckets lost. The domain model's six signals won twice. Current public market metadata lists a five-share order minimum for the selected contracts. Each selected ask displayed at least five shares. The payoff figures use one share as the unit of comparison. The two winning events drove the raw model's positive simulated result. These six events provide an exploratory check and do not establish a repeatable edge.

## Reproduce

Use Python 3.10 or later, DuckDB 1.4.2, curl, the prior Musk forecast CSV, and its accompanying history JSON with YES token IDs. From this folder run:

```bash
python3 replay_books.py \
  --predictions /path/to/tweet_probabilities.csv \
  --history /path/to/tweets_history.json \
  --cache cache --output .
```

The command fetches only the relevant hourly pop-culture partitions and verifies their SHA-256 checksums against their public manifests. It writes a derived CSV and JSON with quote selection and exact source URLs, manifest generations, and file digests. The raw files are CC BY-NC 4.0. [Archive attribution](https://archive.pendulumflow.com/credits)
