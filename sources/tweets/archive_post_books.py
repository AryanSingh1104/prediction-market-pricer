"""Read archived Polymarket best quotes and displayed sizes at fixed six-hour cutoffs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

PENDULUM_URL = "https://dl.pendulumflow.com/v3.1"


def moment(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def obtain(url, name, cache, reuse):
    for directory in (cache, *reuse):
        local = directory / name
        if local.exists():
            return local
    local = cache / name
    temporary = local.with_suffix(local.suffix + ".partial")
    subprocess.run(
        ["curl", "-fsSL", "--max-time", "90", "--retry", "2", url, "-o", str(temporary)],
        check=True, capture_output=True,
    )
    temporary.replace(local)
    return local


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def partition(cutoff, cache, reuse):
    preceding = cutoff - timedelta(hours=1)
    key = preceding.strftime("%Y-%m-%dT%H")
    origin = f"{PENDULUM_URL}/{preceding.strftime('%Y-%m-%d/%H')}"
    manifest_name = f"{key}.manifest.json"
    manifest_url = f"{origin}/{manifest_name}"
    manifest = json.loads(obtain(manifest_url, manifest_name, cache, reuse).read_text())
    parts = []
    for part in manifest["files"]:
        if part["role"] != "lean" or part["category"] != "pop-culture":
            continue
        tag = part.get("sub_tag") or ""
        if tag and not any(word in tag for word in ("musk", "elon", "tweet", "truth", "post")):
            continue
        name = part["file"]
        url = f"{origin}/{name}"
        local = obtain(url, name, cache, reuse)
        if sha256(local) != part["sha256"]:
            raise ValueError(f"Checksum mismatch: {name}")
        parts.append({"url": url, "sha256": part["sha256"], "local": str(local)})
    if not parts:
        raise ValueError(f"No appropriate pop-culture lean partition in {key}")
    return {"manifest_url": manifest_url, "generation": manifest["generation"], "parts": parts}


def extract(db, cutoff, contracts, partition_info):
    pairs = [(row["condition_id"][2:], format(int(row["yes_token"]), "064x")) for row in contracts]
    cutoff_ms = int(cutoff.timestamp() * 1000)
    db.execute("CREATE OR REPLACE TEMP TABLE targets (market BLOB, token BLOB)")
    db.executemany("INSERT INTO targets VALUES (unhex(?), unhex(?))", pairs)
    db.execute("""
        CREATE OR REPLACE TEMP TABLE quote_rows AS
        SELECT p.market, p.asset_id, p.event_type, epoch_ms(p.timestamp) AS venue_ms,
            epoch_ms(p.timestamp) + p.recv_lag_ms AS received_ms, p.row_ordinal,
            p.best_bid, p.best_ask, p.bids, p.asks, p.side, p.price, p.size
        FROM read_parquet(?) p JOIN targets t ON p.market=t.market AND p.asset_id=t.token
        WHERE p.event_type IN ('book', 'price_change', 'best_bid_ask')
          AND epoch_ms(p.timestamp) <= ?
          AND epoch_ms(p.timestamp) + p.recv_lag_ms BETWEEN ? AND ?
    """, [[part["local"] for part in partition_info["parts"]], cutoff_ms, cutoff_ms - 3_600_000, cutoff_ms])
    query = """
        WITH latest_quote AS (
            SELECT market, asset_id, received_ms, venue_ms, best_bid, best_ask, event_type
            FROM quote_rows
            WHERE event_type IN ('price_change', 'best_bid_ask')
            QUALIFY row_number() OVER (
                PARTITION BY market, asset_id
                ORDER BY received_ms DESC, venue_ms DESC, row_ordinal DESC
            ) = 1
        ), levels AS (
            SELECT l.market, l.asset_id, l.venue_ms, l.received_ms,
                   CASE WHEN s.direction='BUY' THEN l.best_bid ELSE l.best_ask END AS price,
                   s.direction
            FROM latest_quote l CROSS JOIN (VALUES ('BUY'),('SELL')) s(direction)
        ), latest_depth AS (
            SELECT l.market, l.asset_id, l.direction, t.received_ms,
                CASE
                  WHEN t.event_type != 'book' THEN t.size
                  WHEN l.direction='BUY' THEN list_first(list_transform(
                       list_filter(t.bids, level -> level.price = l.price), level -> level.size))
                  ELSE list_first(list_transform(
                       list_filter(t.asks, level -> level.price = l.price), level -> level.size))
                END AS size
            FROM levels l
            JOIN quote_rows t ON t.market=l.market AND t.asset_id=l.asset_id
                 AND t.venue_ms <= l.venue_ms AND t.received_ms <= l.received_ms
            WHERE l.price > 0 AND l.price < 1 AND (
                t.event_type='book' OR (t.event_type='price_change'
                AND upper(t.side)=l.direction AND t.price=l.price)
            )
            QUALIFY row_number() OVER (
                PARTITION BY l.market, l.asset_id, l.direction
                ORDER BY t.venue_ms DESC, t.received_ms DESC, t.row_ordinal DESC
            ) = 1
        )
        SELECT lower(hex(l.market)), l.received_ms, l.best_bid, l.best_ask, l.event_type,
               bid.size, ask.size, bid.received_ms, ask.received_ms
        FROM latest_quote l
        LEFT JOIN latest_depth bid ON bid.market=l.market AND bid.asset_id=l.asset_id AND bid.direction='BUY'
        LEFT JOIN latest_depth ask ON ask.market=l.market AND ask.asset_id=l.asset_id AND ask.direction='SELL'
    """
    quotes = {}
    for condition, quote_ms, bid, ask, event_type, bid_size, ask_size, bid_depth_ms, ask_depth_ms in db.execute(query).fetchall():
        num = lambda x: float(x) if x is not None else None
        age = lambda t: (cutoff_ms - t) / 1000 if t is not None else None
        quotes[f"0x{condition}"] = {
            "quote_received_at": stamp(moment(quote_ms / 1000)),
            "quote_age_seconds": age(quote_ms), "quote_event": event_type,
            "bid": num(bid), "ask": num(ask),
            "bid_size": num(bid_size), "ask_size": num(ask_size),
            "bid_depth_age_seconds": age(bid_depth_ms), "ask_depth_age_seconds": age(ask_depth_ms),
        }
    return quotes



def replay(archive_dir, reuse, events, output):
    output.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)
    targets = defaultdict(list)
    for event in events.values():
        cutoff = moment(event["end"]) - timedelta(hours=6)
        for market in event["markets"]:
            if moment(market["opened"]) <= cutoff < moment(market["closed"]):
                targets[cutoff].append({
                    "event_id": event["slug"], "condition_id": market["condition_id"],
                    "yes_token": market["token"],
                })
    hours = {(cutoff + timedelta(seconds=offset)).replace(minute=0, second=0, microsecond=0)
             for cutoff in targets for offset in (0, 5)}
    jobs = sorted(hours | {hour + timedelta(hours=1) for hour in hours})

    def lookup(hour):
        try:
            return partition(hour, archive_dir, reuse)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            return {"error": str(exc)}

    with ThreadPoolExecutor(max_workers=8) as pool:
        archives = dict(zip(jobs, pool.map(lookup, jobs)))
    db = duckdb.connect()
    db.execute("SET TimeZone='UTC'; SET threads=2;")
    errors = {}
    extracted = [[], []]
    for cutoff, candidates in sorted(targets.items()):
        for index, offset in enumerate((0, 5)):
            target = cutoff + timedelta(seconds=offset)
            hour = target.replace(minute=0, second=0, microsecond=0)
            parts = archives[hour].get("parts", [])
            if target > hour:
                parts = parts + archives[hour + timedelta(hours=1)].get("parts", [])
                if "error" in archives[hour + timedelta(hours=1)]:
                    errors[f"{stamp(cutoff)} plus {offset}s"] = "current hour unavailable"
                    continue
            if "error" in archives[hour]:
                errors[f"{stamp(cutoff)} plus {offset}s"] = "preceding hour unavailable"
                continue
            records = extract(db, target, candidates, {"parts": parts})
            for candidate in candidates:
                extracted[index].append({
                    **candidate, **records.get(candidate["condition_id"], {}),
                })
    fields = ["event_id", "condition_id", "yes_token", "quote_received_at", "quote_age_seconds", "quote_event",
              "bid", "ask", "bid_size", "ask_size", "bid_depth_age_seconds", "ask_depth_age_seconds"]
    for offset, rows in zip((0, 5), extracted):
        with (output / f"post_quotes_{offset}s.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    summary = {
        "requested_events": len(events), "cutoffs": len(targets), "archive_gaps": errors,
        "events_at_decision": len({row["event_id"] for row in extracted[0]}),
        "events_after_five_seconds": len({row["event_id"] for row in extracted[1]}),
        "archive_license": "Pendulum Flow CC BY-NC 4.0",
        "attribution": "https://archive.pendulumflow.com/credits",
    }
    (output / "post_quote_coverage.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2), flush=True)


def main():
    from post_signal import PostArchive, SPLIT, build, read

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--musk", required=True, type=Path)
    parser.add_argument("--transfer", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--reuse-cache", type=Path, action="append", default=[])
    args = parser.parse_args()
    musk = read(args.musk)
    other = read(args.transfer)
    sets = defaultdict(list)
    for event in other["events"]:
        sets[event["account"], round(event["days"], 1)].append(event)
    master_rows, _ = build(musk["events"], PostArchive(musk["posts"]), musk["post_start"])
    allowed = {row.slug for row in master_rows if row.start >= SPLIT}
    for (account, days), source in sets.items():
        if account == "elonmusk" and days == 2.0:
            continue
        rows, _ = build(source, PostArchive(other["posts"].get(account, [])), other["starts"][account])
        allowed.update(row.slug for row in rows if row.start >= SPLIT)
    events = {m["slug"]: m for m in other["events"] + musk["events"] if m["slug"] in allowed}
    replay(args.cache, args.reuse_cache, events, args.output)


if __name__ == "__main__":
    main()
