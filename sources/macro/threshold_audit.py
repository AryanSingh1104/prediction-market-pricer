"""Test whether enforcing ordered probabilities improves Kalshi macro quotes."""

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean


def monotone_decreasing(probabilities, weights):
    if len(probabilities) != len(weights) or any(w <= 0 for w in weights):
        raise ValueError("Each probability needs one positive weight")
    blocks = []
    for probability, weight in zip(probabilities, weights):
        blocks.append((1, probability * weight, weight))
        while len(blocks) > 1:
            n_left, total_left, weight_left = blocks[-2]
            n_right, total_right, weight_right = blocks[-1]
            if total_left / weight_left >= total_right / weight_right:
                break
            blocks[-2:] = [(n_left + n_right, total_left + total_right, weight_left + weight_right)]
    return [total / weight for size, total, weight in blocks for _ in range(size)]


def scores(probabilities, outcomes):
    brier = mean((p - y) ** 2 for p, y in zip(probabilities, outcomes))
    log_loss = mean(-math.log(max(1e-6, p if y else 1 - p))
                    for p, y in zip(probabilities, outcomes))
    return brier, log_loss


def audit(path):
    events = defaultdict(lambda: defaultdict(list))
    with path.open(newline="") as source:
        for row in csv.DictReader(source):
            if not row["market_price"]:
                continue
            if row["strike_type"] not in ("greater_or_equal", "greater"):
                raise ValueError("Expected cumulative above-threshold contracts")
            events[row["family"]][row["event_id"]].append(row)
    results = {}
    for family, by_event in sorted(events.items()):
        before, after = [], []
        broken = largest = compared = 0
        for ladder in by_event.values():
            if len(ladder) < 2:
                continue
            ladder.sort(key=lambda r: (float(r["strike"]), r["strike_type"] == "greater"))
            prices = [float(r["market_price"]) for r in ladder]
            weights = [1 / max(.02, float(r["ask"]) - float(r["bid"])) for r in ladder]
            outcomes = [int(r["outcome"]) for r in ladder]
            if any(a < b for a, b in zip(outcomes, outcomes[1:])):
                raise ValueError("Observed outcomes contradict ordered threshold rules")
            fitted = monotone_decreasing(prices, weights)
            largest = max(largest, max(b - a for a, b in zip(prices, prices[1:])))
            broken += any(b - a > 1e-9 for a, b in zip(prices, prices[1:]))
            compared += len(prices)
            before.append(scores(prices, outcomes))
            after.append(scores(fitted, outcomes))
        if before:
            results[family] = {
                "events": len(before), "markets": compared, "nonmonotone_events": broken,
                "max_midpoint_inversion": largest,
                "raw_midpoint_brier": mean(row[0] for row in before),
                "ordered_brier": mean(row[0] for row in after),
                "raw_midpoint_log_loss": mean(row[1] for row in before),
                "ordered_log_loss": mean(row[1] for row in after),
            }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(audit(args.predictions), indent=2) + "\n"
    if args.output:
        args.output.write_text(result)
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
