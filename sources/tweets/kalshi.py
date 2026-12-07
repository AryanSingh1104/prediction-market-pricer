#!/usr/bin/env python3
"""Score a settlement-only count prior for the old Kalshi Musk series."""

import argparse
import csv
import json
import math
import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import NormalDist

from backtest import iso, scores
from download import fetch, stamp

API = "https://external-api.kalshi.com/trade-api/v2"
SERIES = "KXELONTWEETS"
HORIZON = 72
MIN_TRAIN = 4
NORMAL = NormalDist()
GRID = [(math.log(100) + m * 0.035, 0.10 + s * 0.03) for m in range(82) for s in range(30)]


def strike(market):
    kind = market["strike_type"]
    if kind == "less":
        return 0, int(market["cap_strike"]) - 1
    if kind == "greater":
        return int(market["floor_strike"]) + 1, None
    if kind == "between":
        return int(market["floor_strike"]), int(market["cap_strike"])
    raise ValueError(f"Unexpected strike type {kind}")


def a_quote(market_snapshot):
    market, snapshot = market_snapshot
    if not market["opened"] <= snapshot < market["closed"]:
        return None
    response = fetch(f"{API}/historical/markets/{market['ticker']}/candlesticks",
                     {"start_ts": snapshot - 3600, "end_ts": snapshot, "period_interval": 60})
    for candle in sorted(response["candlesticks"], key=lambda c: c["end_period_ts"], reverse=True):
        ts = candle["end_period_ts"]
        if not max(market["opened"], snapshot - 3600) <= ts <= snapshot:
            continue
        bid = candle["yes_bid"].get("close")
        ask = candle["yes_ask"].get("close")
        if bid is None or ask is None:
            continue
        bid, ask = float(bid), float(ask)
        if 0 <= bid < ask <= 1:
            return [ts, bid, ask]
    return None


def settled_history(output):
    collection = fetch(f"{API}/historical/markets", {"series_ticker": SERIES, "limit": 1000})
    if collection.get("cursor"):
        raise ValueError("Unexpected calendar expansion, check before proceeding.")
    grouped = defaultdict(list)
    for market in collection["markets"]:
        if market["result"] not in {"yes", "no"}:
            raise ValueError("Expected settled records only.")
        bounds = strike(market)
        grouped[market["event_ticker"]].append({
            "ticker": market["ticker"], "bounds": bounds, "label": market["yes_sub_title"],
            "outcome": int(market["result"] == "yes"), "opened": stamp(market["open_time"]),
            "closed": stamp(market["close_time"]), "settlement": stamp(market["settlement_ts"]),
            "end": stamp(market["expected_expiration_time"]),
        })
    events = []
    with ThreadPoolExecutor(max_workers=5) as workers:
        for event_id, markets in sorted(grouped.items(), key=lambda entry: entry[1][0]["end"]):
            markets.sort(key=lambda market: market["bounds"][0])
            end = markets[0]["end"]
            snapshot = end - 3600 * HORIZON
            left = 0
            for market in markets:
                if market["bounds"][0] != left:
                    raise ValueError(f"{event_id}: bad partition")
                upper = market["bounds"][1]
                left = None if upper is None else upper + 1
            if left is not None or sum(market["outcome"] for market in markets) != 1:
                raise ValueError(f"{event_id}: missing bucket")
            quotes = workers.map(a_quote, ((market, snapshot) for market in markets))
            for market, quote in zip(markets, quotes):
                market["quote"] = quote
            events.append({"event_id": event_id, "end": end, "markets": markets})
    output.write_text(json.dumps(events, separators=(",", ":")) + "\n", encoding="utf-8")


def likelihood(bounds, mean, scale):
    lower, upper = bounds
    cdf_lower = NORMAL.cdf((math.log(lower - 0.5) - mean) / scale) if lower > 0 else 0.0
    cdf_upper = NORMAL.cdf((math.log(upper + 0.5) - mean) / scale) if upper is not None else 1.0
    return max(0.0, cdf_upper - cdf_lower)


def grid_posterior(training, market_snapshot, decayed):
    scaled_training = []
    for past_count in training:
        age = (market_snapshot - past_count["end"]) / (86400 * 7)
        scaled_training.append((past_count["bounds"], 2 ** (-age / 2) if decayed else 1.0))
    log_weights = []
    for mean, scale in GRID:
        log_prior = -0.5 * ((mean - math.log(500)) / 0.80) ** 2 - 0.5 * (scale / 0.55) ** 2
        log_like = sum(weight * math.log(max(1e-14, likelihood(bounds, mean, scale)))
                       for bounds, weight in scaled_training)
        log_weights.append(log_prior + log_like)
    stable = max(log_weights)
    masses = [math.exp(weight - stable) for weight in log_weights]
    total = math.fsum(masses)
    return [weight / total for weight in masses]


def model_price(bounds, posterior):
    return math.fsum(likelihood(bounds, mean, scale) * weight
                     for (mean, scale), weight in zip(GRID, posterior))


def create_rows(events):
    rows, observed = [], []
    for event in events:
        snapshot = event["end"] - HORIZON * 3600
        training = [m for m in observed if m["settlement"] <= snapshot]
        if len(training) >= MIN_TRAIN:
            baseline = grid_posterior(training, snapshot, decayed=False)
            model = grid_posterior(training, snapshot, decayed=True)
            event_rows = []
            for market in event["markets"]:
                active = market["opened"] <= snapshot < market["closed"]
                quote = market["quote"]
                bid, ask = quote[1:] if quote else (None, None)
                event_rows.append({
                    "venue": "kalshi", "event_id": event["event_id"], "contract_id": market["ticker"],
                    "period": "exploratory_holdout", "bucket": market["label"],
                    "end_utc": iso(event["end"]), "as_of_utc": iso(snapshot),
                    "market_closed_utc": iso(market["closed"]), "settlement_utc": iso(market["settlement"]),
                    "horizon_hours": HORIZON, "prior_settled_events": len(training), "outcome": market["outcome"],
                    "p_baseline": model_price(market["bounds"], baseline),
                    "p_model": model_price(market["bounds"], model),
                    "market_active": int(active), "market_price_time_utc": iso(quote[0]) if quote else None,
                    "market_price": (bid + ask) / 2 if quote else None, "bid": bid, "ask": ask,
                })
            for model_field in ("p_model", "p_baseline"):
                if not math.isclose(math.fsum(r[model_field] for r in event_rows), 1.0, abs_tol=1e-8):
                    raise ValueError(f"{event['event_id']}: incoherent {model_field}")
            rows.extend(event_rows)
        observed.append(next(m for m in event["markets"] if m["outcome"]))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("kalshi_tweets_history.json"))
    parser.add_argument("--output", type=Path, default=Path("."))
    parser.add_argument("--download", action="store_true")
    options = parser.parse_args()
    if options.download:
        settled_history(options.data)
    events = json.loads(options.data.read_text(encoding="utf-8"))
    rows = create_rows(events)
    options.output.mkdir(parents=True, exist_ok=True)
    with (options.output / "kalshi_tweet_probabilities.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    matching = defaultdict(list)
    for row in rows:
        if row["market_price"] is not None:
            matching[row["event_id"]].append(row)
    results = {}
    for method in ("p_baseline", "p_model", "market_price"):
        means = []
        for event_rows in matching.values():
            means.append([statistics.mean(values)
                          for values in zip(*(scores(row[method], row["outcome"]) for row in event_rows))])
        results[method] = dict(zip(("brier", "log_loss"), map(statistics.mean, zip(*means))))
    report = {
        "historical_events": len(events), "historical_contracts": sum(len(event["markets"]) for event in events),
        "modeled_events": len({r["event_id"] for r in rows}), "modeled_contracts": len(rows),
        "matched_events": len(matching), "matched_contracts": sum(map(len, matching.values())),
        "modeled_event_ids": list(dict.fromkeys(r["event_id"] for r in rows)), "horizon_hours": HORIZON,
        "event_equal_weighted_scores": results,
    }
    (options.output / "kalshi_tweet_metrics.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
