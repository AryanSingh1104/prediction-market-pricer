"""Compare domain forecasts, market probabilities, and market-anchored forecasts."""

import argparse
import csv
import json
import math
import random
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from price import rounded_taker_fee

EPSILON = 1e-6
BLOCK_DRAWS = 2000
MIN_TRAINING_EVENTS = 20
MODEL_SHARE_PENALTY = 1.0


@dataclass(frozen=True)
class Row:
    venue: str
    family: str
    horizon: str
    event_id: str
    contract_id: str
    as_of: datetime
    label_at: datetime | None
    outcome: int
    p_model: float
    market_price: float | None
    p_baseline: float | None = None
    bid: float | None = None
    ask: float | None = None
    price_age_seconds: float | None = None
    period: str = "holdout"


def timestamp(value):
    normalized = value.replace("Z", "+00:00")
    normalized = re.sub(r"\.(\d+)(?=[+-])", lambda x: "." + x[1].ljust(6, "0")[:6], normalized)
    result = datetime.fromisoformat(normalized)
    if result.tzinfo is None:
        raise ValueError(f"Timezone required: {value}")
    return result.astimezone(timezone.utc)


def probability(value):
    if value is None or value == "":
        return None
    result = float(value)
    if not 0 <= result <= 1:
        raise ValueError(f"Probability outside [0, 1]: {value}")
    return result


def load_rows(paths):
    rows = []
    keys = set()
    for path in paths:
        with path.open(newline="") as source:
            for line in csv.DictReader(source):
                row = Row(
                    line["venue"], line["family"], line["horizon"],
                    line["event_id"], line["contract_id"], timestamp(line["as_of"]),
                    timestamp(line["label_at"]) if line.get("label_at") else None,
                    int(line["outcome"]), probability(line["p_model"]),
                    probability(line.get("market_price")), probability(line.get("p_baseline")),
                    probability(line.get("bid")), probability(line.get("ask")),
                    float(line["price_age_seconds"]) if line.get("price_age_seconds") else None,
                    line.get("period") or "holdout",
                )
                key = (row.venue, row.family, row.horizon, row.event_id, row.contract_id)
                if key in keys or not all(key):
                    raise ValueError(f"{path}: missing or duplicate key {key}")
                keys.add(key)
                if row.outcome not in (0, 1) or row.p_model is None:
                    raise ValueError(f"{path}: missing binary outcome or model price for {key}")
                if row.label_at is not None and row.as_of >= row.label_at:
                    raise ValueError(f"{path}: snapshot is at or after outcome availability for {key}")
                if row.bid is not None and row.ask is not None and row.bid > row.ask:
                    raise ValueError(f"{path}: crossed quote for {key}")
                if row.period not in ("development", "holdout"):
                    raise ValueError(f"{path}: unexpected period for {key}")
                if row.price_age_seconds is not None and not 0 <= row.price_age_seconds < math.inf:
                    raise ValueError(f"{path}: invalid quote age for {key}")
                rows.append(row)
    return rows


def brier(p, outcome):
    return (p - outcome) ** 2


def log_loss(p, outcome):
    correct_side = p if outcome else 1 - p
    return -math.log(min(1 - EPSILON, max(EPSILON, correct_side)))


def paired_interval(deltas_by_week):
    weeks = list(deltas_by_week.values())
    if len(weeks) < 8:
        return None
    # Each resampled calendar week keeps all of its event-level paired errors.
    weeks = [(sum(deltas), len(deltas)) for deltas in weeks]
    rng = random.Random(761)
    draws = []
    for _ in range(BLOCK_DRAWS):
        selected = rng.choices(weeks, k=len(weeks))
        draws.append(sum(total for total, _ in selected) / sum(count for _, count in selected))
    draws.sort()
    return [draws[int(BLOCK_DRAWS * 0.025)], draws[int(BLOCK_DRAWS * 0.975)]]


def calibration(records):
    bins = [[] for _ in range(5)]
    for group in records:
        for prob, outcome in group:
            bins[min(int(prob * 5), 4)].append((prob, outcome, 1 / len(group)))
    result = []
    for index, group in enumerate(bins):
        if not group:
            continue
        weight = sum(w for _, _, w in group)
        result.append({
            "range": [index / 5, (index + 1) / 5],
            "rows": len(group),
            "mean_p": sum(p * w for p, _, w in group) / weight,
            "observed": sum(y * w for _, y, w in group) / weight,
        })
    return result


def assess(events, get_probability, compare_to_market=False):
    event_losses, deltas = [], defaultdict(list)
    predictions = []
    for event in events:
        prices = [(get_probability(row), row) for row in event]
        prices = [(p, row) for p, row in prices if p is not None]
        if not prices:
            continue
        event_losses.append((
            mean(brier(p, row.outcome) for p, row in prices),
            mean(log_loss(p, row.outcome) for p, row in prices),
        ))
        predictions.append([(p, row.outcome) for p, row in prices])
        if compare_to_market:
            year, week, _ = prices[0][1].as_of.isocalendar()
            deltas[year, week].append(mean(
                brier(p, row.outcome) - brier(row.market_price, row.outcome)
                for p, row in prices
            ))
    if not event_losses:
        return None
    metrics = {
        "events": len(event_losses),
        "rows": sum(map(len, predictions)),
        "brier": mean(x[0] for x in event_losses),
        "log_loss": mean(x[1] for x in event_losses),
        "calibration": calibration(predictions),
    }
    if compare_to_market:
        metrics.update({
            "brier_delta_vs_market": mean(x for week in deltas.values() for x in week),
            "approx_calendar_week_bootstrap_interval": paired_interval(deltas),
            "calendar_weeks": len(deltas),
        })
    return metrics


def walkforward_weights(events):
    """Fit an event-weighted, regularized linear pool against resolved events."""
    ready = []
    for event in events:
        if any(row.label_at is None for row in event):
            continue
        cross_product = mean(
            (row.p_model - row.market_price) * (row.outcome - row.market_price)
            for row in event
        )
        squared_disagreement = mean((row.p_model - row.market_price) ** 2 for row in event)
        ready.append((max(row.label_at for row in event), cross_product, squared_disagreement))
    ready.sort()

    result = {}
    training_count, numerator, denominator = 0, 0.0, MODEL_SHARE_PENALTY
    for event in sorted(events, key=lambda group: min(row.as_of for row in group)):
        snapshot = min(row.as_of for row in event)
        while training_count < len(ready) and ready[training_count][0] < snapshot:
            _, cross_product, squared_disagreement = ready[training_count]
            numerator += cross_product
            denominator += squared_disagreement
            training_count += 1
        if training_count >= MIN_TRAINING_EVENTS:
            result[event[0].event_id] = min(1, max(0, numerator / denominator))
    return result


def blend(row, share):
    return row.market_price + share * (row.p_model - row.market_price)


def blend_by_market_quality(row):
    # Exploratory rule. Weight fundamentals more when prices are wide or old.
    if row.venue == "kalshi" and row.bid is not None and row.ask is not None:
        quality_penalty = min(1, (row.ask - row.bid) / 0.10)
    elif row.price_age_seconds is not None:
        quality_penalty = min(1, row.price_age_seconds / 900)
    else:
        return None
    return blend(row, 0.05 + 0.20 * quality_penalty)


def quote_scenario(events, get_probability):
    """One-contract quote replay under a fee/slippage scenario, without fill claims."""
    pnl = []
    eligible_events = 0
    for event in events:
        candidates = []
        has_quote = False
        for row in event:
            p_yes = get_probability(row)
            if row.venue != "kalshi" or p_yes is None or row.ask is None or row.bid is None:
                continue
            if not 0 < row.bid <= row.ask < 1:
                continue
            has_quote = True
            for is_yes, fair, quote in ((True, p_yes, row.ask), (False, 1 - p_yes, 1 - row.bid)):
                fill_price = round(quote + 0.01, 10)
                if fill_price >= 1:
                    continue
                fee = rounded_taker_fee(fill_price)
                edge = fair - fill_price - fee
                if edge >= 0.02:
                    payout = row.outcome if is_yes else 1 - row.outcome
                    candidates.append((edge, row.contract_id, is_yes, payout - fill_price - fee))
        eligible_events += has_quote
        if candidates:
            pnl.append(max(candidates)[-1])
    return {
        "events_with_two_sided_interior_quotes": eligible_events,
        "signals": len(pnl),
        "pnl_usd": round(sum(pnl), 6) if pnl else None,
        "mean_pnl_usd": mean(pnl) if pnl else None,
    }


def analyze(rows):
    strata = defaultdict(lambda: defaultdict(list))
    for row in rows:
        strata[row.venue, row.family, row.horizon][row.event_id].append(row)
    result = []
    for (venue, family, horizon), by_event in sorted(strata.items()):
        full_sample = list(by_event.values())
        if any(len({row.period for row in event}) > 1 for event in full_sample):
            raise ValueError(f"{venue}/{family}/{horizon}: event crosses evaluation periods")
        all_events = [event for event in full_sample if event[0].period == "holdout"]
        if not all_events:
            continue
        available = [[row for row in event if row.market_price is not None] for event in full_sample]
        available = [event for event in available if event]
        matched = [event for event in available if event[0].period == "holdout"]
        weights = walkforward_weights(available)
        fitted_events = [event for event in matched if event[0].event_id in weights]
        quality_events = [
            [row for row in event if blend_by_market_quality(row) is not None]
            for event in matched
        ]
        model = lambda row: row.p_model
        market = lambda row: row.market_price
        fixed = lambda row: blend(row, 0.25)
        fitted = lambda row: blend(row, weights[row.event_id])
        result.append({
            "venue": venue, "family": family, "horizon": horizon,
            "snapshot_first": min(row.as_of for group in all_events for row in group).isoformat(),
            "snapshot_last": max(row.as_of for group in all_events for row in group).isoformat(),
            "total_events": len(all_events),
            "total_rows": sum(map(len, all_events)),
            "market": assess(matched, market),
            "market_same_as_fundamental_baseline": assess(
                [[row for row in event if row.p_baseline is not None] for event in matched], market
            ),
            "fundamental_baseline_on_matched": assess(matched, lambda row: row.p_baseline, True),
            "domain_model_all": assess(all_events, model),
            "domain_model_on_matched": assess(matched, model, True),
            "fixed_25_percent_on_matched": assess(matched, fixed, True),
            "market_same_as_quality_blend": assess(quality_events, market),
            "quality_blend_on_matched": assess(quality_events, blend_by_market_quality, True),
            "walkforward_market": assess(fitted_events, market),
            "walkforward_model": assess(fitted_events, fitted, True),
            "walkforward_mean_model_share": mean(
                weights[event[0].event_id] for event in fitted_events
            ) if fitted_events else None,
            "quote_scenario_domain_model": quote_scenario(matched, model),
            "quote_scenario_fixed_25_percent": quote_scenario(matched, fixed),
            "quote_scenario_quality_blend": quote_scenario(quality_events, blend_by_market_quality),
            "quote_scenario_walkforward": quote_scenario(fitted_events, fitted),
        })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", nargs="+", type=Path, help="Normalized prediction rows")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(analyze(load_rows(args.csv)), allow_nan=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(result)
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
