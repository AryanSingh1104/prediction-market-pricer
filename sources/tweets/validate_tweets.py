"""Compare coherent post-count prices on new weekly event windows."""

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean

from backtest import PostArchive, clock_shift, iso, paired_interval, predict, range_probability


TEMPERATURE_POWERS = (0.75, 0.9, 1.0, 1.1, 1.25, 1.5)
BLEND_WEIGHTS = (0.0, 0.10, 0.20, 0.25, 0.35, 0.50, 0.75, 1.0)
FLOOR = 1e-6
FUNDAMENTAL_WEIGHT = 0.20


def analog_distribution(archive, available_from, start, end, at, base):
    """Kernel-smoothed same-clock counts, regularized toward pace-model tails."""
    pace = archive.count(at - 36 * 3600, at, imported_by=at)
    analog = [0.0] * len(base)
    for weeks_ago in range(1, 17):
        past_start, past_at, past_end = (clock_shift(x, weeks_ago) for x in (start, at, end))
        if min(past_start, past_at - 36 * 3600) < available_from:
            break
        if past_end > at:
            continue
        past_pace = archive.count(past_at - 36 * 3600, past_at, imported_by=past_at)
        remaining = (
            archive.count(past_at, past_end, imported_by=at)
            + archive.count(past_start, past_at, imported_by=at, after_import=past_at)
        )
        weight = math.exp(-0.5 * ((pace - past_pace) / 25) ** 2) * 2 ** (-weeks_ago / 6)
        width = max(3, 0.7 * math.sqrt(remaining))
        support = range(max(0, math.floor(remaining - 7 * width)),
                        min(len(analog), math.ceil(remaining + 7 * width) + 1))
        kernel = [math.exp(-0.5 * ((count - remaining) / width) ** 2) for count in support]
        normalizer = math.fsum(kernel)
        for count, value in zip(support, kernel):
            analog[count] += weight * value / normalizer
    total = math.fsum(analog)
    if not total:
        return base
    return [0.55 * p / total + 0.45 * q for p, q in zip(analog, base)]


def normalize(values):
    total = math.fsum(values)
    if not total > 0:
        raise ValueError("Pricing ladder has zero mass")
    return [value / total for value in values]


def market_distribution(markets, hours, snapshot, count):
    prices = []
    for market in markets:
        point = market["price_history"].get(str(hours))
        if point is not None:
            at, price = point
            if not (market["opened"] <= snapshot < market["closed"]
                    and snapshot - 900 <= at <= snapshot and 0 <= price <= 1):
                raise ValueError(f"{market['condition_id']}: invalid historical comparison point")
        if market["high"] is not None and market["high"] < count:
            prices.append(0.0)
        elif point is None:
            return None
        else:
            prices.append(point[1])
    if not math.fsum(prices):
        return None
    return normalize(prices)


def categorical_score(probabilities, winner):
    brier = math.fsum((p - (index == winner)) ** 2 for index, p in enumerate(probabilities))
    log_loss = -math.log(max(FLOOR, probabilities[winner]))
    favorite = max(range(len(probabilities)), key=lambda i: probabilities[i])
    return brier, log_loss, int(favorite == winner)


def ranked_probability_score(probabilities, winner):
    cumulative = 0.0
    errors = []
    for index, probability in enumerate(probabilities[:-1]):
        cumulative += probability
        errors.append((cumulative - (winner <= index)) ** 2)
    return math.fsum(errors)


def examples(data, use_event):
    archive = PostArchive(data["posts"])
    result = defaultdict(list)
    available = defaultdict(int)
    for event in data["events"]:
        if not use_event(event):
            continue
        start, end, markets = event["start"], event["end"], event["markets"]
        winner = next(i for i, market in enumerate(markets) if market["yes"])
        for hours in data["horizons_hours"]:
            available[hours] += 1
            at = end - hours * 3600
            count, pmfs = predict(archive, data["post_start"], start, end, at)
            market = market_distribution(markets, hours, at, count)
            if market is None:
                continue
            nb = pmfs["p_model"]
            analog = analog_distribution(archive, data["post_start"], start, end, at, nb)
            nb_prices, analog_prices = [
                normalize([range_probability(pmf, count, m["low"], m["high"]) for m in markets])
                for pmf in (nb, analog)
            ]
            result[hours].append((event["slug"], winner, market, nb_prices, analog_prices))
    return result, available


def as_power(prices, power):
    return normalize([p ** power for p in prices])


def mix(market, model, weight=FUNDAMENTAL_WEIGHT):
    return [(1 - weight) * p + weight * q for p, q in zip(market, model)]


def summarize(batch, power, development_weight):
    scores = defaultdict(list)
    for _, winner, market, nb, analog in batch:
        temperature = as_power(market, power)
        candidates = {
            "market": market,
            "market_calibrated": temperature,
            "negative_binomial": nb,
            "historical_analog": analog,
            "blend_negative_binomial": mix(market, nb),
            "blend_development_weight": mix(market, nb, development_weight),
            "blend_historical_analog": mix(market, analog),
            "blend_calibrated_analog": mix(temperature, analog),
        }
        for name, probabilities in candidates.items():
            scores[name].append(categorical_score(probabilities, winner) + (
                ranked_probability_score(probabilities, winner),
            ))
    base = scores.get("market", [])
    result = {}
    for name, values in scores.items():
        result[name] = {
            "categorical_brier": mean(v[0] for v in values),
            "log_loss": mean(v[1] for v in values),
            "favorite_hits": sum(v[2] for v in values),
            "ranked_probability_score": mean(v[3] for v in values),
        }
        if name != "market" and len(base) >= 8:
            market_brier = mean(m[0] for m in base)
            if market_brier > 0:
                result[name]["brier_skill_vs_market"] = 1 - result[name]["categorical_brier"] / market_brier
            result[name]["brier_delta_95pct_interval"] = paired_interval(
                [v[0] - m[0] for v, m in zip(values, base)]
            )
            result[name]["log_loss_delta_95pct_interval"] = paired_interval(
                [v[1] - m[1] for v, m in zip(values, base)]
            )
    return result


def weight_sensitivity(batch):
    return {
        str(weight): dict(zip(
            ("categorical_brier", "log_loss"),
            map(mean, zip(*[
                categorical_score(mix(market, nb, weight), winner)[:2]
                for _, winner, market, nb, _ in batch
            ])),
        ))
        for weight in BLEND_WEIGHTS
    } if batch else {}


def run(friday, tuesday):
    cutoff = datetime.fromisoformat("2026-09-05T00:00:00+00:00").timestamp()
    training, _ = examples(friday, lambda e: e["end"] < cutoff)
    if not training:
        raise ValueError("Friday calibration sample is empty")
    output = {
        "training": "Friday-to-Friday windows closed before 2026-09-05 UTC",
        "retrospective_transfer": "Tuesday-to-Tuesday windows starting 2026-09-08 or later",
        "fundamental_weight": FUNDAMENTAL_WEIGHT,
        "training_market_power": {},
        "training_blend_weight": {},
        "holdout": {},
    }
    for hours, groups in training.items():
        power = min(TEMPERATURE_POWERS, key=lambda exponent: (
            mean(categorical_score(as_power(prices, exponent), winner)[1]
                 for _, winner, prices, _, _ in groups),
            abs(exponent - 1),
        ))
        output["training_market_power"][str(hours)] = {"power": power, "matched_events": len(groups)}
        grid = weight_sensitivity(groups)
        selected = min(BLEND_WEIGHTS, key=lambda weight: (grid[str(weight)]["log_loss"], weight))
        output["training_blend_weight"][str(hours)] = {"weight": selected, "matched_events": len(groups)}
    for cohort, data, include in (
        ("tuesday", tuesday, lambda e: e["start"] >= cutoff),
        ("friday", friday, lambda e: e["start"] >= cutoff or iso(e["start"])[:10] == "2026-09-04"),
    ):
        grouped, available = examples(data, include)
        output["holdout"][cohort] = {}
        for hours, count in sorted(available.items(), reverse=True):
            batch = grouped[hours]
            power = output["training_market_power"][str(hours)]["power"]
            selected = output["training_blend_weight"][str(hours)]["weight"]
            output["holdout"][cohort][str(hours)] = {
                "available": count, "matched": len(batch),
                "matched_event_slugs": [event for event, _, _, _, _ in batch],
                "scores": summarize(batch, power, selected),
                "weight_sensitivity": weight_sensitivity(batch),
            }
    return output


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--friday", type=Path, required=True)
    cli.add_argument("--tuesday", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    friday, tuesday = [json.loads(path.read_text()) for path in (args.friday, args.tuesday)]
    args.output.write_text(json.dumps(run(friday, tuesday), indent=2) + "\n")


if __name__ == "__main__":
    main()
