"""Convert the domain CSV exports to the common matched benchmark schema."""

import argparse
import csv
from pathlib import Path

from matched_backtest import Row, timestamp


FIELDS = tuple(Row.__dataclass_fields__)


def read_csv(path):
    with path.open(newline="") as source:
        return list(csv.DictReader(source))


def normalize(directory):
    for name in (
        "macro_predictions.csv", "weather_predictions.csv", "tweet_probabilities.csv",
        "kalshi_tweet_probabilities.csv",
    ):
        source = directory / name
        if not source.exists():
            continue
        rows = read_csv(source)
        if name == "tweet_probabilities.csv":
            tweet_labels = {}
            for row in rows:
                label = max(timestamp(row["end_utc"]), timestamp(row["market_closed_utc"]))
                event = row["event_id"]
                tweet_labels[event] = max(tweet_labels.get(event, label), label)
        for row in rows:
            output = {key: row.get(key) for key in FIELDS}
            if name == "macro_predictions.csv":
                output.update(
                    horizon="24h before archived close", contract_id=row["ticker"],
                    label_at=row["settled_at"], period="holdout",
                )
            elif name == "weather_predictions.csv":
                output.update(
                    venue="kalshi", family="nyc_central_park_daily_high",
                    horizon="12:00 UTC on target day", contract_id=row["ticker"],
                    label_at=row["settlement_ts"], period={
                        "calibration": "development", "test": "holdout",
                    }[row["split"]],
                )
            elif name == "tweet_probabilities.csv":
                age = None
                if row["market_price_time_utc"]:
                    age = (
                        timestamp(row["as_of_utc"]) - timestamp(row["market_price_time_utc"])
                    ).total_seconds()
                output.update(
                    family="musk_weekly_posts", horizon=f'{row["horizon_hours"]}h to window end',
                    as_of=row["as_of_utc"], label_at=tweet_labels[row["event_id"]].isoformat(),
                    price_age_seconds=age,
                )
            else:
                output.update(
                    family="musk_weekly_posts", horizon=f'{row["horizon_hours"]}h to window end',
                    as_of=row["as_of_utc"], label_at=row["settlement_utc"], period="holdout",
                )
            yield output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory with the domain forecast CSVs")
    parser.add_argument("--output", type=Path, default=Path("normalized_predictions.csv"))
    args = parser.parse_args()
    rows = list(normalize(args.directory))
    if not rows:
        raise SystemExit("No domain forecast CSVs found")
    with args.output.open("w", newline="") as result:
        writer = csv.DictWriter(result, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows):,} forecast rows to {args.output}")


if __name__ == "__main__":
    main()
