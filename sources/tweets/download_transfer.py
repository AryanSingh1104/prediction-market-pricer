"""Collect one nonoverlapping Tuesday cohort with the original quote rules."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from download import EASTERN, XTRACKER, fetch, safe_event, stamp


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", required=True, type=Path, help="Original Friday tracker archive")
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--calendar", type=Path, help="Optional local XTracker calendar")
    args = cli.parse_args()
    friday = json.loads(args.input.read_text())
    response = (json.loads(args.calendar.read_text()) if args.calendar else
                fetch(f"{XTRACKER}/users/elonmusk/trackings", {"platform": "X", "activeOnly": "false"}))
    if not response.get("success"):
        raise ValueError("XTracker calendar unavailable")
    selected = []
    for tracking in response["data"]:
        if not tracking["marketLink"] or tracking["isActive"]:
            continue
        start = datetime.fromtimestamp(stamp(tracking["startDate"]), EASTERN)
        end = datetime.fromtimestamp(stamp(tracking["endDate"]) + 1, EASTERN)
        if (start.date().isoformat() >= "2026-09-08" and end.timestamp() <= friday["post_end"]
                and start.weekday() == 1 and start.hour == 12 and start.minute == 0
                and end - start == timedelta(days=7)):
            selected.append(tracking)
    selected.sort(key=lambda record: record["startDate"])
    if not selected:
        raise ValueError("No eligible Tuesday windows")
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(safe_event, selected))
    events = [event for event, _ in results if event is not None]
    exclusions = [reason for _, reason in results if reason is not None]
    if not events:
        raise ValueError(f"No complete Tuesday windows. Exclusions: {exclusions}")
    if any(a["end"] > b["start"] for a, b in zip(events, events[1:])):
        raise ValueError("Tuesday windows overlap")
    data = {**friday, "events": events, "exclusions": exclusions}
    args.output.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print(f"Collected {len(events)} Tuesday windows, {len(exclusions)} excluded")


if __name__ == "__main__":
    main()
