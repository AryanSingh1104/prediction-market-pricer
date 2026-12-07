#!/usr/bin/env python3
"""Price and backtest Polymarket Musk post-count buckets using public archives."""

import argparse
from bisect import bisect_left
from collections import defaultdict
import csv
import json
import math
import random
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
DAY = 86400
HOLDOUT_FROM = "2026-09-04"
MAX_COUNT = 3000
EPSILON = 1e-6
MODELS = ("p_baseline", "p_clock_nb", "p_model", "market_price", "p_blend")


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


class PostArchive:
    def __init__(self, posts):
        self.posts = sorted(posts)
        self.created = [created for created, _ in self.posts]

    def count(self, start, end, imported_by=math.inf, after_import=-math.inf):
        left = bisect_left(self.created, start)
        right = bisect_left(self.created, end, lo=left)
        return sum(after_import < imported <= imported_by for _, imported in self.posts[left:right])


def clock_shift(timestamp, weeks):
    local = datetime.fromtimestamp(timestamp, EASTERN)
    return (local - timedelta(weeks=weeks)).timestamp()


def weighted_mean(values, weights):
    return sum(value * weight for value, weight in zip(values, weights)) / sum(weights)


def price_count_distribution(mean, dispersion=None):
    # Recurrences avoid external dependencies. Check that truncation leaves
    # negligible tail mass before normalizing over the finite count grid.
    if dispersion is None or dispersion >= 1e5:
        p = math.exp(-mean)
        probabilities = [p]
        for count in range(1, MAX_COUNT + 1):
            p *= mean / count
            probabilities.append(p)
    else:
        success = dispersion / (dispersion + mean)
        p = success ** dispersion
        probabilities = [p]
        for count in range(1, MAX_COUNT + 1):
            p *= (count - 1 + dispersion) / count * (1 - success)
            probabilities.append(p)
    total = math.fsum(probabilities)
    if not 1 - 1e-8 <= total <= 1 + 1e-8:
        raise ValueError(f"Count support too narrow or underflow: {mean=:.2f}, {dispersion=}, {total=:.9f}")
    return [p / total for p in probabilities]


def predict(archive, available_from, start, end, snapshot):
    if not start <= snapshot < end:
        raise ValueError("Forecast clock must be inside the count window")
    observed = archive.count(start, snapshot, imported_by=snapshot)
    historical_lag, historical_remaining, weights = [], [], []
    for week in range(1, 17):
        past_snapshot = clock_shift(snapshot, week)
        past_end = clock_shift(end, week)
        past_start = clock_shift(start, week)
        if min(past_start, past_snapshot - 36 * 3600) < available_from:
            break
        if past_end > snapshot:
            continue
        historical_lag.append(archive.count(past_snapshot - 36 * 3600, past_snapshot, imported_by=past_snapshot))
        # Include posts created before the earlier forecast but imported later.
        historical_remaining.append(
            archive.count(past_snapshot, past_end, imported_by=snapshot)
            + archive.count(past_start, past_snapshot, imported_by=snapshot, after_import=past_snapshot)
        )
        weights.append(2 ** (-week / 5))
    if len(weights) < 6:
        raise ValueError("The forecast requires six complete prior same-clock windows.")

    lag_mean = weighted_mean(historical_lag, weights)
    remaining_mean = weighted_mean(historical_remaining, weights)
    variance = weighted_mean([(n - remaining_mean) ** 2 for n in historical_remaining], weights)
    lag_variance = weighted_mean([(n - lag_mean) ** 2 for n in historical_lag], weights)
    covariance = weighted_mean(
        [(past - lag_mean) * (future - remaining_mean)
         for past, future in zip(historical_lag, historical_remaining)],
        weights,
    )
    # Ridge shrinkage limits the impact of a few noisy weekly observations.
    beta = max(-0.7, min(0.7, covariance / (lag_variance + 225)))
    lag_now = archive.count(snapshot - 36 * 3600, snapshot, imported_by=snapshot)
    adjusted_mean = max(1, min(1.75 * remaining_mean, remaining_mean + beta * (lag_now - lag_mean)))
    residual_variance = max(variance * 0.6, variance - 2 * beta * covariance + beta ** 2 * lag_variance)
    clock_dispersion = max(1.5, remaining_mean ** 2 / max(1e-3, variance - remaining_mean))
    model_dispersion = max(1.5, remaining_mean ** 2 / max(1e-3, residual_variance - remaining_mean))
    week_posts = archive.count(snapshot - 7 * DAY, snapshot, imported_by=snapshot)
    baseline_mean = max(1, week_posts * (end - snapshot) / (7 * DAY))
    distributions = {
        "p_baseline": price_count_distribution(baseline_mean),
        "p_clock_nb": price_count_distribution(remaining_mean, clock_dispersion),
        "p_model": price_count_distribution(adjusted_mean, model_dispersion),
    }
    return observed, distributions


def range_probability(distribution, observed, lower, upper):
    if lower - observed > MAX_COUNT:
        raise ValueError("Contract strike is beyond model support")
    left = max(0, lower - observed)
    right = len(distribution) if upper is None else upper - observed + 1
    if right <= left:
        return 0.0
    return min(1.0, math.fsum(distribution[left:right]))


def scores(p, y):
    clipped = min(1 - EPSILON, max(EPSILON, p))
    return (p - y) ** 2, -(math.log(clipped) if y else math.log1p(-clipped))


def paired_interval(values, seed=20261207):
    rng = random.Random(seed)
    block = min(3, len(values))
    if not block:
        return []
    replicates = []
    for _ in range(2000):
        drawn = []
        while len(drawn) < len(values):
            start = rng.randrange(len(values))
            drawn.extend(values[(start + offset) % len(values)] for offset in range(block))
        replicates.append(statistics.mean(drawn[:len(values)]))
    replicates.sort()
    return [replicates[49], replicates[1949]]


def coherent_scores(groups):
    event_scores = defaultdict(list)
    for rows in groups:
        raw_prices = []
        for row in rows:
            price = row["market_price"]
            impossible = row["bucket_high"] is not None and row["bucket_high"] < row["imported_post_count"]
            raw_prices.append(price if price is not None else (0.0 if impossible else None))
        if any(price is None for price in raw_prices) or (total := math.fsum(raw_prices)) <= 0:
            continue
        exchange = [p / total for p in raw_prices]
        models = {model: [row[model] for row in rows] for model in MODELS[:3]}
        models["market_price"] = exchange
        models["p_blend"] = [0.8 * market + 0.2 * model for market, model in zip(exchange, models["p_model"])]
        winner = next(index for index, row in enumerate(rows) if row["outcome"])
        for model, probabilities in models.items():
            brier = math.fsum((probability - row["outcome"]) ** 2 for probability, row in zip(probabilities, rows))
            event_scores[model].append((brier, -math.log(max(EPSILON, probabilities[winner]))))
    return {
        "events": len(event_scores["market_price"]),
        "scores": {model: dict(zip(("brier", "log_loss"), map(statistics.mean, zip(*result))))
                   for model, result in event_scores.items() if result},
    }


def summarize(rows, horizons):
    summary = {}
    for period in ("development", "holdout"):
        summary[period] = {}
        for horizon in horizons:
            matching = [r for r in rows if r["period"] == period and r["horizon_hours"] == horizon]
            grouped = {}
            for row in matching:
                grouped.setdefault(row["event_id"], []).append(row)
            matched = {event: [r for r in group if r["market_price"] is not None]
                       for event, group in grouped.items()}
            matched = {key: value for key, value in matched.items() if value}
            means = {model: [] for model in MODELS}
            for group in matched.values():
                for model in MODELS:
                    components = [scores(r[model], r["outcome"]) for r in group]
                    means[model].append(tuple(statistics.mean(column) for column in zip(*components)))
            metrics = {
                model: dict(zip(("brier", "log_loss"), map(statistics.mean, zip(*result))))
                for model, result in means.items() if result
            }
            deltas = [model[0] - market[0] for model, market in zip(means["p_model"], means["market_price"])]
            summary[period][str(horizon)] = {
                "events": len(grouped),
                "matched_events": len(matched),
                "contracts": len(matching),
                "active_contracts": sum(r["market_active"] for r in matching),
                "matched_contracts": sum(len(group) for group in matched.values()),
                "event_equal_weighted_scores": metrics,
                "complete_ladder_scores": coherent_scores(grouped.values()),
                "model_minus_market_brier_95pct_block_bootstrap": paired_interval(deltas),
            }
    return summary


def rows_from_history(data):
    archive = PostArchive(data["posts"])
    rows, mismatches = [], []
    for event in data["events"]:
        start, end = event["start"], event["end"]
        tracker_final = archive.count(start, end)
        winning = next(market for market in event["markets"] if market["yes"])
        if tracker_final < winning["low"] or (winning["high"] is not None and tracker_final > winning["high"]):
            mismatches.append({"event": event["slug"], "tracker_final": tracker_final, "winning": winning["label"]})
        period = "holdout" if iso(start)[:10] >= HOLDOUT_FROM else "development"
        for horizon in data["horizons_hours"]:
            snapshot = end - horizon * 3600
            observed, distributions = predict(archive, data["post_start"], start, end, snapshot)
            probabilities = {model: [] for model in distributions}
            for market in event["markets"]:
                price_point = market["price_history"].get(str(horizon))
                market_price = price_point[1] if price_point else None
                model_prices = {model: range_probability(pmf, observed, market["low"], market["high"])
                                for model, pmf in distributions.items()}
                for model, probability in model_prices.items():
                    probabilities[model].append(probability)
                rows.append({
                    "venue": "polymarket", "event_id": event["slug"], "contract_id": market["condition_id"],
                    "period": period, "bucket": market["label"], "bucket_low": market["low"],
                    "bucket_high": market["high"], "start_utc": iso(start), "end_utc": iso(end),
                    "as_of_utc": iso(snapshot), "market_closed_utc": iso(market["closed"]),
                    "horizon_hours": horizon, "imported_post_count": observed, "final_tracker_count": tracker_final,
                    "outcome": market["yes"], **model_prices,
                    "market_active": int(market["opened"] <= snapshot < market["closed"]),
                    "market_price_time_utc": iso(price_point[0]) if price_point else None,
                    "market_price": market_price, "bid": None, "ask": None,
                    "p_blend": 0.8 * market_price + 0.2 * model_prices["p_model"] if price_point else None,
                })
            for model, values in probabilities.items():
                if not math.isclose(math.fsum(values), 1.0, abs_tol=1e-8):
                    raise ValueError(f"{event['slug']}: probabilities for {model} do not sum to one")
    return rows, mismatches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("tweets_history.json"))
    parser.add_argument("--output", type=Path, default=Path("."))
    options = parser.parse_args()
    data = json.loads(options.data.read_text(encoding="utf-8"))
    rows, mismatches = rows_from_history(data)
    if not rows:
        raise ValueError("No contracts were priced.")
    options.output.mkdir(parents=True, exist_ok=True)
    with (options.output / "tweet_probabilities.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    result = {
        "first_event_start": iso(data["events"][0]["start"]),
        "last_event_end": iso(data["events"][-1]["end"]),
        "holdout_from_event_start": HOLDOUT_FROM,
        "xtracker_post_rows": len(data["posts"]),
        "gamma_settlement_mismatches": mismatches,
        "fetch_exclusions": data["exclusions"],
        "max_price_age_seconds": data["max_price_age_seconds"],
        "results": summarize(rows, data["horizons_hours"]),
    }
    (options.output / "tweet_metrics.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} modeled contract snapshots, {len(mismatches)} tracker vs Gamma mismatches.")


if __name__ == "__main__":
    main()
