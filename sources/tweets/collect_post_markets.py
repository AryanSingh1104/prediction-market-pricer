"""Discover post-related markets and build timestamped public-data research inputs."""

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse

from backtest import DAY, EASTERN, iso

from download import GAMMA, XTRACKER, bucket, fetch, history_at, stamp

HOUR = 3600
KALSHI = "https://external-api.kalshi.com/trade-api/v2"
SERIES_PATTERN = re.compile(
    r"tweet|truth social|twitter|\bposts?\b.{0,24}(?:\bon x\b|social media)|social media.{0,24}\bposts?",
    re.I,
)
NON_COUNT_SERIES = {"KXTWITTERAPP", "KXMURTHYMISSOURI", "MURTHYMISSOURI"}
EXTRA_POLY_SERIES = {"elon-tweets", "elon-tweets-48h", "elon-tweet-daily", "andrew-tate-tweets"}
MARKET_HOSTS = {"polymarket.com", "www.polymarket.com"}


def save(path, payload):
    path.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def chunks(values, size):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def event_slug(link):
    url = urlparse(link or "")
    parts = url.path.strip("/").split("/")
    return parts[1] if url.hostname in MARKET_HOSTS and len(parts) >= 2 and parts[0] == "event" else None


def gamma_series(series):
    events = []
    for offset in range(0, 5000, 50):
        batch = fetch(f"{GAMMA}/events", {
            "series_slug": series, "closed": "true", "limit": 50, "offset": offset,
            "order": "endDate", "ascending": "true",
        })
        events.extend(event for event in batch if event.get("seriesSlug") == series)
        if len(batch) < 50:
            return events
    raise RuntimeError(f"Gamma series pagination limit reached for {series}")


def kalshi_series(series, through):
    collected = {}
    for endpoint, base in (("markets", {"status": "settled"}), ("historical/markets", {})):
        query = dict(base, series_ticker=series, limit=1000)
        seen_cursors = set()
        while True:
            page = fetch(f"{KALSHI}/{endpoint}", query)
            for market in page["markets"]:
                if market.get("result") in {"yes", "no"} and stamp(market["settlement_ts"]) <= through:
                    collected.setdefault(market["ticker"], [endpoint, market])
            cursor = page.get("cursor")
            if not cursor:
                break
            if cursor in seen_cursors:
                raise RuntimeError(f"Repeated Kalshi cursor for {series}")
            seen_cursors.add(cursor)
            query["cursor"] = cursor
    return list(collected.values())


def post_chunk(job):
    handle, platform, start, end = job
    response = fetch(f"{XTRACKER}/users/{handle}/posts", {
        "platform": platform, "startDate": iso(start), "endDate": iso(end),
    })
    if not response["success"]:
        raise ValueError(f"XTracker did not return posts for {handle}")
    return handle, [
        [post["platformId"], stamp(post["createdAt"]), stamp(post["importedAt"])]
        for post in response["data"] if post.get("createdAt") and post.get("importedAt")
    ]


def normalize(event, tracking, account):
    if not event.get("closed") or not event.get("startTime") or not event.get("endDate"):
        raise ValueError("missing_closed_window")
    start, end = stamp(event["startTime"]), stamp(event["endDate"])
    if tracking and (start, end) != (stamp(tracking["startDate"]), stamp(tracking["endDate"]) + 1):
        raise ValueError("window_mismatch")
    if end - start <= 6 * HOUR:
        raise ValueError("shorter_than_decision_horizon")
    if re.search(r"\b(?:X|Truth Social) (?:posts|tweets)\b", event["title"], re.I) is None and not tracking and not event.get("seriesSlug"):
        raise ValueError("unverified_count_scope")
    markets = []
    for market in event["markets"]:
        if "xtracker" not in market["description"].lower():
            raise ValueError("different_settlement_source")
        names = json.loads(market["outcomes"])
        tokens = json.loads(market["clobTokenIds"])
        settlement = list(map(float, json.loads(market["outcomePrices"])))
        if sorted(names) != ["No", "Yes"] or sorted(settlement) != [0, 1] or not market["closed"]:
            raise ValueError("invalid_binary_settlement")
        yes = names.index("Yes")
        label = market["groupItemTitle"]
        low, high = bucket(label)
        markets.append(dict(label=label, low=low, high=high, yes=int(settlement[yes]),
                            opened=stamp(market["acceptingOrdersTimestamp"]), closed=stamp(market["closedTime"]),
                            token=tokens[yes], condition_id=market["conditionId"], price_history={}))
    markets.sort(key=lambda market: market["low"])
    left = 0
    for market in markets:
        if market["low"] != left:
            raise ValueError("incomplete_ladder")
        left = None if market["high"] is None else market["high"] + 1
    if left is not None or sum(market["yes"] for market in markets) != 1:
        raise ValueError("incomplete_ladder_or_outcome")
    days = (datetime.fromtimestamp(end, EASTERN) - datetime.fromtimestamp(start, EASTERN)).total_seconds() / DAY
    return dict(slug=event["slug"], account=account, series=event.get("seriesSlug"), days=days,
                start=start, end=end, markets=markets)


def check_prices(event):
    decision = event["end"] - 6 * HOUR
    eligible = [m for m in event["markets"] if m["opened"] <= decision < m["closed"]]
    prices = history_at([m["token"] for m in eligible], decision)
    for market in eligible:
        if market["token"] in prices:
            market["price_history"]["6"] = prices[market["token"]]
    return event


def collect_polymarket(directory, through):
    records = fetch(f"{XTRACKER}/trackings", {"activeOnly": "false"})["data"]
    accounts = defaultdict(list)
    by_slug = {}
    for record in records:
        accounts[record["user"]["handle"]].append(record)
        if slug := event_slug(record.get("marketLink")):
            by_slug[slug] = record
    with ThreadPoolExecutor(max_workers=8) as pool:
        linked_batches = [pool.submit(fetch, f"{GAMMA}/events?" + urlencode({"slug": batch, "limit": 50}, doseq=True))
                          for batch in chunks(sorted(by_slug), 25)]
        linked = {event["slug"]: event for job in linked_batches for event in job.result()
                  if event["slug"] in by_slug}
        series_accounts = {event["seriesSlug"]: by_slug[slug]["user"]["handle"] for slug, event in linked.items()
                           if event.get("seriesSlug") and event.get("title") == by_slug[slug]["title"]}
        series_accounts.update({series: "elonmusk" for series in EXTRA_POLY_SERIES if series.startswith("elon")})
        series_accounts["andrew-tate-tweets"] = "Cobratate"
        event_map = dict(linked)
        failed_series = {}
        jobs = {series: pool.submit(gamma_series, series) for series in sorted(series_accounts)}
        for series, job in jobs.items():
            try:
                event_map.update((event["slug"], event) for event in job.result())
            except HTTPError as error:
                failed_series[series] = error.code
        if failed_series:
            print(f"Series endpoint errors; using independently linked listings: {failed_series}", flush=True)
        candidates, rejected = [], []
        for slug, raw in sorted(event_map.items()):
            tracking = by_slug.get(slug)
            handle = tracking["user"]["handle"] if tracking else series_accounts.get(raw.get("seriesSlug"))
            if not handle or not raw.get("endDate") or stamp(raw["endDate"]) > through or not raw.get("closed"):
                continue
            try:
                candidates.append(normalize(raw, tracking, handle))
            except (KeyError, ValueError, TypeError) as exc:
                rejected.append([handle, slug, str(exc)])
        save(directory / "poly_discovery.json", {
            "trackings": len(records), "linked": len(by_slug), "linked_found": len(linked),
            "accounts": {key: {"trackings": len(rows), "platform": rows[0]["user"]["platform"],
                               "linked": sum(bool(event_slug(r.get("marketLink"))) for r in rows),
                               "begin": min(stamp(r["startDate"]) for r in rows)} for key, rows in accounts.items()},
            "series": series_accounts, "series_request_errors": failed_series, "rejected": rejected, "validated_events": len(candidates),
        })
        print(f"Discovered {len(candidates)} Polymarket ladders. Fetching prices and tracker timestamps.", flush=True)
        start = {h: int(min(stamp(t["startDate"]) for t in ts)) for h, ts in accounts.items()}
        post_jobs = [(h, ts[0]["user"]["platform"], at, min(at + 7 * DAY, through))
                     for h, ts in accounts.items() if any(e["account"] == h for e in candidates)
                     for at in range(start[h], through, 7 * DAY)]
        saves = [pool.submit(post_chunk, job) for job in post_jobs]
        events = list(pool.map(check_prices, candidates))
        posts = defaultdict(dict)
        for job in saves:
            handle, rows = job.result()
            posts[handle].update((pid, [created, imported]) for pid, created, imported in rows)
    data = {"through": through, "events": events, "starts": start,
            "posts": {handle: sorted(values.values()) for handle, values in posts.items()}}
    save(directory / "poly_post_corpus.json", data)
    save(directory / "musk48_corpus.json", musk48_corpus(data))


def musk48_corpus(data):
    return {"through": data["through"], "post_start": data["starts"]["elonmusk"], "post_end": data["through"],
            "posts": data["posts"]["elonmusk"],
            "events": [e for e in data["events"]
                       if e["account"] == "elonmusk" and e["series"] == "elon-tweets-48h" and e["days"] == 2.0]}


def collect_kalshi(directory, through):
    series = fetch(f"{KALSHI}/series")["series"]
    selected = {s["ticker"]: {"title": s["title"], "settlement_sources": s.get("settlement_sources"),
                               "series_contract_url": s.get("contract_url")}
                for s in series if SERIES_PATTERN.search(f'{s["ticker"]} {s["title"]}')}
    tickets = sorted(selected.keys() - NON_COUNT_SERIES)
    with ThreadPoolExecutor(max_workers=5) as pool:
        for ticker, markets in zip(tickets, pool.map(kalshi_series, tickets, [through] * len(tickets))):
            selected[ticker]["markets"] = markets
            print(f"{ticker}: {len(markets)} settled contracts", flush=True)
    save(directory / "kalshi_post_catalog.json", {"through": through, "series_scanned": len(series), "candidates": selected})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("venue", choices=("polymarket", "kalshi"))
    parser.add_argument("--through", default="2026-12-07T22:59:00Z")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    through = int(stamp(args.through))
    if args.venue == "kalshi":
        collect_kalshi(args.output, through)
    else:
        collect_polymarket(args.output, through)


if __name__ == "__main__":
    main()
