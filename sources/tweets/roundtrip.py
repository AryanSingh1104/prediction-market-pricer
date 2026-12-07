"""Replay the frozen 24h Musk YES entries with a scheduled intraperiod exit."""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import duckdb

try:
    from replay_books import MAX_AGE_SECONDS, fetch_partition, taker_fee, utc
except ModuleNotFoundError as error:
    if error.name != "replay_books":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books"))
    from replay import MAX_AGE_SECONDS, fetch_partition, taker_fee, utc

EXIT_HOURS_BEFORE_END = 6
MIN_DISPLAYED_SHARES = 5


def position_rows(entry_path, forecasts_path, history_path):
    entry_sample = json.loads(entry_path.read_text())
    history = json.loads(history_path.read_text())["events"]
    yes_tokens = {
        market["condition_id"]: format(int(market["token"]), "064x")
        for event in history for market in event["markets"]
    }
    with forecasts_path.open(newline="") as stream:
        metadata = {
            row["contract_id"]: row for row in csv.DictReader(stream)
            if row["horizon_hours"] == str(EXIT_HOURS_BEFORE_END)
        }

    for event in entry_sample["events"]:
        for strategy, entry in event["signals"].items():
            if not entry:
                continue
            ticker = entry["contract_id"]
            reference = metadata[ticker]
            exit_at = utc(reference["as_of_utc"])
            if exit_at - utc(event["as_of_utc"]) != timedelta(hours=18):
                raise ValueError(f"Out-of-schedule exit for {ticker}")
            if int(reference["outcome"]) != entry["outcome"]:
                raise ValueError(f"Inconsistent settlement for {ticker}")
            if entry["ask_size"] < MIN_DISPLAYED_SHARES:
                raise ValueError(f"Insufficient entry size for {ticker}")
            yield {
                "strategy": strategy,
                "event_id": event["event_id"], "contract_id": ticker, "bucket": entry["bucket"],
                "outcome": entry["outcome"], "entry_utc": event["as_of_utc"],
                "entry_ask": entry["ask"], "entry_ask_size": entry["ask_size"],
                "entry_fee": entry["fee_usd"], "entry_net_edge": entry["edge"],
                "scheduled_exit_utc": reference["as_of_utc"],
                "market_closed_utc": reference["market_closed_utc"],
                "active_at_exit": reference["market_active"] == "1",
                "asset_hex": yes_tokens[ticker],
            }


def bid_observations(db, positions, sources):
    timestamps = {utc(position["scheduled_exit_utc"]) for position in positions}
    if len(timestamps) != 1:
        raise ValueError("Each partition must use a single forecast cutoff")
    timestamp = timestamps.pop()
    cutoff_ms = int(timestamp.timestamp() * 1000)
    ids = sorted({(position["contract_id"][2:], position["asset_hex"]) for position in positions})
    db.execute("CREATE OR REPLACE TEMP TABLE contracts (market BLOB, asset BLOB)")
    db.executemany("INSERT INTO contracts VALUES (unhex(?), unhex(?))", ids)
    db.execute("""
        CREATE OR REPLACE TEMP TABLE quote_tape AS
        SELECT p.market, p.asset_id, p.event_type, epoch_ms(p.timestamp) AS venue_ms,
            epoch_ms(p.timestamp) + p.recv_lag_ms AS received_ms,
            p.row_ordinal, p.best_bid, p.best_ask, p.bids, p.side, p.price, p.size
        FROM read_parquet(?) p
        JOIN contracts c ON c.market = p.market AND c.asset = p.asset_id
        WHERE p.event_type IN ('price_change', 'best_bid_ask', 'book')
          AND epoch_ms(p.timestamp) <= ?
          AND epoch_ms(p.timestamp) + p.recv_lag_ms BETWEEN ? AND ?
    """, [[source["path"] for source in sources], cutoff_ms, cutoff_ms - 3_600_000, cutoff_ms])
    quote_sql = """
        WITH latest AS (
            SELECT market, asset_id, received_ms, venue_ms, best_bid, best_ask
            FROM quote_tape
            WHERE event_type IN ('price_change', 'best_bid_ask')
            QUALIFY row_number() OVER (
                PARTITION BY market, asset_id
                ORDER BY received_ms DESC, venue_ms DESC, row_ordinal DESC
            ) = 1
        ), size_at_bid AS (
            SELECT l.market, l.asset_id,
                   CASE WHEN t.event_type = 'book'
                        THEN list_first(list_transform(list_filter(t.bids, x -> x.price = l.best_bid), x -> x.size))
                        ELSE t.size END AS bid_size
            FROM latest l
            JOIN quote_tape t ON t.market = l.market AND t.asset_id = l.asset_id
                       AND t.venue_ms <= l.venue_ms AND t.received_ms <= l.received_ms
            WHERE t.event_type = 'book'
               OR (t.event_type = 'price_change' AND upper(t.side) = 'BUY' AND t.price = l.best_bid)
            QUALIFY row_number() OVER (
                PARTITION BY l.market, l.asset_id
                ORDER BY t.venue_ms DESC, t.received_ms DESC, t.row_ordinal DESC
            ) = 1
        )
        SELECT lower(hex(l.market)), l.best_bid, l.best_ask,
               (? - l.received_ms) / 1000.0 AS quote_age_seconds, s.bid_size
        FROM latest l LEFT JOIN size_at_bid s ON s.market = l.market AND s.asset_id = l.asset_id
    """
    return {
        f"0x{market}": {
            "exit_bid": float(bid) if bid is not None else None,
            "exit_ask": float(ask) if ask is not None else None,
            "exit_bid_size": float(size) if size is not None else None,
            "exit_quote_age_seconds": float(age),
        }
        for market, bid, ask, age, size in db.execute(quote_sql, [cutoff_ms]).fetchall()
    }


def classify(position, observation, archive_issue):
    if not position["active_at_exit"]:
        return "closed_before_exit"
    if archive_issue:
        return "archive_unavailable"
    if observation is None:
        return "no_quote_before_exit"
    age = observation["exit_quote_age_seconds"]
    bid, ask = observation["exit_bid"], observation["exit_ask"]
    size = observation["exit_bid_size"]
    if not 0 <= age <= MAX_AGE_SECONDS:
        return "stale_quote"
    if bid is None or not 0 < bid < 1 or (ask is not None and bid > ask):
        return "no_valid_bid"
    if size is None or size < MIN_DISPLAYED_SHARES:
        return "insufficient_displayed_bid"
    return "hypothetical_exit_at_bid"


def analyze_position(position, observation, archive_issue):
    status = classify(position, observation, archive_issue)
    exited = status == "hypothetical_exit_at_bid"
    exit_bid = observation["exit_bid"] if exited else None
    exit_fee = taker_fee(exit_bid) if exited else None
    entry_cost = position["entry_ask"] + position["entry_fee"]
    roundtrip = round(exit_bid - exit_fee - entry_cost, 5) if exited else None
    hold = round(position["outcome"] - entry_cost, 5)
    return {
        **{key: value for key, value in position.items() if key != "asset_hex"},
        "exit_bid": None, "exit_ask": None, "exit_bid_size": None, "exit_quote_age_seconds": None,
        **(observation or {}),
        "status": status, "exit_fee": exit_fee,
        "per_share_roundtrip_net": roundtrip,
        "per_share_hold_to_settlement_net": hold,
        "per_share_exit_or_settle_net": roundtrip if exited else hold,
    }


def aggregate(rows):
    by_strategy = defaultdict(list)
    for row in rows:
        by_strategy[row["strategy"]].append(row)
    result = {}
    for model, group in by_strategy.items():
        exits = [row for row in group if row["per_share_roundtrip_net"] is not None]
        failed = [row for row in group if row["per_share_roundtrip_net"] is None]
        result[model] = {
            "entries": len(group), "quoted_exits": len(exits), "failed_exits": len(failed),
            "completed_exit_per_share_net_sum": round(sum(
                row["per_share_roundtrip_net"] for row in exits), 5) if exits else None,
            "failed_exits_settled_per_share_net_sum": round(sum(
                row["per_share_hold_to_settlement_net"] for row in failed), 5) if failed else None,
            "all_entries_exit_or_settle_net_sum": round(sum(
                row["per_share_exit_or_settle_net"] for row in group), 5),
            "all_entries_hold_to_settlement_net_sum": round(sum(
                row["per_share_hold_to_settlement_net"] for row in group), 5),
        }
    return result


def run(args):
    entries = list(position_rows(args.entry, args.predictions, args.history))
    if not entries:
        raise ValueError("No frozen entry signals found")
    by_exit = defaultdict(list)
    for entry in entries:
        if entry["active_at_exit"]:
            by_exit[utc(entry["scheduled_exit_utc"])].append(entry)
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)

    def retrieve(cutoff):
        try:
            return fetch_partition(cutoff, args.cache)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            return cutoff, {"error": str(error)}

    with ThreadPoolExecutor(max_workers=3) as pool:
        downloaded = dict(pool.map(retrieve, sorted(by_exit)))
    db = duckdb.connect()
    db.execute("SET TimeZone='UTC'; SET threads=2;")
    observations = {
        cutoff: bid_observations(db, group, downloaded[cutoff]["sources"])
        for cutoff, group in by_exit.items() if "sources" in downloaded[cutoff]
    }
    rows = [
        analyze_position(position,
            observations.get(utc(position["scheduled_exit_utc"]), {}).get(position["contract_id"]),
            downloaded.get(utc(position["scheduled_exit_utc"]), {}).get("error"))
        for position in entries
    ]
    result = {
        "strategy_totals": aggregate(rows), "positions": rows,
        "min_displayed_shares": MIN_DISPLAYED_SHARES,
        "exit_after_entry_hours": 18, "exit_hours_before_end": EXIT_HOURS_BEFORE_END,
        "settings": {
            "quote_age_limit_seconds": MAX_AGE_SECONDS,
            "fee_scenario": "1% * price * (1-price), rounded to 5 decimals on each leg",
            "failed_exit_fallback": "Hold the position to its observed settlement",
            "fill_basis": "Hypothetical at archived displayed bid; no fill or execution claim",
        },
        "sources": {
            cutoff.isoformat(): {
                **provenance,
                **({"sources": [{key: value for key, value in item.items() if key != "path"}
                               for item in provenance["sources"]]} if "sources" in provenance else {}),
            }
            for cutoff, provenance in downloaded.items()
        },
    }
    (args.output / "roundtrip_metrics.json").write_text(json.dumps(result, indent=2) + "\n")
    with (args.output / "roundtrip_positions.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(result["strategy_totals"], indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("cache"))
    parser.add_argument("--output", type=Path, default=Path("."))
    run(parser.parse_args())


if __name__ == "__main__":
    main()
