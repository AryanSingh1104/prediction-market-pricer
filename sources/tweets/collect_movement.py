#!/usr/bin/env python3
"""Add 48-hour Polymarket price-history marks for the weekly movement test."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from download import EASTERN, HORIZONS, XTRACKER, fetch, history_at, safe_event, stamp


def extra_marks(event):
    issue = event["end"] - 48 * 3600
    active = [m for m in event["markets"] if m["opened"] <= issue < m["closed"]]
    prices = history_at([m["token"] for m in active], issue)
    for market in active:
        if market["token"] in prices:
            market["price_history"]["48"] = prices[market["token"]]
    return event


def transfer_records(data):
    response = fetch(f"{XTRACKER}/users/elonmusk/trackings", {"platform": "X", "activeOnly": "false"})
    first = data["events"][0]["start"]
    stop = data["post_end"]
    tracking = []
    for record in response["data"]:
        if record["isActive"] or not record["marketLink"]:
            continue
        start = datetime.fromtimestamp(stamp(record["startDate"]), EASTERN)
        end = datetime.fromtimestamp(stamp(record["endDate"]) + 1, EASTERN)
        if (start.weekday() == 1 and end - start == timedelta(days=7)
                and first <= start.timestamp() < end.timestamp() <= stop):
            tracking.append(record)
    return sorted(tracking, key=lambda record: record["startDate"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("movement_history.json"))
    parser.add_argument("--include-tuesday", action="store_true")
    args = parser.parse_args()
    history = json.loads(args.history.read_text(encoding="utf-8"))
    transfer = transfer_records(history) if args.include_tuesday else []
    with ThreadPoolExecutor(max_workers=10) as workers:
        friday_jobs = [workers.submit(extra_marks, event) for event in history["events"]]
        tuesday_jobs = [workers.submit(safe_event, record) for record in transfer]
        friday = [job.result() for job in friday_jobs]
        tuesday, exclusions = [], []
        for job in tuesday_jobs:
            event, exclusion = job.result()
            if event:
                tuesday.append(event)
            if exclusion:
                exclusions.append(exclusion)
        tuesday = list(workers.map(extra_marks, tuesday))
    history["events"] = sorted(friday + tuesday, key=lambda event: event["start"])
    history["movement_fetch_exclusions"] = exclusions
    history["horizons_hours"] = sorted({48, *HORIZONS}, reverse=True)
    args.output.write_text(json.dumps(history, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{len(friday)} Friday and {len(tuesday)} Tuesday events; {len(exclusions)} transfer exclusions")


if __name__ == "__main__":
    main()
