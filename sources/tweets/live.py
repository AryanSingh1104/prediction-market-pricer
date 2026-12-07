#!/usr/bin/env python3
"""Read official live Musk post counts and order books, then price open ranges."""

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backtest import DAY, EASTERN, PostArchive, iso, predict, range_probability
from download import CLOB, GAMMA, XTRACKER, bucket, fetch, post_interval, resolved, stamp

KALSHI_MARKETS = "https://external-api.kalshi.com/trade-api/v2/markets"
HOUR = 3600
BOOK_MAX_AGE = 900
MUSK_SERIES = {"elon-tweets", "elon-tweets-48h", "elon-tweet-daily"}


def refresh_posts(history, as_of):
    # Re-fetch the most recent week to pick up previously delayed imports.
    splice = max(history["post_start"], min(history["post_end"], as_of) - 7 * DAY)
    retained = [tuple(p) for p in history["posts"] if p[0] < splice]
    intervals = [(left, min(left + 7 * DAY, as_of + 1)) for left in range(splice, as_of + 1, 7 * DAY)]
    with ThreadPoolExecutor(max_workers=5) as workers:
        refreshed = {post_id: (created, imported)
                     for chunk in workers.map(post_interval, intervals) for post_id, created, imported in chunk}
    return PostArchive(retained + list(refreshed.values()))


def quantiles(distribution, observed, levels=(0.1, 0.5, 0.9)):
    accumulated = 0.0
    result = []
    for index, mass in enumerate(distribution):
        accumulated += mass
        while len(result) < len(levels) and accumulated >= levels[len(result)]:
            result.append(observed + index)
        if len(result) == len(levels):
            return result
    raise ValueError("Forecast quantiles could not be calculated.")


def order_books(tokens):
    if not tokens:
        return {}, iso(time.time())
    response = fetch(f"{CLOB}/books", body=[{"token_id": token} for token in tokens])
    fetched_at = time.time()
    quotes = {}
    for book in response:
        bid = max(book["bids"], key=lambda entry: float(entry["price"]), default=None)
        ask = min(book["asks"], key=lambda entry: float(entry["price"]), default=None)
        updated_at = int(book["timestamp"]) / 1000
        quotes[book["asset_id"]] = {
            "order_book_updated_utc": iso(updated_at),
            "book_age_seconds": round(fetched_at - updated_at, 3),
            "yes_bid": float(bid["price"]) if bid else None,
            "yes_ask": float(ask["price"]) if ask else None,
            "yes_bid_size": float(bid["size"]) if bid else None,
            "yes_ask_size": float(ask["size"]) if ask else None,
        }
    return quotes, iso(fetched_at)


def blend_complete_ladder(rows, observed):
    if any(row["probability_model"] is None for row in rows):
        return
    probabilities = []
    for row in rows:
        quote = row["quote"] or {}
        bid, ask = quote.get("yes_bid"), quote.get("yes_ask")
        if row["hi"] is not None and row["hi"] < observed:
            probabilities.append(0.0)
        elif (bid is not None and ask is not None and 0 <= bid <= ask <= 1
              and 0 <= quote["book_age_seconds"] <= BOOK_MAX_AGE):
            probabilities.append((bid + ask) / 2)
        else:
            return
    total = math.fsum(probabilities)
    if total <= 0:
        return
    for row, raw in zip(rows, probabilities):
        row["probability_market_normalized"] = raw / total
        row["probability_blend"] = 0.8 * raw / total + 0.2 * row["probability_model"]


def event_snapshot(record, archive, first_post_day, as_of):
    url = record["marketLink"]
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    event = fetch(f"{GAMMA}/events/slug/{slug}")
    start, end = stamp(record["startDate"]), stamp(record["endDate"]) + 1
    if (event.get("seriesSlug") not in MUSK_SERIES or event["title"] != record["title"] or stamp(event["endDate"]) != end
            or stamp(event["startTime"]) != start):
        raise ValueError(f"{slug} has unverified tracker and Gamma timing")
    metrics = fetch(f"{XTRACKER}/trackings/{record['id']}", {"includeStats": "true"})
    stats_count = metrics["data"]["stats"]["total"]
    observed = archive.count(start, max(start, min(end, as_of)), imported_by=as_of)
    horizon = (end - as_of) / HOUR
    calendar_days = (datetime.fromtimestamp(end, EASTERN) - datetime.fromtimestamp(start, EASTERN)).days
    live = start <= as_of < end and not event["closed"]
    result = {
        "title": event["title"], "url": url, "slug": slug, "tracker_id": record["id"],
        "gamma_series": event.get("seriesSlug"),
        "start_utc": iso(start), "end_utc": iso(end), "count_as_of_utc": iso(as_of),
        "official_tracker_count_at_read": stats_count, "imported_post_count": observed,
        "official_count_matches_as_of_replay": stats_count == observed,
        "hours_remaining": round(max(0, horizon), 4),
        "gamma_closed": event["closed"], "gamma_closed_utc": event.get("closedTime"),
        "official_winner": None, "outcome_status": None, "current_count_bucket": None,
        "forecast": None, "markets": [],
    }
    if event["closed"]:
        result["outcome_status"] = "closed_without_final_winner"
    elif as_of >= end:
        result["outcome_status"] = "count_window_ended_settlement_pending"
    elif as_of < start:
        result["outcome_status"] = "pre_window"
    else:
        result["outcome_status"] = "open_outcome_can_change"
    if live and calendar_days <= 7:
        imported_count, distributions = predict(archive, first_post_day, start, end, as_of)
        if imported_count != observed:
            raise ValueError(f"{slug} has mismatched model and tracker replay counts.")
        distribution = distributions["p_model"]
        low, median, high = quantiles(distribution, observed)
        result["forecast"] = {
            "mean_count": observed + math.fsum(index * weight for index, weight in enumerate(distribution)),
            "central_80_percent_count_interval": [low, high], "median_count": median,
            "backtest_scope_note": (
                "Weekly Tuesday and Friday events were replayed 6, 24 and 72 hours before settlement. "
                "Shorter windows and horizons outside 6–72 hours are extrapolations."
            ),
            "forecast_horizon_in_range": 6 <= horizon <= 72,
            "seven_day_family_in_scope": calendar_days == 7,
            "friday_schedule_in_scope": datetime.fromtimestamp(start, EASTERN).weekday() == 4,
        }
    for market in event["markets"]:
        label = market["groupItemTitle"]
        lower, upper = bucket(label)
        yes = json.loads(market["outcomes"]).index("Yes")
        prices = json.loads(market["outcomePrices"])
        token = json.loads(market["clobTokenIds"])[yes]
        exchange_resolved_yes = (
            market["closed"] and resolved(market)
            and float(prices[yes]) == 1 and float(prices[1 - yes]) == 0
        )
        if exchange_resolved_yes:
            if result["official_winner"] is not None:
                raise ValueError(f"{slug} has more than one settled YES bracket")
            result["official_winner"] = label
            result["outcome_status"] = "exchange_final"
        if observed >= lower and (upper is None or observed <= upper):
            result["current_count_bucket"] = label
            if live and upper is None:
                result["outcome_status"] = "open_tracker_count_above_top_strike"
        result["markets"].append({
            "label": label, "lo": lower, "hi": upper, "market_closed": market["closed"],
            "market_slug": market["slug"], "condition_id": market["conditionId"], "yes_token": token,
            "accepting_orders": market.get("acceptingOrders"),
            "probability_model": (range_probability(distribution, observed, lower, upper)
                                  if result["forecast"] else None),
        })
    markets = sorted(result["markets"], key=lambda row: row["lo"])
    if result["forecast"] and not math.isclose(math.fsum(m["probability_model"] for m in markets), 1.0, abs_tol=1e-8):
        raise ValueError(f"{slug} has an incomplete or overlapping contract ladder")
    quotes, quote_time = order_books([m["yes_token"] for m in markets if m["accepting_orders"]])
    result["order_book_checked_utc"] = quote_time
    for market in markets:
        market["quote"] = quotes.get(market["yes_token"])
    blend_complete_ladder(markets, observed)
    result["markets"] = markets
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, default=Path(__file__).resolve().parents[2] / "data/tweets_history.json")
    parser.add_argument("--output", type=Path, default=Path("musk_live_snapshot.json"))
    options = parser.parse_args()
    as_of = int(time.time())
    history = json.loads(options.history.read_text(encoding="utf-8"))
    archive = refresh_posts(history, as_of)
    calendar = fetch(f"{XTRACKER}/users/elonmusk/trackings", {"platform": "X", "activeOnly": "false"})
    records = [row for row in calendar["data"]
               if row.get("marketLink") and (row["isActive"] or (0 <= as_of - stamp(row["endDate"]) <= 2 * DAY))]
    records.sort(key=lambda record: record["endDate"])
    with ThreadPoolExecutor(max_workers=5) as workers:
        events = list(workers.map(
            lambda record: event_snapshot(record, archive, history["post_start"], as_of), records))
    latest = next((pair for pair in reversed(archive.posts) if pair[0] <= as_of and pair[1] <= as_of), None)
    kalshi = fetch(KALSHI_MARKETS, {"series_ticker": "KXELONTWEETS", "limit": 100})
    result = {
        "snapshot_started_utc": iso(as_of), "snapshot_completed_utc": iso(time.time()),
        "polymarket_rules": (
            "Main-feed originals, quote posts and reposts count. Ordinary replies do not count. "
            "Main-feed replies can count. Tracker-captured deleted posts count, and community reposts missed "
            "by the tracker are excluded. X can serve as a fallback resolution source."
        ),
        "sources": {
            "user_tracking_index": f"{XTRACKER}/users/elonmusk/trackings",
            "per_event_tracking_base": f"{XTRACKER}/trackings/",
            "post_archive": f"{XTRACKER}/users/elonmusk/posts",
            "event_metadata_base": f"{GAMMA}/events/slug/",
            "order_books_endpoint": f"{CLOB}/books",
            "order_books_documentation": "https://docs.polymarket.com/api-reference/market-data/get-order-books-request-body",
            "pricing_model": "Clock-matched negative binomial with 36-hour pace adjustment from backtest.py",
        },
        "latest_post_created_utc": iso(latest[0]) if latest else None,
        "latest_post_imported_utc": iso(latest[1]) if latest else None,
        "events": events,
        "kalshi": {
            "series": "KXELONTWEETS", "listed_market_count": len(kalshi["markets"]),
            "listing_cursor": kalshi.get("cursor"),
            "markets_endpoint": KALSHI_MARKETS + "?series_ticker=KXELONTWEETS",
        },
    }
    options.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {len(events)} official event snapshots to {options.output}")


if __name__ == "__main__":
    main()
