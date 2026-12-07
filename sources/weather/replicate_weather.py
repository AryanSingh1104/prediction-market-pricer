#!/usr/bin/env python3
"""Replay the original New York weather model on disjoint historical outcome dates."""

import argparse
import csv
from datetime import date
import importlib.util
import json
from pathlib import Path
from statistics import mean
import sys


def import_original(path):
    spec = importlib.util.spec_from_file_location("weather_original", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not load weather model at {path}")
    model = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = model
    spec.loader.exec_module(model)
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("download", "score"))
    parser.add_argument("--original-model", type=Path, required=True)
    parser.add_argument("--original-metrics", type=Path, required=True)
    parser.add_argument("--original-predictions", type=Path, required=True)
    parser.add_argument("--fundamentals-cache", type=Path, required=True)
    parser.add_argument("--quotes-cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("weather-replication"))
    parser.add_argument("--offset", type=int, default=1)
    args = parser.parse_args()

    model = import_original(args.original_model)
    reference = json.loads(args.original_metrics.read_text())
    start, end, calibration_start, test_start = (
        date.fromisoformat(reference[key]) for key in ("start", "end", "calibration_start", "test_start")
    )
    stride = reference["event_stride_calendar_days"]
    if not 0 < args.offset < stride:
        parser.error("the offset must select a different set of calendar dates")
    with args.original_predictions.open(newline="") as handle:
        old_days = {date.fromisoformat(row["day"]) for row in csv.DictReader(handle)}

    manifest = model.market_manifest(start, end, args.fundamentals_cache)
    observations = model.morning_observations(start, end, args.fundamentals_cache)
    forecasts = model.weather_forecasts(start, end, args.fundamentals_cache, observations)
    events, exclusions = model.event_rows(manifest, forecasts)
    training = [event for event in events if event.day < calibration_start]
    test_events = [
        event for event in events
        if event.day >= test_start and (event.day - calibration_start).days % stride == args.offset
    ]
    if {event.day for event in test_events} & old_days:
        raise ValueError("replication dates overlap the original quoted sample")
    print(f"Replication contains {len(test_events)} eligible holdout dates with no date overlap.", flush=True)

    if args.action == "download":
        model.download_candles(test_events, test_start, args.quotes_cache, stride=1)
        return

    rows, fit = model.model_rows(
        training + test_events, args.quotes_cache, calibration_start, test_start, stride=1
    )
    if fit != reference["fit"]:
        raise ValueError("refit diverged from the original frozen training fit")
    frozen_weight = reference["blend_forecaster_weight"]
    for row in rows:
        row["p_blend"] = frozen_weight * row["p_model"] + (1 - frozen_weight) * row["market_price"]
    by_event = model.by_day(rows)
    if not by_event:
        raise ValueError("No matching two-sided historical quotes")

    scores = {}
    for name in model.SCORES:
        briers, losses = zip(*(model.event_scores(rungs, name) for rungs in by_event.values()))
        scores[name] = {
            "brier": mean(briers), "log_loss": mean(losses),
            "test_minus_market_brier_ci95": model.model_difference_ci(by_event, name, "market_price", stride),
        }
    holdout_dates = set(by_event)
    summary = {
        "test_first": min(holdout_dates), "test_last": max(holdout_dates),
        "test_events": len(by_event), "test_contracts": len(rows),
        "eligible_test_events": len(test_events),
        "eligible_test_contracts": sum(len(event.contracts) for event in test_events),
        "event_date_stride": stride, "event_date_offset": args.offset,
        "overlap_with_original_sample": 0,
        "original_frozen_blend_model_weight": frozen_weight,
        "forecast_as_of": reference["forecast_as_of"],
        "training_fit": fit, "full_period_source_exclusions": exclusions,
        "scores": scores,
        "morning_update_minus_weather_only_brier_ci95": model.model_difference_ci(
            by_event, "p_model", "p_weather_only", stride
        ),
    }
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "weather_replication_metrics.json").write_text(json.dumps(summary, indent=2) + "\n")
    with (args.output / "weather_replication_predictions.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
