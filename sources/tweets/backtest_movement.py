#!/usr/bin/env python3
"""Predict a Polymarket Musk bracket's 24-hour change in its recorded YES price."""

import argparse
import csv
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from backtest import EASTERN, HOLDOUT_FROM, PostArchive, clock_shift, iso, predict, range_probability

HOUR = 3600
MARK_AGE_SECONDS = 15 * 60
ENTRY_INTERIOR = (0.02, 0.98)
RIDGE = 0.05
DIRECTION_THRESHOLD = 0.005
MARKET_FEATURES = ("entry_price", "momentum_24h", "momentum_missing")
TRACKER_FEATURES = ("model_market_gap", "posts_6h_surprise", "posts_24h_surprise", "next_10_post_sensitivity")
FEATURES = MARKET_FEATURES + TRACKER_FEATURES
MODELS = ("zero_change", "market_only_ridge", "market_plus_tracker_ridge")


def observed_mark(market, end, lead):
    cutoff = end - lead * HOUR
    if not market["opened"] <= cutoff < market["closed"]:
        return None
    point = market["price_history"].get(str(lead))
    if point is None:
        return None
    timestamp, price = point
    if not cutoff - MARK_AGE_SECONDS <= timestamp <= cutoff or not 0 <= price <= 1:
        raise ValueError(f"{market['token']} invalid {lead}-hour point")
    return timestamp, price


def activity_surprise(archive, issue, hours):
    current = archive.count(issue - hours * HOUR, issue, imported_by=issue)
    past_counts = []
    for week in range(1, 9):
        prior = clock_shift(issue, week)
        past_counts.append(archive.count(prior - hours * HOUR, prior, imported_by=prior))
    return current, current - statistics.median(past_counts)


def construct(data):
    posts = PostArchive(data["posts"])
    rows = []
    coverage = defaultdict(Counter)
    cohort_events = defaultdict(set)
    for event in data["events"]:
        start, end = event["start"], event["end"]
        schedule = datetime.fromtimestamp(start, EASTERN).strftime("%A").lower()
        period = "holdout" if iso(start)[:10] >= HOLDOUT_FROM else "development"
        key = f"{schedule}_{period}"
        cohort_events[key].add(event["slug"])
        issue, exit_cutoff = end - 48 * HOUR, end - 24 * HOUR
        observed, distributions = predict(posts, data["post_start"], start, end, issue)
        distribution = distributions["p_model"]
        posts_6h, surprise_6h = activity_surprise(posts, issue, 6)
        posts_24h, surprise_24h = activity_surprise(posts, issue, 24)
        for market in event["markets"]:
            count = coverage[key]
            count["listed_buckets"] += 1
            if not market["opened"] <= issue < market["closed"]:
                continue
            count["open_at_entry"] += 1
            entry = observed_mark(market, end, 48)
            if entry is None:
                count["missing_entry_mark"] += 1
                continue
            count["with_entry_mark"] += 1
            interior = ENTRY_INTERIOR[0] <= entry[1] <= ENTRY_INTERIOR[1]
            if interior:
                count["interior_with_entry_mark"] += 1
            if not market["opened"] <= exit_cutoff < market["closed"]:
                count["closed_before_exit"] += 1
                if interior:
                    count["interior_closed_before_exit"] += 1
                continue
            exit_point = observed_mark(market, end, 24)
            if exit_point is None:
                count["missing_exit_mark_open"] += 1
                if interior:
                    count["interior_missing_exit_mark_open"] += 1
                continue
            count["matched"] += 1
            if interior:
                count["matched_interior"] += 1
            lag = observed_mark(market, end, 72)
            if lag is None:
                count["matched_without_momentum"] += 1
            fair = range_probability(distribution, observed, market["low"], market["high"])
            ten_more = range_probability(distribution, observed + 10, market["low"], market["high"])
            rows.append({
                "event_id": event["slug"], "condition_id": market["condition_id"], "yes_token": market["token"],
                "bucket": market["label"], "schedule": schedule, "period": period, "inside_entry_range": interior,
                "as_of_utc": iso(issue), "target_cutoff_utc": iso(exit_cutoff),
                "lag_price_timestamp_utc": iso(lag[0]) if lag else None,
                "entry_price_timestamp_utc": iso(entry[0]), "exit_price_timestamp_utc": iso(exit_point[0]),
                "entry_price": entry[1], "exit_price": exit_point[1],
                "observed_change": exit_point[1] - entry[1],
                "momentum_24h": entry[1] - lag[1] if lag else 0.0, "momentum_missing": float(lag is None),
                "tracker_count": observed, "tracker_posts_6h": posts_6h, "tracker_posts_24h": posts_24h,
                "posts_6h_surprise": surprise_6h, "posts_24h_surprise": surprise_24h,
                "model_fair_price": fair, "model_market_gap": fair - entry[1],
                "next_10_post_sensitivity": ten_more - fair,
            })
    return rows, {key: {**counter, "total_events": len(cohort_events[key])} for key, counter in coverage.items()}


def weighted_rows(rows):
    counts = Counter(row["event_id"] for row in rows)
    return [(row, 1 / counts[row["event_id"]]) for row in rows]


def solve(matrix, vector):
    """Solve a small positive-definite ridge system by pivoted elimination."""
    width = len(vector)
    augmented = [list(row) + [value] for row, value in zip(matrix, vector)]
    for pivot in range(width):
        candidate = max(range(pivot, width), key=lambda row: abs(augmented[row][pivot]))
        augmented[pivot], augmented[candidate] = augmented[candidate], augmented[pivot]
        divisor = augmented[pivot][pivot]
        if abs(divisor) < 1e-12:
            raise ValueError("Ridge normal equations are singular")
        augmented[pivot] = [value / divisor for value in augmented[pivot]]
        for row in range(width):
            if row != pivot:
                factor = augmented[row][pivot]
                augmented[row] = [value - factor * source for value, source in zip(augmented[row], augmented[pivot])]
    return [row[-1] for row in augmented]


def fit(rows, fields):
    rated = weighted_rows(rows)
    total = math.fsum(weight for _, weight in rated)
    means = [math.fsum(row[field] * weight for row, weight in rated) / total for field in fields]
    scales = [math.sqrt(math.fsum((row[field] - center) ** 2 * weight for row, weight in rated) / total) or 1
              for field, center in zip(fields, means)]
    design = [[1.0] + [(row[field] - center) / scale for field, center, scale in zip(fields, means, scales)]
              for row, _ in rated]
    weight_y = [(weight / total, row["observed_change"]) for row, weight in rated]
    size = len(fields) + 1
    matrix = [[math.fsum(values[i] * values[j] * weight for values, (weight, _) in zip(design, weight_y))
               + (RIDGE if i == j and i > 0 else 0) for j in range(size)] for i in range(size)]
    vector = [math.fsum(values[i] * weight * y for values, (weight, y) in zip(design, weight_y))
              for i in range(size)]
    coefficients = solve(matrix, vector)
    return {"intercept": coefficients[0], "fields": fields, "means": means, "scales": scales, "coefs": coefficients[1:]}


def forecast(row, fit_result):
    change = fit_result["intercept"] + math.fsum(
        slope * (row[field] - mean) / scale
        for field, mean, scale, slope in zip(fit_result["fields"], fit_result["means"], fit_result["scales"], fit_result["coefs"])
    )
    price = row["entry_price"]
    return max(0.0, min(1.0, price + change)) - price


def sign(value):
    if abs(value) <= DIRECTION_THRESHOLD:
        return 0
    return 1 if value > 0 else -1


def block_interval(errors, seed=20261207):
    if len(errors) < 5:
        return None
    rng = random.Random(seed)
    block_length = 3
    replicates = []
    for _ in range(2000):
        sampled = []
        while len(sampled) < len(errors):
            start = rng.randrange(len(errors))
            sampled.extend(errors[(start + offset) % len(errors)] for offset in range(block_length))
        sampled = sampled[:len(errors)]
        denominator = math.fsum(pair[1] for pair in sampled)
        if denominator > 0:
            replicates.append(1 - math.fsum(pair[0] for pair in sampled) / denominator)
    replicates.sort()
    return [replicates[int((len(replicates) - 1) * q)] for q in (0.025, 0.975)]


def score(rows):
    if not rows:
        return {"matched_rows": 0, "matched_events": 0}
    rated = weighted_rows(rows)
    groups = defaultdict(list)
    for row in rows:
        groups[row["event_id"]].append(row)
    total = len(groups)
    mean_y = math.fsum(row["observed_change"] * weight for row, weight in rated) / total
    sse_zero = math.fsum(row["observed_change"] ** 2 * weight for row, weight in rated)
    sse_centered = math.fsum((row["observed_change"] - mean_y) ** 2 * weight for row, weight in rated)
    materially_moving = {event: [r for r in group if sign(r["observed_change"])]
                         for event, group in groups.items()}
    materially_moving = {event: group for event, group in materially_moving.items() if group}
    results = {
        "matched_rows": len(rows), "matched_events": total,
        "material_move_rows": sum(len(group) for group in materially_moving.values()),
        "material_move_events": len(materially_moving),
        "mean_target_change_cents": mean_y * 100,
        "first_prediction_utc": rows[0]["as_of_utc"], "last_prediction_utc": rows[-1]["as_of_utc"],
        "models": {},
    }
    for model in MODELS:
        sse = math.fsum((row[model] - row["observed_change"]) ** 2 * weight for row, weight in rated)
        mae = math.fsum(abs(row[model] - row["observed_change"]) * weight for row, weight in rated) / total
        relative_errors = [
            (statistics.mean((r[model] - r["observed_change"]) ** 2 for r in group),
             statistics.mean(r["observed_change"] ** 2 for r in group)) for group in groups.values()
        ]
        per_event_sign = [statistics.mean(sign(r[model]) == sign(r["observed_change"]) for r in group)
                          for group in materially_moving.values()]
        direction_calls = [[r for r in group if sign(r[model])] for group in materially_moving.values()]
        conditional_direction = [statistics.mean(sign(r[model]) == sign(r["observed_change"]) for r in group)
                                 for group in direction_calls if group]
        coverage = [len(calls) / len(group) for calls, group in zip(direction_calls, materially_moving.values())]
        results["models"][model] = {
            "r2_vs_zero_change": 1 - sse / sse_zero if sse_zero else None,
            "centered_r2": 1 - sse / sse_centered if sse_centered else None,
            "rmse_cents": math.sqrt(sse / total) * 100,
            "mae_cents": mae * 100,
            "direction_accuracy_on_material_moves": statistics.mean(per_event_sign) if conditional_direction else None,
            "direction_call_coverage_on_material_moves": statistics.mean(coverage) if coverage else None,
            "direction_accuracy_when_called": statistics.mean(conditional_direction) if conditional_direction else None,
            "r2_vs_zero_change_95_percent_block_interval": block_interval(relative_errors),
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("."))
    args = parser.parse_args()
    data = json.loads(args.data.read_text(encoding="utf-8"))
    rows, coverage = construct(data)
    training = [r for r in rows if r["inside_entry_range"] and r["schedule"] == "friday" and r["period"] == "development"]
    holdout = [r for r in rows if r["inside_entry_range"] and r["period"] == "holdout"]
    if max(r["target_cutoff_utc"] for r in training) >= min(r["as_of_utc"] for r in holdout):
        raise ValueError("Training targets must complete before the first test prediction")
    market = fit(training, MARKET_FEATURES)
    full = fit(training, FEATURES)
    for row in rows:
        row["zero_change"] = 0.0
        row["market_only_ridge"] = forecast(row, market)
        row["market_plus_tracker_ridge"] = forecast(row, full)
    results = {
        "target": "YES exit price minus YES entry price, with decision cutoffs 24 hours apart at 48/24 hours before expiry",
        "sources": {
            "market_price_history": "https://docs.polymarket.com/api-reference/markets/get-batch-prices-history",
            "post_data": "https://xtracker.polymarket.com/docs",
        },
        "holdout_from_event_start": HOLDOUT_FROM, "max_mark_age_seconds": MARK_AGE_SECONDS,
        "interior_entry_range": ENTRY_INTERIOR, "ridge": RIDGE, "coverage": coverage,
        "transfer_fetch_exclusions": data["movement_fetch_exclusions"], "training": score(training),
        "fitted_models": {"market_only_ridge": market, "market_plus_tracker_ridge": full},
    }
    for schedule in ("friday", "tuesday"):
        results[f"{schedule}_holdout"] = score([r for r in holdout if r["schedule"] == schedule])
        results[f"{schedule}_holdout_all_matched_sensitivity"] = score(
            [row for row in rows if row["schedule"] == schedule and row["period"] == "holdout"]
        )
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "movement_predictions.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    (args.output / "movement_metrics.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: results[key] for key in ("friday_holdout", "tuesday_holdout")}, indent=2))


if __name__ == "__main__":
    main()
