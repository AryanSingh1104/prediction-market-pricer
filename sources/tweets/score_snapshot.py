"""Score stored Musk forecasts after Polymarket officially resolves the event."""

import argparse
import json
import math
from pathlib import Path

from download import GAMMA, fetch, resolved, stamp
from validate_tweets import categorical_score


def settled_winner(metadata, event):
    if (metadata["slug"] != event["slug"] or stamp(metadata["endDate"]) != stamp(event["end_utc"])
            or stamp(metadata["startTime"]) != stamp(event["start_utc"])):
        raise ValueError("Stored event and settlement metadata disagree on the observation window")
    if not metadata["closed"]:
        return None
    contracts = {m["conditionId"]: m for m in metadata["markets"]}
    if set(contracts) != {m["condition_id"] for m in event["markets"]}:
        raise ValueError("Settlement bucket IDs differ from the saved forecast")
    winners = []
    for index, row in enumerate(event["markets"]):
        contract = contracts[row["condition_id"]]
        if not resolved(contract):
            return None
        yes = json.loads(contract["outcomes"]).index("Yes")
        prices = list(map(float, json.loads(contract["outcomePrices"])))
        if sorted(prices) != [0.0, 1.0]:
            raise ValueError("The exchange reported a non-binary payout")
        if prices[yes] == 1:
            winners.append(index)
    if len(winners) != 1:
        raise ValueError("Expected exactly one settled YES bracket")
    return winners[0]


def score(event, metadata):
    if stamp(event["count_as_of_utc"]) >= stamp(event["end_utc"]):
        raise ValueError("Forecast timestamp must precede the observation window's end")
    winner = settled_winner(metadata, event)
    if winner is None:
        return {"event": event["slug"], "status": "pending"}
    results = {}
    for name, field in (
        ("model", "probability_model"), ("market", "probability_market_normalized"),
        ("market_model_blend", "probability_blend"),
    ):
        probabilities = [row.get(field) for row in event["markets"]]
        if any(p is None for p in probabilities):
            continue
        if any(not 0 <= p <= 1 for p in probabilities) or not math.isclose(
            math.fsum(probabilities), 1, abs_tol=1e-8
        ):
            raise ValueError(f"Stored {name} forecast is not a complete distribution")
        brier, log_loss, hit = categorical_score(probabilities, winner)
        results[name] = {
            "brier": brier, "log_loss": log_loss, "favorite_won": bool(hit),
            "probability_assigned_to_winner": probabilities[winner],
        }
    return {
        "event": event["slug"], "status": "settled", "forecast_as_of": event["count_as_of_utc"],
        "winning_range": event["markets"][winner]["label"], "scores": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    snapshot = json.loads(args.snapshot.read_text())
    result = [
        score(event, fetch(f"{GAMMA}/events/slug/{event['slug']}"))
        for event in snapshot["events"] if event["forecast"]
    ]
    report = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
