"""Capture, replay and settle a read-only Polymarket Musk paper forecast."""

import argparse
import json
import math
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from statistics import mean
from urllib.error import URLError

from backtest import DAY, EASTERN, PostArchive, iso
from collect_post_markets import event_slug, read
from download import CLOB, GAMMA, XTRACKER, bucket, fetch, stamp
from edge_model import block_interval, market_preparation, pace_predictions
from live import order_books, refresh_posts
from post_signal import (
    QUOTE_AGE, SIX_HOURS, choose, fee, known_count, predictions, price_signals, recheck, weekly_metrics,
)
from score_snapshot import settled_winner
from trend_features import growth_forecast, growth_inputs
from validate_tweets import categorical_score

POLL_SECONDS = 5
DECISION_CAPTURE_AGE = 12
RECHECK_SECONDS = 5
RECHECK_GRACE = 3
POLICY = "musk_48h_6h_v1"


def discover():
    return fetch(f"{XTRACKER}/users/elonmusk/trackings", {"platform": "X", "activeOnly": "true"})["data"]


def live_candidate(record, previous_end=None):
    if not event_slug(record.get("marketLink")):
        return False
    start, end = stamp(record["startDate"]), stamp(record["endDate"]) + 1
    span = datetime.fromtimestamp(end, EASTERN) - datetime.fromtimestamp(start, EASTERN)
    return (span.total_seconds() == 2 * DAY and end - SIX_HOURS > time.time()
            and (previous_end is None or start >= previous_end))



def load_event(slug, records=None):
    metadata = fetch(f"{GAMMA}/events/slug/{slug}")
    if metadata["closed"] or metadata["seriesSlug"] != "elon-tweets-48h":
        raise ValueError("Paper capture supports open Polymarket Musk 48-hour contracts")
    start, end = stamp(metadata["startTime"]), stamp(metadata["endDate"])
    record = next((r for r in (records if records is not None else discover())
                   if event_slug(r.get("marketLink")) == slug), None)
    days = datetime.fromtimestamp(end, EASTERN) - datetime.fromtimestamp(start, EASTERN)
    if (not record or stamp(record["startDate"]) != start or stamp(record["endDate"]) + 1 != end
            or days.total_seconds() != 2 * DAY):
        raise ValueError("Tracker, settlement window or event family does not match")
    markets = []
    for contract in metadata["markets"]:
        if "xtracker" not in contract["description"].lower():
            raise ValueError("Unexpected settlement source")
        low, high = bucket(contract["groupItemTitle"])
        index = json.loads(contract["outcomes"]).index("Yes")
        markets.append({"condition_id": contract["conditionId"], "low": low, "high": high,
                        "token": json.loads(contract["clobTokenIds"])[index],
                        "accepting_orders": bool(contract["acceptingOrders"]),
                        "label": contract["groupItemTitle"]})
    markets.sort(key=lambda m: m["low"])
    left = 0
    for market in markets:
        if market["low"] != left:
            raise ValueError("Invalid count ladder partition")
        left = None if market["high"] is None else market["high"] + 1
    if left is not None:
        raise ValueError("Missing upper tail")
    return {"slug": slug, "start": start, "end": end, "markets": markets, "decision": end - SIX_HOURS}


def live_quotes(markets):
    book, received_utc = order_books([market["token"] for market in markets if market["accepting_orders"]])
    received = stamp(received_utc)
    quotes = []
    for market in markets:
        quote = book.get(market["token"])
        if quote is None:
            quotes.append(None)
            continue
        age = received - stamp(quote["order_book_updated_utc"])
        quotes.append({
            "bid": quote["yes_bid"], "ask": quote["yes_ask"], "size": quote["yes_ask_size"],
            "age": age, "depth_age": age, "server_timestamp": quote["order_book_updated_utc"],
        })
    return received, quotes


def poll_posts(event, first_seen):
    start = min(event["start"], event["decision"] - 12 * 3600)
    data = fetch(f"{XTRACKER}/users/elonmusk/posts", {
        "platform": "X", "startDate": iso(start), "endDate": iso(time.time()),
    })
    received = time.time()
    if not data["success"]:
        raise ValueError("Tracker polling failed")
    for post in data["data"]:
        if post.get("createdAt") and post.get("importedAt"):
            first_seen.setdefault(post["platformId"], [stamp(post["createdAt"]),
                                                       stamp(post["importedAt"]), received])
    return received, start


def live_fee(market):
    info = fetch(f"{CLOB}/clob-markets/{market['condition_id']}")
    details = info.get("fd") or {}
    rate, exponent = details.get("r"), details.get("e")
    if rate is None and info.get("tbf") == 0:
        return (0.0, 1)
    if rate is not None and exponent is not None:
        rate, exponent = float(rate), float(exponent)
        if math.isfinite(rate) and math.isfinite(exponent) and 0 <= rate <= 1 and 0 < exponent <= 10:
            return (rate, exponent)
    return None


def normalized_live_book(markets, quotes, observed):
    prices = []
    for market, q in zip(markets, quotes):
        if market["high"] is not None and market["high"] < observed:
            prices.append(0)
        elif (q and q["bid"] is not None and q["ask"] is not None and
              0 < q["bid"] <= q["ask"] < 1 and 0 <= q["age"] <= QUOTE_AGE):
            prices.append((q["bid"] + q["ask"]) / 2)
        else:
            return None
    return market_preparation(markets, prices, observed) if any(prices) else None


def evaluate_snapshot(event, archive, start, params, observation, orderbook, fees):
    decision = event["decision"]
    received, splice, seen = observation
    book_at, quotes = orderbook
    receipt_ok = all(0 <= decision - t <= DECISION_CAPTURE_AGE for t in (received, book_at))
    if not receipt_ok:
        return {"status": "missed_or_stale_decision_inputs", "scenarios": {}}
    # First local receipt determines which live-window posts the model could use.
    posts = [point for point in archive.posts if point[0] < splice]
    posts += [(created, max(imported, local)) for created, imported, local in seen.values()]
    signal_archive = PostArchive(posts)
    observed = known_count(signal_archive, event["start"], decision)
    quotes = [{**q, "age": q["age"] + decision - book_at, "depth_age": q["depth_age"] + decision - book_at}
              if q else None for q in quotes]
    pace, burst, features = price_signals(signal_archive, start, event["start"], event["end"],
                                decision, event["markets"], observed)
    if "growth" in params:
        features.update(growth_inputs(signal_archive, decision))
    market = normalized_live_book(event["markets"], quotes, observed)
    if market is None:
        return {"status": "incomplete_fresh_market_ladder", "observed": observed, "features": features,
                "scenarios": {}, "probabilities": {"pace_only": pace}}
    features["linear_prorated_count"] = observed * (event["end"] - event["start"]) / (decision - event["start"])
    forecasts = predictions(market, pace, burst, params["clock"], params["burst"], params.get("market_power", 1))
    models = ("clock_tilt", "burst_tilt")
    if "growth" in params:
        raw_pace, _, _ = pace_predictions(signal_archive, start, event["start"], event["end"], decision)
        forecasts["growth_tilt"], _ = growth_forecast(signal_archive, decision, raw_pace,
                                                      features["pace_mean_remaining"], event["markets"],
                                                      observed, forecasts["clock_tilt"], params["growth"])
        models += ("growth_tilt",)
    scenarios = {}
    for name in models:
        for extra in (0, .01):
            entry = choose(event["markets"], market, forecasts[name], quotes, fees, extra)
            scenarios[f"{name}_{int(extra * 100)}c"] = {"entry": entry, "extra": extra}
    return {"status": "scored", "observed": observed, "features": features,
            "probabilities": forecasts, "scenarios": scenarios}


def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS paper (
        policy TEXT NOT NULL, slug TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
        decision_json TEXT NOT NULL, recheck_json TEXT, settlement_json TEXT,
        PRIMARY KEY(policy, slug))""")
    return db


def prior(db, slug):
    return db.execute("SELECT decision_json, recheck_json FROM paper WHERE policy = ? AND slug = ?",
                      (POLICY, slug)).fetchone()


def freeze(db, event, record):
    db.execute("BEGIN IMMEDIATE")
    with db:
        overlap = db.execute("SELECT slug FROM paper WHERE policy=? AND start<? AND end>? LIMIT 1",
                             (POLICY, event["end"], event["start"])).fetchone()
        if overlap is not None:
            return False
        db.execute("INSERT INTO paper VALUES (?, ?, ?, ?, ?, NULL, NULL)",
                   (POLICY, event["slug"], event["start"], event["end"], json.dumps(record, allow_nan=False)))
    return True


def write_recheck(db, slug, result):
    with db:
        db.execute("UPDATE paper SET recheck_json=? WHERE policy=? AND slug=? AND recheck_json IS NULL",
                   (json.dumps(result, allow_nan=False), POLICY, slug))


def check_at_delay(event, scenarios, clock=time.time, sleep=time.sleep, quote_provider=live_quotes):
    target = event["decision"] + RECHECK_SECONDS
    sleep(max(0, target - clock()))
    if clock() > target + RECHECK_GRACE:
        return {"status": "missed_recheck", "paper_asks": {}}
    received, quotes = quote_provider(event["markets"])
    if not target <= received <= target + RECHECK_GRACE:
        return {"status": "missed_recheck", "received_utc": iso(received), "paper_asks": {}}
    return {"status": "checked", "received_utc": iso(received), "quotes": quotes,
            "paper_asks": {name: recheck(value["entry"], quotes) for name, value in scenarios.items()}}


def capture(db, event, history, params):
    existing = prior(db, event["slug"])
    if existing:
        if existing[1] is None and time.time() > event["decision"] + RECHECK_SECONDS + RECHECK_GRACE:
            write_recheck(db, event["slug"], {"status": "interrupted_before_recheck", "paper_asks": {}})
        return {"status": "already_frozen", "event": event["slug"]}
    deadline = event["decision"]
    if time.time() > deadline:
        result = {"status": "missed_decision", "scenarios": {}}
        freeze(db, event, {"event": event, "forecast": result, "params": params})
        return result
    while (remaining := deadline - time.time()) > 120:
        time.sleep(min(60, remaining - 120))
    history_archive = refresh_posts(history, int(time.time()))
    with ThreadPoolExecutor(max_workers=6) as pool:
        active = [m for m in event["markets"] if m["accepting_orders"]]
        fees = {m["condition_id"]: schedule for m, schedule in zip(active, pool.map(live_fee, active))}
    first_seen, observation, book = {}, (0, 0, {}), (0, [])
    with ThreadPoolExecutor(max_workers=2) as pool:
        while (now := time.time()) < deadline:
            post_job = pool.submit(poll_posts, event, first_seen)
            book_job = pool.submit(live_quotes, event["markets"]) if deadline - now <= 15 else None
            try:
                received, boundary = post_job.result()
                if received <= deadline:
                    observation = (received, boundary, dict(first_seen))
                if book_job and (candidate := book_job.result())[0] <= deadline:
                    book = candidate
            except (URLError, TimeoutError, ValueError):
                pass
            time.sleep(max(0, min(POLL_SECONDS, deadline - time.time())))
    result = evaluate_snapshot(event, history_archive, history["post_start"], params, observation, book, fees)
    record = {"event": event, "forecast": result, "params": params, "fees": fees,
              "tracker_received_utc": iso(observation[0]) if observation[0] else None,
              "book_received_utc": iso(book[0]) if book[0] else None, "decision_quotes": book[1],
              "tracker_first_seen": observation[2]}
    if not freeze(db, event, record):
        return {"status": "overlapping_or_existing_event", "event": event["slug"]}
    try:
        delayed = (check_at_delay(event, result["scenarios"])
                   if any(r["entry"] for r in result["scenarios"].values())
                   else {"status": "no_entry", "paper_asks": {}})
    except (URLError, TimeoutError, ValueError):
        delayed = {"status": "recheck_unavailable", "paper_asks": {}}
    write_recheck(db, event["slug"], delayed)
    return {"event": event["slug"], "forecast": result, "recheck": delayed}


def settle_record(record, delayed, metadata):
    event, forecast = record["event"], record["forecast"]
    winner = settled_winner(metadata, {
        "slug": event["slug"], "end_utc": iso(event["end"]), "start_utc": iso(event["start"]),
        "markets": event["markets"],
    })
    if winner is None:
        return None
    score = {name: categorical_score(p, winner) for name, p in forecast.get("probabilities", {}).items()}
    pnl = {}
    for name, scenario in forecast["scenarios"].items():
        ask = delayed.get("paper_asks", {}).get(name)
        entry = scenario["entry"]
        if name.startswith("growth_tilt_") and entry is not None and delayed.get("status") != "checked":
            continue
        pnl[name] = (int(winner == entry["index"]) - ask - fee(ask, record["fees"][entry["condition_id"]])
                     - scenario["extra"]) if ask is not None else 0.0
    return {"winner": event["markets"][winner]["label"], "score": score, "pnl": pnl}


def settle_log(db):
    records = db.execute("SELECT slug, end, decision_json, recheck_json, settlement_json "
                         "FROM paper WHERE policy=? ORDER BY end", (POLICY,)).fetchall()
    all_results = []
    for slug, end, decision, delayed, settled in records:
        result = json.loads(settled) if settled else None
        if not settled and time.time() >= end:
            metadata = fetch(f"{GAMMA}/events/slug/{slug}")
            result = settle_record(json.loads(decision), json.loads(delayed) if delayed else {}, metadata)
            if result:
                with db:
                    db.execute("UPDATE paper SET settlement_json=? WHERE policy=? AND slug=?",
                               (json.dumps(result, allow_nan=False), POLICY, slug))
        all_results.append({"event": slug, "end": end, "status": json.loads(decision)["forecast"]["status"],
                            "settlement": result})
    metrics = {}
    for model in ("clock_tilt", "burst_tilt"):
        for cents in (0, 1):
            name = f"{model}_{cents}c"
            metrics[name] = weekly_metrics([
                (r["end"], r["settlement"]["pnl"].get(name, 0.0)) for r in all_results if r["settlement"]
            ])
    for name in ("growth_tilt_0c", "growth_tilt_1c"):
        metrics[name] = weekly_metrics([
            (r["end"], r["settlement"]["pnl"][name]) for r in all_results
            if r["settlement"] and name in r["settlement"]["pnl"]
        ])
    paired = [r["settlement"]["score"] for r in all_results
              if r["settlement"] and "market" in r["settlement"]["score"]]
    forecast_metrics = {}
    for name in sorted({model for scores in paired for model in scores}):
        available = [scores for scores in paired if name in scores]
        delta = [scores[name][1] - scores["market"][1] for scores in available]
        forecast_metrics[name] = {"events": len(available), "log_loss": mean(s[name][1] for s in available),
                                  "brier": mean(s[name][0] for s in available),
                                  "mean_log_loss_delta_vs_market": mean(delta),
                                  "paired_log_loss_delta_interval": block_interval(delta)}
    return {"events": all_results, "paper_metrics": metrics,
            "matched_forward_scored_events": len(paired), "forecast_metrics": forecast_metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "probe", "capture", "next", "settle"))
    parser.add_argument("--event")
    parser.add_argument("--db", type=Path, default=Path("data/musk_paper.sqlite3"))
    parser.add_argument("--history", type=Path)
    parser.add_argument("--params", type=Path, default=Path("results/post_signal_parameters.json"))
    args = parser.parse_args()
    if args.action == "list":
        result = [{"event": event_slug(r.get("marketLink")),
                   "decision_utc": iso(stamp(r["endDate"]) + 1 - SIX_HOURS)}
                  for r in discover() if live_candidate(r)]
    elif args.action == "settle":
        with database(args.db) as db:
            result = settle_log(db)
    elif args.action == "next":
        if not args.history:
            parser.error("--history is required for next")
        records = discover()
        with database(args.db) as db:
            previous_end = db.execute("SELECT MAX(end) FROM paper WHERE policy=?", (POLICY,)).fetchone()[0]
            valid = [r for r in records if live_candidate(r, previous_end)]
            if not valid:
                result = {"status": "no_eligible_upcoming_event"}
            else:
                selected = min(valid, key=lambda r: (stamp(r["endDate"]), stamp(r["startDate"])))
                event = load_event(event_slug(selected["marketLink"]), records)
                result = capture(db, event, read(args.history), read(args.params))
    else:
        if not args.event:
            parser.error("--event is required for probe and capture")
        event = load_event(args.event)
        if args.action == "probe":
            posts = {}
            received, _ = poll_posts(event, posts)
            time_read, quotes = live_quotes(event["markets"])
            result = {"event": args.event, "tracker_received_utc": iso(received), "posts_received": len(posts),
                      "valid_book_records": sum(q is not None for q in quotes), "book_received_utc": iso(time_read),
                      "fee_schedule_for_first_bracket": live_fee(event["markets"][0]), "paper_decision": False}
        else:
            if not args.history:
                parser.error("--history is required for capture")
            with database(args.db) as db:
                result = capture(db, event, read(args.history), read(args.params))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
