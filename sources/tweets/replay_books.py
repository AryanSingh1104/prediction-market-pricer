"""Read-only Polymarket Musk quote replay on the preexisting late holdout."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from statistics import mean

import duckdb

ARCHIVE = "https://dl.pendulumflow.com/v3.1"
FIRST_CUTOFF = "2026-10-27"
FIXED_MODEL_SHARE = 0.20
MIN_EDGE = 0.02
MAX_AGE_SECONDS = 120.0
FEE_RATE = Decimal("0.01")


def utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def fetch(url, path):
    if path.exists():
        return
    target = path.with_suffix(path.suffix + ".partial")
    subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--location", "--max-time", "60",
         "--retry", "1", "--output", str(target), url],
        check=True,
    )
    target.replace(path)


def fetch_partition(cutoff, cache):
    preceding_hour = cutoff - timedelta(hours=1)
    day, hour = preceding_hour.strftime("%Y-%m-%d"), preceding_hour.strftime("%H")
    key = f"{day}T{hour}"
    origin = f"{ARCHIVE}/{day}/{hour}"
    manifest_name = f"{key}.manifest.json"
    fetch(f"{origin}/{manifest_name}", cache / manifest_name)
    manifest = json.loads((cache / manifest_name).read_text())
    entries = [
        part for part in manifest["files"]
        if part["category"] == "pop-culture" and part["role"] == "lean"
        and part["sub_tag"] in (None, "elon-musk", "elon-musk-tweets")
    ]
    if not entries:
        raise ValueError(f"No pop culture data in {key}")
    sources = []
    for part in entries:
        path = cache / part["file"]
        url = f"{origin}/{part['file']}"
        fetch(url, path)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if sha != part["sha256"]:
            raise ValueError(f"SHA mismatch for {url}")
        sources.append({"url": url, "sha256": sha, "path": str(path)})
    return cutoff, {
        "manifest": f"{origin}/{manifest_name}",
        "generation": manifest["generation"],
        "sources": sources,
    }


def load_forecasts(args):
    events = json.loads(args.history.read_text())["events"]
    tokens = {
        market["condition_id"]: format(int(market["token"]), "064x")
        for event in events for market in event["markets"]
    }
    with args.predictions.open(newline="") as stream:
        return [
            {**row, "asset_hex": tokens[row["contract_id"]]}
            for row in csv.DictReader(stream)
            if row["period"] == "holdout" and row["horizon_hours"] == "24"
            and row["market_active"] == "1" and row["as_of_utc"][:10] >= FIRST_CUTOFF
        ]


def quotes_at_cutoff(db, rows, sources):
    tokens = [(row["contract_id"][2:], row["asset_hex"]) for row in rows]
    snapshots = {utc(row["as_of_utc"]) for row in rows}
    if len(snapshots) != 1:
        raise ValueError("Expected one snapshot for a partition")
    cutoff_time = snapshots.pop()
    cutoff_ms = int(cutoff_time.timestamp() * 1000)
    start_ms = cutoff_ms - 3600 * 1000
    db.execute("CREATE OR REPLACE TEMP TABLE contracts (market BLOB, asset BLOB)")
    db.executemany("INSERT INTO contracts VALUES (unhex(?), unhex(?))", tokens)
    db.execute("""
        CREATE OR REPLACE TEMP TABLE tape AS
        SELECT p.market, p.asset_id, p.event_type, epoch_ms(p.timestamp) AS venue_ms,
            epoch_ms(p.timestamp) + p.recv_lag_ms AS received_ms,
            p.row_ordinal, p.best_bid, p.best_ask, p.bids, p.asks, p.side, p.price, p.size
        FROM read_parquet(?) p
        JOIN contracts c ON c.market=p.market AND c.asset=p.asset_id
        WHERE p.event_type IN ('price_change', 'best_bid_ask', 'book')
          AND epoch_ms(p.timestamp) <= ?
          AND epoch_ms(p.timestamp) + p.recv_lag_ms BETWEEN ? AND ?
        """, [[source["path"] for source in sources], cutoff_ms, start_ms, cutoff_ms])
    quote_sql = """
        WITH latest AS (
            SELECT market, asset_id, received_ms, venue_ms, best_bid, best_ask
            FROM tape
            WHERE event_type IN ('price_change', 'best_bid_ask')
            QUALIFY row_number() OVER (
                PARTITION BY market, asset_id
                ORDER BY received_ms DESC, venue_ms DESC, row_ordinal DESC
            ) = 1
        ), size_at_ask AS (
            SELECT l.market, l.asset_id,
                   CASE WHEN t.event_type = 'book'
                        THEN list_first(list_transform(list_filter(t.asks, x -> x.price = l.best_ask), x -> x.size))
                        ELSE t.size END AS ask_size
            FROM latest l
            JOIN tape t ON t.market=l.market AND t.asset_id=l.asset_id
                       AND t.venue_ms <= l.venue_ms AND t.received_ms <= l.received_ms
            WHERE t.event_type = 'book'
               OR (t.event_type = 'price_change' AND upper(t.side) = 'SELL' AND t.price = l.best_ask)
            QUALIFY row_number() OVER (
                PARTITION BY l.market, l.asset_id
                ORDER BY t.venue_ms DESC, t.received_ms DESC, t.row_ordinal DESC
            ) = 1
        )
        SELECT lower(hex(l.market)), l.best_bid, l.best_ask,
               (? - l.received_ms) / 1000.0 AS age, s.ask_size
        FROM latest l LEFT JOIN size_at_ask s ON s.market=l.market AND s.asset_id=l.asset_id
    """
    return {market: (float(bid) if bid is not None else None,
                     float(ask) if ask is not None else None, age,
                     float(size) if size is not None else None)
            for market, bid, ask, age, size in db.execute(quote_sql, [cutoff_ms]).fetchall()}


def taker_fee(price):
    p = Decimal(str(price))
    fee = (FEE_RATE * p * (1 - p)).quantize(Decimal("0.00001"), ROUND_HALF_UP)
    return float(fee)


def evaluate(rows):
    by_event = defaultdict(list)
    for row in rows:
        by_event[row["event_id"]].append(row)
    events = []
    for event_id, group in sorted(by_event.items(), key=lambda pair: pair[1][0]["as_of_utc"]):
        available = [row for row in group if row["midpoint"] is not None]
        if not available:
            continue
        scores = {}
        signals = {}
        for predictor in ("midpoint", "p_model", "p_adjusted"):
            scores[predictor] = {
                "brier": mean((row[predictor]-row["outcome"])**2 for row in available),
                "log_loss": mean(-math.log(max(1e-6, min(1 - 1e-6,
                    row[predictor] if row["outcome"] else 1 - row[predictor]))) for row in available),
            }
        for choice in ("p_model", "p_adjusted"):
            candidates = [
                (row[choice] - row["ask"] - taker_fee(row["ask"]), row["contract_id"], row)
                for row in available if row["ask_size"] is not None and row["ask_size"] >= 1
            ]
            selected = max(candidates, default=None)
            signals[choice] = None
            if selected is None or selected[0] < MIN_EDGE:
                continue
            edge, _, row = selected
            fee = taker_fee(row["ask"])
            signals[choice] = {
                "contract_id": row["contract_id"], "bucket": row["bucket"], "edge": edge,
                "p_yes": row[choice], "ask": row["ask"], "ask_size": row["ask_size"],
                "fee_usd": fee, "outcome": row["outcome"],
                "modeled_settlement_net_usd": row["outcome"] - row["ask"] - fee,
            }
        events.append({
            "event_id": event_id, "as_of_utc": group[0]["as_of_utc"],
            "active_contracts": len(group), "valid_two_sided_quotes": len(available),
            "valid_quotes_with_one_share_displayed": sum(
                1 for row in available if row["ask_size"] is not None and row["ask_size"] >= 1
            ),
            "scores": scores, "signals": signals,
        })
    scenario = {}
    for predictor in ("p_model", "p_adjusted"):
        signals = [e["signals"][predictor] for e in events if e["signals"][predictor] is not None]
        scenario[predictor] = {
            "signals": len(signals),
            "modeled_settlement_net_usd": sum(s["modeled_settlement_net_usd"] for s in signals) if signals else None,
        }
    return {
        "events": events, "scenario": scenario,
        "event_equal_weighted_scores": {
            prediction: {
                metric: mean(event["scores"][prediction][metric] for event in events)
                for metric in ("brier", "log_loss")
            }
            for prediction in ("midpoint", "p_model", "p_adjusted")
        } if events else {},
    }


def run(args):
    forecasts = load_forecasts(args)
    by_cutoff = defaultdict(list)
    for row in forecasts:
        by_cutoff[utc(row["as_of_utc"])].append(row)
    if not by_cutoff:
        raise ValueError("No post-October 27 holdout events")
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        sources = dict(pool.map(lambda cutoff: fetch_partition(cutoff, args.cache), sorted(by_cutoff)))
    db = duckdb.connect()
    db.execute("SET TimeZone='UTC'; SET threads=2;")
    output = []
    for cutoff, rows in sorted(by_cutoff.items()):
        observations = quotes_at_cutoff(db, rows, sources[cutoff]["sources"])
        for row in rows:
            bid, ask, age, size = observations.get(row["contract_id"][2:], (None, None, None, None))
            midpoint = None
            if (
                bid is not None and ask is not None and age is not None
                and 0 < bid <= ask < 1 and 0 <= age <= MAX_AGE_SECONDS
            ):
                midpoint = (bid + ask) / 2
            p_model = float(row["p_model"])
            output.append({
                "event_id": row["event_id"], "as_of_utc": row["as_of_utc"], "bucket": row["bucket"],
                "contract_id": row["contract_id"], "outcome": int(row["outcome"]), "p_model": p_model,
                "historical_mark": float(row["market_price"]) if row["market_price"] else None,
                "bid": bid, "ask": ask, "age_seconds": age, "ask_size": size, "midpoint": midpoint,
                "p_adjusted": midpoint + FIXED_MODEL_SHARE * (p_model - midpoint)
                if midpoint is not None else None,
            })
    result = evaluate(output)
    result["input_snapshots_utc"] = [cutoff.isoformat() for cutoff in sorted(by_cutoff)]
    result["selected_active_rows"] = len(output)
    result["settings"] = {
        "fundamental_share_in_adjusted_model": FIXED_MODEL_SHARE,
        "min_net_gap_usd": MIN_EDGE, "illustrative_fee_rate": float(FEE_RATE),
        "maximum_quote_age_seconds": MAX_AGE_SECONDS,
        "min_displayed_ask_shares": 1,
    }
    result["sources"] = {
        cutoff.isoformat(): {
            **provenance,
            "sources": [{k: v for k, v in entry.items() if k != "path"}
                        for entry in provenance["sources"]],
        }
        for cutoff, provenance in sources.items()
    }
    result["archive_license"] = "CC BY-NC 4.0; archive.pendulumflow.com"
    (args.output / "book_replay_metrics.json").write_text(json.dumps(result, indent=2) + "\n")
    with (args.output / "book_replay_quotes.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(output[0]))
        writer.writeheader()
        writer.writerows(output)
    print(json.dumps({key: result[key] for key in ("selected_active_rows", "scenario", "event_equal_weighted_scores")}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("cache"))
    parser.add_argument("--output", type=Path, default=Path("."))
    run(parser.parse_args())


if __name__ == "__main__":
    main()
