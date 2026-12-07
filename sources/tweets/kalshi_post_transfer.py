"""Audit Kalshi post contracts and test XTracker as a proxy for Trump Truth Social."""

import argparse
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError

from backtest import EASTERN, PostArchive
from collect_post_markets import KALSHI, read, save
from download import fetch, stamp
from edge_model import market_preparation
from post_signal import Forecast, SIX_HOURS, SPLIT, forecast_rows, known_count, nonoverlapping, price_signals, score

TRUMP_SERIES = {"KXTRUTHSOCIAL", "KXTRUTHSOCIALD"}
CLOCK = r"(\d{1,2}:\d{2}(?::\d{2})? [AP]M) ET on ([A-Z][a-z]+ \d{1,2}, \d{4})"
WINDOW = re.compile(r"observation period begins at " + CLOCK + r" and ends at " + CLOCK, re.I)


def local_value(clock, date):
    pattern = "%b" if len(date.split()[0]) == 3 else "%B"
    precision = "%I:%M:%S %p" if clock.count(":") == 2 else "%I:%M %p"
    value = datetime.strptime(f"{date} {clock}", f"{pattern} %d, %Y {precision}")
    return value.replace(tzinfo=EASTERN)


def rule_window(terms):
    groups = WINDOW.search(terms)
    if not groups or "roll call" not in terms.lower():
        raise ValueError("unverified_observation_rule")
    a, day_a, b, day_b = groups.groups()
    end = local_value(b, day_b)
    if not (end.hour == 23 and end.minute == 59 and end.second in (0, 59)):
        raise ValueError("unsupported_observation_cutoff")
    end = end.replace(second=0) + timedelta(minutes=1)
    return int(local_value(a, day_a).timestamp()), int(end.timestamp())


def strike_range(contract):
    kind = contract["strike_type"]
    lower, upper = contract.get("floor_strike"), contract.get("cap_strike")
    if kind == "less" and upper == int(upper):
        return 0, int(upper) - 1
    if kind in {"greater", "greater_or_equal"} and lower == int(lower):
        return int(lower) + int(kind == "greater"), None
    if kind == "between" and lower == int(lower) and upper == int(upper):
        return int(lower), int(upper)
    raise ValueError("unsupported_strike")



def kalshi_event(ticker, rows):
    start, end = rule_window(rows[0][1]["rules_secondary"])
    markets = []
    for tier, contract in rows:
        if rule_window(contract["rules_secondary"]) != (start, end):
            raise ValueError("inconsistent_observation_windows")
        label = contract["yes_sub_title"]
        try:
            low, high = strike_range(contract)
        except (TypeError, ValueError) as exc:
            raise ValueError("unsupported_strike") from exc
        markets.append({
            "label": label, "low": low, "high": high, "yes": int(contract["result"] == "yes"),
            "condition_id": contract["ticker"], "token": contract["ticker"],
            "opened": stamp(contract["open_time"]), "closed": stamp(contract["close_time"]),
            "tier": tier,
        })
    markets.sort(key=lambda m: m["low"])
    left = 0
    for market in markets:
        if market["low"] != left:
            raise ValueError("nonpartition_payoffs")
        left = None if market["high"] is None else market["high"] + 1
    if left is not None or sum(m["yes"] for m in markets) != 1:
        raise ValueError("nonpartition_payoffs")
    return {"slug": ticker, "start": start, "end": end, "markets": markets}


def candle_quote(rows, at, opened):
    for candle in sorted(rows, key=lambda c: c["end_period_ts"], reverse=True):
        ts = candle["end_period_ts"]
        if not max(opened, at - 900) <= ts <= at:
            continue
        bid = candle["yes_bid"].get("close_dollars", candle["yes_bid"].get("close"))
        ask = candle["yes_ask"].get("close_dollars", candle["yes_ask"].get("close"))
        if bid is None or ask is None:
            continue
        bid, ask = float(bid), float(ask)
        if 0 <= bid <= ask <= 1 and ask - bid < 1:
            return [ts, bid, ask]
    return None


def candle_get(path, query):
    for attempt in range(3):
        try:
            return fetch(path, query)
        except HTTPError as error:
            if error.code != 429 or attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def candles(event):
    at = event["end"] - SIX_HOURS
    active = [m for m in event["markets"] if m["opened"] <= at < m["closed"]]
    current = [m for m in active if m["tier"] == "markets"]
    query = {"start_ts": at - 900, "end_ts": at, "period_interval": 1}
    records = {}
    if current:
        payload = candle_get(f"{KALSHI}/markets/candlesticks", {
            **query, "market_tickers": ",".join(m["condition_id"] for m in current),
        })
        records.update((r["market_ticker"], r["candlesticks"]) for r in payload["markets"])
        time.sleep(.6)
    for market in active:
        ticker = market["condition_id"]
        if market["tier"] == "historical/markets":
            payload = candle_get(f"{KALSHI}/historical/markets/{ticker}/candlesticks", query)
            records[ticker] = payload["candlesticks"]
            time.sleep(.25)
        market["quote"] = candle_quote(records.get(ticker, []), at, market["opened"])
    return event


def audit(catalog):
    summary, events = {}, {}
    for key, group in sorted(catalog["candidates"].items()):
        by_event = defaultdict(list)
        for tier, market in group.get("markets", []):
            by_event[market["event_ticker"]].append((tier, market))
        coverage = {
            "title": group["title"], "events": len(by_event),
            "settled_contracts": sum(map(len, by_event.values())),
            "live_tier_contracts": sum(tier == "markets" for rows in by_event.values() for tier, _ in rows),
            "proxy_score_status": "no_rule_matched_point_in_time_post_archive" if by_event else "no_settled_contracts",
        }
        summary[key] = coverage
        if key not in TRUMP_SERIES:
            continue
        exclusions, eligible = Counter(), []
        for ticker, rows in by_event.items():
            try:
                eligible.append(kalshi_event(ticker, rows))
            except ValueError as exc:
                exclusions[str(exc)] += 1
        summary[key].update(proxy_score_status="xtracker_cross_source_proxy", rule_exclusions=dict(exclusions))
        events[key] = list(nonoverlapping(eligible))
    return summary, events


def benchmark(events, archive, first, params):
    stats, samples, agreements = Counter(), [], []
    for event in events:
        start, end, markets = event["start"], event["end"], event["markets"]
        if start < SPLIT:
            continue
        at = end - SIX_HOURS
        stats["holdout_valid_windows"] += 1
        winner = next(i for i, market in enumerate(markets) if market["yes"])
        final_proxy = archive.count(start, end)
        official = markets[winner]
        agrees = final_proxy >= official["low"] and (official["high"] is None or final_proxy <= official["high"])
        stats["proxy_agrees_with_payout" if agrees else "proxy_disagrees_with_payout"] += 1
        observed = known_count(archive, start, at)
        if any(not m.get("quote") for m in markets):
            stats["missing_complete_candle_ladder"] += 1
            continue
        midpoints = [(m["quote"][1] + m["quote"][2]) / 2 for m in markets]
        # Proxy counts cannot make an official Kalshi bracket impossible.
        market = market_preparation(markets, midpoints, 0)
        try:
            pace, burst, _ = price_signals(archive, first, start, end, at, markets, observed)
        except ValueError as exc:
            if str(exc) != "Insufficient comparable clock history":
                raise
            stats["insufficient_tracker_warmup"] += 1
            continue
        samples.append(Forecast(event["slug"], start, end, at, markets, winner, market, pace, burst))
        agreements.append(agrees)
    return {"coverage": dict(stats), "matched_disagreements": len(agreements) - sum(agreements),
            "holdout": score(forecast_rows(samples, params)), "execution_sharpe": None}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--catalog", type=Path, required=True)
    cli.add_argument("--tracker", type=Path, required=True)
    cli.add_argument("--params", type=Path, required=True)
    cli.add_argument("--candle-cache", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    source = read(args.catalog)
    tracker = read(args.tracker)
    params = read(args.params)["params"]
    summary, events = audit(source)
    cached = read(args.candle_cache) if args.candle_cache.exists() else {}
    for key, eligible in events.items():
        snapshots = cached.setdefault(key, {})
        for event in eligible:
            if event["start"] < SPLIT or event["slug"] in snapshots:
                continue
            try:
                snapshots[event["slug"]] = candles(event)
            except HTTPError as exc:
                print(f'{event["slug"]}: HTTP {exc.code}', flush=True)
                continue
            save(args.candle_cache, cached)
        summary[key]["candle_query_missing_events"] = sum(
            event["start"] >= SPLIT and event["slug"] not in snapshots for event in eligible)
    for key, eligible in events.items():
        matching = [cached[key][event["slug"]] for event in eligible if event["slug"] in cached[key]]
        summary[key]["transfer"] = benchmark(
            matching, PostArchive(tracker["posts"]["realDonaldTrump"]),
            tracker["starts"]["realDonaldTrump"], params,
        )
    save(args.output, {"series_scanned": source["series_scanned"], "catalog": summary,
                       "candles_include_quantity": False, "models_trained_on_kalshi": False})


if __name__ == "__main__":
    main()
