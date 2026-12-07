"""Replay hypothetical buys and sells against two previously recorded order books."""

import argparse
import json
from pathlib import Path

from download import stamp
from live import BOOK_MAX_AGE


def price_for(row, side, quantity):
    quote = row.get("quote") or {}
    price = quote.get(f"yes_{side}")
    size = quote.get(f"yes_{side}_size")
    age = quote.get("book_age_seconds")
    if (row.get("accepting_orders") and price is not None and 0 < price < 1
            and size is not None and size >= quantity and age is not None and 0 <= age <= BOOK_MAX_AGE):
        return price
    return None


def fee(price, rate):
    return rate * price * (1 - price)


def replay(entry, exit_snapshot, quantity=5, rate=0.01, min_edge=0.02):
    if quantity <= 0 or not 0 <= rate <= 1 or min_edge < 0:
        raise ValueError("Invalid size, fee or edge threshold")
    if stamp(exit_snapshot["snapshot_started_utc"]) <= stamp(entry["snapshot_completed_utc"]):
        raise ValueError("Exit observation must follow the completed entry snapshot")
    exits = {event["slug"]: event for event in exit_snapshot["events"]}
    records, eligible = [], 0
    for event in entry["events"]:
        if not event["forecast"] or not event["official_count_matches_as_of_replay"]:
            continue
        candidates = []
        for row in event["markets"]:
            p = row.get("probability_blend")
            ask = price_for(row, "ask", quantity)
            if p is not None and ask is not None:
                candidates.append((p - ask - fee(ask, rate), row["condition_id"], ask))
        if not candidates:
            continue
        eligible += 1
        edge, condition, ask = max(candidates)
        if edge < min_edge:
            continue
        exit_event = exits.get(event["slug"], {})
        exit_row = next((row for row in exit_event.get("markets", []) if row["condition_id"] == condition), {})
        bid = price_for(exit_row, "bid", quantity)
        records.append({
            "event": event["slug"], "bucket": next(
                row["label"] for row in event["markets"] if row["condition_id"] == condition
            ),
            "entry_ask": ask, "reconstructed_entry_ev_to_settlement_per_share": edge,
            "exit_bid": bid, "status": "bid_available" if bid is not None else "missing_exit_bid",
            "quoted_round_trip_per_share": (
                bid - ask - fee(ask, rate) - fee(bid, rate) if bid is not None else None
            ),
        })
    return {
        "entry": entry["snapshot_started_utc"], "exit": exit_snapshot["snapshot_started_utc"],
        "eligible_events": eligible, "entry_signals": len(records),
        "unmarked_exits": sum(row["exit_bid"] is None for row in records),
        "fee_rate_assumed": rate, "minimum_entry_settlement_ev_cents": 100 * min_edge,
        "displayed_size_required_each_side": quantity, "paper_positions": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("exit", type=Path)
    parser.add_argument("--quantity", type=float, default=5)
    parser.add_argument("--fee-rate", type=float, default=0.01)
    parser.add_argument("--min-edge", type=float, default=0.02)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    snapshots = [json.loads(path.read_text()) for path in (args.entry, args.exit)]
    report = json.dumps(replay(*snapshots, args.quantity, args.fee_rate, args.min_edge), indent=2) + "\n"
    if args.output:
        args.output.write_text(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
