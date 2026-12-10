"""Test whether a seven-day post-rate change adds to a frozen six-hour forecast."""

import argparse
import json
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import correlation, mean

from backtest import PostArchive, iso
from collect_post_markets import musk48_corpus, read
from edge_model import (MAX_WEIGHT, SPLIT, TRAINING_PENALTY, block_interval,
                        market_preparation, pace_predictions, tilt)
from kalshi_post_transfer import audit
from post_signal import SIX_HOURS, nonoverlapping, predictions
from trend_features import WINDOW, bucket_probabilities, growth_evidence
from validate_tweets import categorical_score, market_distribution


DATA = Path("data/post_signals")
PARAMETERS = Path("results/post_signal_parameters.json")


@dataclass
class Sample:
    slug: str
    start: float
    end: float
    cutoff: float
    winner: int
    brackets: list
    probabilities: dict
    momentum_direction: list
    features: dict


def observe(event, archive, first, params, venue):
    start, end, markets = event["start"], event["end"], event["markets"]
    cutoff = end - SIX_HOURS
    winner = next(i for i, market in enumerate(markets) if market["yes"])
    count = archive.count(start, end)
    settled = markets[winner]
    agrees = count >= settled["low"] and (settled["high"] is None or count <= settled["high"])
    if venue == "polymarket" and not agrees:
        return None, "tracker_payout_mismatch"
    if cutoff - 2 * WINDOW < first:
        return None, "insufficient_growth_history"
    observed = archive.count(start, cutoff, imported_by=cutoff)
    if venue == "polymarket":
        prices = market_distribution(markets, 6, cutoff, observed)
        if prices is None:
            return None, "missing_feasible_prices"
        market = market_preparation(markets, prices, observed)
    else:
        if any(not m.get("quote") for m in markets):
            return None, "missing_complete_candle_ladder"
        if any(not m["opened"] <= m["quote"][0] <= cutoff or cutoff - m["quote"][0] > 900 for m in markets):
            raise ValueError(f"{event['slug']}: invalid cached candle time")
        # Keep all Kalshi outcomes feasible because Truth Social/XTracker is a proxy for Roll Call.
        market = market_preparation(markets, [(m["quote"][1] + m["quote"][2]) / 2 for m in markets], 0)
    try:
        pace, burst, stats = pace_predictions(archive, first, start, end, cutoff)
    except ValueError as exc:
        if str(exc) != "Insufficient comparable clock history":
            raise
        return None, "insufficient_tracker_warmup"
    mu = stats["pace_mean_remaining"]
    pace_ladder, burst_ladder = (bucket_probabilities(pmf, markets, observed) for pmf in (pace, burst))
    momentum_direction, growth = growth_evidence(archive, cutoff, pace, mu, markets, observed)
    probs = predictions(market, pace_ladder, burst_ladder, params["clock"], params["burst"], params["market_power"])
    features = {**stats, **growth, "observed_posts": observed,
                "realized_remaining_posts_or_proxy": count - observed, "pace_remaining_count_residual": count - observed - mu,
                "tracker_total_matches_settlement_bracket": agrees}
    return Sample(event["slug"], start, end, cutoff, winner, [m["label"] for m in markets],
                  {name: probs[name] for name in ("market", "clock_tilt", "burst_tilt")},
                  momentum_direction, features), None


def collect(events, archive, first, params, venue):
    coverage, rows = Counter(listed=len(events)), []
    for event in nonoverlapping(events):
        coverage["nonoverlapping"] += 1
        if event["start"] < SPLIT < event["end"]:
            coverage["crosses_split"] += 1
            continue
        if venue == "kalshi" and event["start"] < SPLIT:
            coverage["outside_cached_holdout"] += 1
            continue
        item, reason = observe(event, archive, first, params, venue)
        if item is None:
            coverage[reason] += 1
        else:
            rows.append(item)
            coverage["development_scored" if item.end <= SPLIT else "holdout_scored"] += 1
    return rows, dict(coverage)


def fit_growth(training):
    def derivative(weight):
        terms = []
        for row in training:
            adjusted = tilt(row.probabilities["clock_tilt"], row.momentum_direction, weight)
            expected = math.fsum(p * move for p, move in zip(adjusted, row.momentum_direction))
            terms.append(expected - row.momentum_direction[row.winner])
        return mean(terms) + TRAINING_PENALTY * weight

    left, right = -MAX_WEIGHT, MAX_WEIGHT
    if derivative(left) >= 0:
        return left
    if derivative(right) <= 0:
        return right
    for _ in range(40):
        mid = (left + right) / 2
        if derivative(mid) < 0:
            left = mid
        else:
            right = mid
    return (left + right) / 2


def count_residual(rows, feature):
    if len(rows) < 5:
        return None
    x = [row.features[feature] for row in rows]
    y = [row.features["pace_remaining_count_residual"] for row in rows]
    return correlation(x, y) if len(set(x)) > 1 and len(set(y)) > 1 else None


def score(rows, growth_weight):
    examples = []
    for row in rows:
        variants = {**row.probabilities,
                    "growth_tilt": tilt(row.probabilities["clock_tilt"], row.momentum_direction, growth_weight)}
        scores = {name: categorical_score(probs, row.winner) for name, probs in variants.items()}
        examples.append({"event": row.slug, "start_utc": iso(row.start), "end_utc": iso(row.end),
                         "cutoff_utc": iso(row.cutoff), **row.features,
                         "brackets": row.brackets, "settled_bracket": row.brackets[row.winner],
                         "forecast_probabilities": variants,
                         "scores": {name: {"brier": s[0], "log_loss": s[1], "winner_top_ranked": bool(s[2])}
                                    for name, s in scores.items()}})
    metrics = {}
    for name in examples[0]["scores"] if examples else ():
        values = [e["scores"][name] for e in examples]
        metrics[name] = {"mean_brier": mean(x["brier"] for x in values), "mean_log_loss": mean(x["log_loss"] for x in values),
                         "top_ranked_wins": sum(x["winner_top_ranked"] for x in values)}
        for comparator in ("market", "clock_tilt"):
            if name == comparator or (name == "market" and comparator == "clock_tilt"):
                continue
            delta_log = [e["scores"][name]["log_loss"] - e["scores"][comparator]["log_loss"] for e in examples]
            delta_brier = [e["scores"][name]["brier"] - e["scores"][comparator]["brier"] for e in examples]
            metrics[name][f"vs_{comparator}"] = {"mean_log_loss_delta": mean(delta_log),
                                                "log_loss_delta_95_interval": block_interval(delta_log),
                                                "mean_brier_delta": mean(delta_brier),
                                                "brier_delta_95_interval": block_interval(delta_brier)}
    return {"events": len(rows), "metrics": metrics, "samples": examples,
            "growth_vs_remaining_count_residual_correlation": count_residual(rows, "log_growth_7d"),
            "burst_vs_remaining_count_residual_correlation": count_residual(rows, "log_burst_surprise")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA, help="Directory with the corpus, Kalshi catalog and cached candles")
    parser.add_argument("--params", type=Path, default=PARAMETERS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    corpus = read(args.data / "poly_post_corpus.json")
    params = read(args.params)
    musk = musk48_corpus(corpus)
    archive_musk, archive_trump = (PostArchive(corpus["posts"][handle]) for handle in ("elonmusk", "realDonaldTrump"))
    cohorts = {"polymarket_musk_48h": (musk["events"], archive_musk, corpus["starts"]["elonmusk"], "polymarket")}
    for key, handle, series, archive in (("polymarket_musk_weekly", "elonmusk", "elon-tweets", archive_musk),
                                         ("polymarket_trump_weekly", "realDonaldTrump", "trump-truth-social", archive_trump)):
        events = [e for e in corpus["events"] if e["account"] == handle and e["series"] == series and e["days"] == 7]
        cohorts[key] = (events, archive, corpus["starts"][handle], "polymarket")
    _, kalshi = audit(read(args.data / "kalshi_post_catalog.json"))
    cached = read(args.data / "kalshi_candles.json")
    for key, series in (("kalshi_trump_weekly", "KXTRUTHSOCIAL"), ("kalshi_trump_daily", "KXTRUTHSOCIALD")):
        events = [cached[series].get(e["slug"], e) for e in kalshi[series]]
        cohorts[key] = (events, archive_trump, corpus["starts"]["realDonaldTrump"], "kalshi")
    samples = {name: collect(events, archive, first, params, venue)
               for name, (events, archive, first, venue) in cohorts.items()}
    training = [r for r in samples["polymarket_musk_48h"][0] if r.end <= SPLIT]
    weight = fit_growth(training)
    report = {
        "method": {"holdout_start_utc": iso(SPLIT), "cutoff_hours_before_each_settlement": 6,
                   "frozen_clock_and_burst_coefficients": params, "growth_weight_fit": weight,
                   "growth_training_events_pre_split": len(training),
                   "new_feature": "Log of (last seven days' posts + 5) divided by (preceding seven days' posts + 5), using imports visible at the cutoff. Clip at plus/minus log(2). Shift the frozen same-clock negative-binomial mean by that ratio, then fit a bounded regularized signed log-ratio tilt on the 48-hour Musk development events. Apply unchanged to all five holdouts.",
                   "scope": "Each venue/account/window group uses nonoverlapping contracts, and development markets must end by the split. The paired 95% bootstrap uses circular blocks of four ordered events. Scores reflect indicative price-history marks or candle midpoints and do not model fills, fees, or profit.",
                   "venue_difference": "Kalshi Truth Social observations use XTracker posting counts as a proxy for Roll Call but score official Kalshi contract outcomes. Missing complete candles and payout mismatches are reported. Polymarket requires agreement with each settled bracket.",
                   "exploratory_limits": "The same historical holdouts have been used in prior research. Weekly samples are small. Count correlations are descriptive and do not incorporate order book prices."},
        "cohorts": {},
    }
    for name, (rows, coverage) in samples.items():
        holdout = [r for r in rows if r.start >= SPLIT]
        report["cohorts"][name] = {"coverage": coverage, "holdout": score(holdout, weight)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps({name: {"events": c["holdout"]["events"],
                            "loss": {key: detail["mean_log_loss"] for key, detail in c["holdout"]["metrics"].items()}}
                      for name, c in report["cohorts"].items()}, indent=2))


if __name__ == "__main__":
    main()
