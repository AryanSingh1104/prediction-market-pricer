#!/usr/bin/env python3
"""Download public data for the Polymarket Friday-week Musk markets."""

import argparse
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

XTRACKER = "https://xtracker.polymarket.com/api"
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
HORIZONS = (72, 24, 6)
MAX_PRICE_AGE_SECONDS = 15 * 60
EASTERN = ZoneInfo("America/New_York")


def stamp(value):
    value = value.replace("Z", "+00:00")
    if value.endswith("+00"):
        value += ":00"
    value = re.sub(r"\.(\d+)(?=[+-])", lambda match: "." + match[1].ljust(6, "0")[:6], value)
    result = datetime.fromisoformat(value).timestamp()
    return int(result) if result.is_integer() else result


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def fetch(url, params=None, body=None):
    if params:
        url += "?" + urlencode(params)
    request = Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"User-Agent": "market-pricing-research/1.0", "Content-Type": "application/json"},
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code < 500 and exc.code != 429:
                raise
            if attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(1.5 * (attempt + 1))


def post_interval(start_end):
    start, end = start_end
    response = fetch(
        f"{XTRACKER}/users/elonmusk/posts",
        {"startDate": iso(start), "endDate": iso(end - 1), "platform": "X"},
    )
    if not response["success"]:
        raise ValueError(f"XTracker request failed for {iso(start)}")
    return [
        (post["platformId"], stamp(post["createdAt"]), stamp(post["importedAt"]))
        for post in response["data"]
        if post.get("createdAt") and post.get("importedAt")
    ]


def bucket(label):
    label = label.strip().replace(" ", "").replace("–", "-").replace("—", "-")
    if re.fullmatch(r"<\d+", label):
        return 0, int(label[1:]) - 1
    if re.fullmatch(r"\d+\+", label):
        return int(label[:-1]), None
    if re.fullmatch(r"\d+-\d+", label):
        return tuple(map(int, label.split("-")))
    raise ValueError(f"Unrecognized bucket {label}")


def resolved(market):
    """Support both current Gamma and older UMA resolution metadata."""
    return "resolved" in (market.get("resolutionStatus"), market.get("umaResolutionStatus"))


def history_at(tokens, snapshot):
    prices = {}
    for index in range(0, len(tokens), 20):
        chunk = tokens[index:index + 20]
        response = fetch(
            f"{CLOB}/batch-prices-history",
            body={
                "markets": chunk, "start_ts": snapshot - MAX_PRICE_AGE_SECONDS,
                "end_ts": snapshot, "fidelity": 1,
            },
        )
        for token, prices_for_token in response.get("history", {}).items():
            eligible = [
                (point["t"], point["p"]) for point in prices_for_token
                if snapshot - MAX_PRICE_AGE_SECONDS <= point["t"] <= snapshot
                and 0 <= point["p"] <= 1 and math.isfinite(point["p"])
            ]
            if eligible:
                prices[token] = max(eligible, key=lambda point: point[0])
    return prices


def get_event(tracking):
    slug = tracking["marketLink"].rstrip("/").rsplit("/", 1)[-1]
    event = fetch(f"{GAMMA}/events/slug/{slug}")
    start = stamp(tracking["startDate"])
    end = stamp(tracking["endDate"]) + 1
    if event.get("seriesSlug") != "elon-tweets":
        raise ValueError(f"{slug}: unexpected event series")
    if not event["closed"] or stamp(event["endDate"]) != end or stamp(event["startTime"]) != start:
        raise ValueError(f"{slug}: closed/time mismatch between XTracker and Gamma")
    markets = []
    for market in event["markets"]:
        outcomes = json.loads(market["outcomes"])
        tokens = json.loads(market["clobTokenIds"])
        outcome_prices = json.loads(market["outcomePrices"])
        index = outcomes.index("Yes")
        label = market["groupItemTitle"]
        if not resolved(market) or set(outcome_prices) != {"0", "1"}:
            raise ValueError(f"{slug}: {label} lacks a resolved binary outcome")
        low, high = bucket(label)
        markets.append({
            "label": label, "low": low, "high": high, "yes": int(outcome_prices[index]),
            "opened": stamp(market["acceptingOrdersTimestamp"]),
            "closed": stamp(market["closedTime"]), "token": tokens[index],
            "condition_id": market["conditionId"], "price_history": {},
        })
    markets.sort(key=lambda market: market["low"])
    left = 0
    for market in markets:
        if market["low"] != left:
            raise ValueError(f"{slug}: buckets overlap or leave a gap")
        left = None if market["high"] is None else market["high"] + 1
    if left is not None or sum(market["yes"] for market in markets) != 1:
        raise ValueError(f"{slug}: buckets do not cover all counts with one winning outcome")
    for horizon in HORIZONS:
        snapshot = end - horizon * 3600
        active = [market for market in markets if market["opened"] <= snapshot < market["closed"]]
        prices = history_at([market["token"] for market in active], snapshot)
        for market in active:
            if market["token"] in prices:
                market["price_history"][str(horizon)] = prices[market["token"]]
    return {"slug": slug, "start": start, "end": end, "markets": markets}


def safe_event(tracking):
    try:
        return get_event(tracking), None
    except (KeyError, TypeError, ValueError, HTTPError, URLError, TimeoutError) as exc:
        return None, {"link": tracking["marketLink"], "reason": str(exc)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("tweets_history.json"))
    parser.add_argument("--through", default="2026-12-05")
    args = parser.parse_args()
    first_post_day = stamp("2025-12-01T00:00:00Z")
    first_event_day = stamp("2026-03-20T00:00:00Z")
    stop = stamp(args.through + "T00:00:00Z")
    tracking = fetch(f"{XTRACKER}/users/elonmusk/trackings", {"platform": "X", "activeOnly": "false"})
    if not tracking["success"]:
        raise ValueError("XTracker calendar download failed")
    selected = []
    for record in tracking["data"]:
        if not record["marketLink"] or record["isActive"]:
            continue
        start_at = datetime.fromisoformat(record["startDate"].replace("Z", "+00:00"))
        end_at = datetime.fromisoformat(record["endDate"].replace("Z", "+00:00")) + timedelta(seconds=1)
        local_start, local_end = start_at.astimezone(EASTERN), end_at.astimezone(EASTERN)
        if (
            first_event_day <= start_at.timestamp() < end_at.timestamp() <= stop
            and local_start.weekday() == 4 and local_start.hour == 12
            and local_end - local_start == timedelta(days=7)
        ):
            selected.append(record)
    selected.sort(key=lambda record: record["startDate"])
    if not selected:
        raise ValueError("No matching XTracker Friday weeks")
    intervals = [(start, min(start + 7 * 86400, stop)) for start in range(first_post_day, stop, 7 * 86400)]
    with ThreadPoolExecutor(max_workers=8) as workers:
        posts_future = [workers.submit(post_interval, interval) for interval in intervals]
        event_future = [workers.submit(safe_event, record) for record in selected]
        posts = {post_id: (created_at, imported_at) for future in posts_future
                 for post_id, created_at, imported_at in future.result()}
        events, exclusions = [], []
        for future in event_future:
            event, exclusion = future.result()
            if event is not None:
                events.append(event)
            if exclusion is not None:
                exclusions.append(exclusion)
    if not events:
        raise ValueError(f"No approved events: {exclusions[:3]}")
    report = {
        "post_start": first_post_day, "post_end": stop,
        "posts": sorted(posts.values()),
        "horizons_hours": HORIZONS, "max_price_age_seconds": MAX_PRICE_AGE_SECONDS,
        "events": events, "exclusions": exclusions,
    }
    args.output.write_text(json.dumps(report, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{len(posts)} post timestamps, {len(events)} events, {len(exclusions)} exclusions")


if __name__ == "__main__":
    main()
