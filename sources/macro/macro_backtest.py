#!/usr/bin/env python3
"""Walk-forward pricing for three Kalshi macro series. Fetches public data only."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
import math
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from itertools import groupby
from pathlib import Path
from statistics import median, NormalDist
from urllib.parse import urlencode

UTC = timezone.utc
BASE = "https://external-api.kalshi.com/trade-api/v2"
SERIES = {"jobless_claims": "KXJOBLESSCLAIMS", "gasoline": "KXAAAGASW", "diesel": "KXDIESELW"}
DAILY_GAS = "KXAAAGASD"
STEP = {"jobless_claims": Decimal("1000"), "gasoline": Decimal("0.0001"), "diesel": Decimal("0.0001")}
SCALE_FLOOR = {"jobless_claims": 5_000.0, "gasoline": 0.004, "diesel": 0.02}
STARTUP_SCALE = {"jobless_claims": 12_000.0, "gasoline": 0.025, "diesel": 0.07}
REQUEST_INTERVAL = 0.25
MIN_TRAIN = 8
MAX_STRIKES = 5
CANDLE_SECONDS = 3600


def utc_timestamp(value: str) -> int:
    whole_seconds = re.sub(r"\.\d+(?=Z|[+-]\d{2}:\d{2}$)", "", value)
    return int(datetime.fromisoformat(whole_seconds.replace("Z", "+00:00")).timestamp())


def iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")


def parse_date(value: str) -> date:
    return date.fromisoformat(value)


class Kalshi:
    """Curl uses the platform trust store where supported. Responses go to a replay cache."""

    def __init__(self, cache: Path, offline: bool):
        self.cache = cache
        self.offline = offline
        self.lock = threading.Lock()
        self.ready_after = 0.0

    def fetch(self, path: str, params: dict | None = None) -> dict:
        url = f"{BASE}/{path}"
        if params:
            url += f"?{urlencode(params)}"
        key = sha256(url.encode()).hexdigest()
        target = self.cache / f"{key}.json"
        if target.exists():
            return json.loads(target.read_text())
        if self.offline:
            raise FileNotFoundError(f"Cache miss for {url}")
        self.cache.mkdir(parents=True, exist_ok=True)
        for attempt in range(6):
            with self.lock:
                now = time.monotonic()
                delay = max(0.0, self.ready_after - now)
                self.ready_after = now + delay + REQUEST_INTERVAL
            time.sleep(delay)
            try:
                result = subprocess.run(
                    ["curl", "-sS", "--max-time", "20", "-w", "\n%{http_code}", url],
                    check=True, capture_output=True, text=True, timeout=22,
                )
                raw, code = result.stdout.rsplit("\n", 1)
                if code in {"200", "404"}:
                    obj = json.loads(raw) if code == "200" else {}
                    temporary = target.with_suffix(f".{threading.get_ident()}.tmp")
                    temporary.write_text(json.dumps(obj))
                    temporary.replace(target)
                    return obj
                if code == "429":
                    with self.lock:
                        self.ready_after = max(self.ready_after, time.monotonic() + min(15, 2**attempt))
                elif code[0] != "5":
                    raise RuntimeError(f"Kalshi returned HTTP {code} for {url}: {raw[:300]}")
            except (subprocess.SubprocessError, json.JSONDecodeError) as exc:
                if attempt == 5:
                    raise RuntimeError(f"Kalshi request failed for {url}") from exc
            time.sleep(min(20, 2**attempt))
        raise RuntimeError(f"Kalshi API did not return data for {url} after six attempts")

    def markets(self, series: str, begin: date, end: date) -> list[dict]:
        start_ts = datetime.combine(begin, datetime.min.time(), UTC).timestamp()
        stop_ts = datetime.combine(end, datetime.max.time(), UTC).timestamp()
        collected = {}
        for archived in (True, False):
            cursor = ""
            while True:
                params = {"series_ticker": series, "limit": 1000}
                if not archived:
                    params["status"] = "settled"
                if cursor:
                    params["cursor"] = cursor
                page = self.fetch("historical/markets" if archived else "markets", params)
                rows = page.get("markets", [])
                closes = []
                for row in rows:
                    if row.get("close_time"):
                        close = utc_timestamp(row["close_time"])
                        closes.append(close)
                        prefixes = {series, series.removeprefix("KX")}
                        if start_ts <= close <= stop_ts and row["event_ticker"].split("-", 1)[0] in prefixes:
                            collected[row["ticker"]] = {**row, "archived": archived}
                cursor = page.get("cursor")
                if not cursor or not closes or max(closes) < start_ts:
                    break
        return list(collected.values())

    def quote(self, series: str, market: dict, as_of: int) -> tuple[float | None, float | None]:
        ticker = market["ticker"]
        route = (f"historical/markets/{ticker}/candlesticks" if market["archived"]
                 else f"series/{series}/markets/{ticker}/candlesticks")
        params = {"start_ts": as_of - 2 * CANDLE_SECONDS, "end_ts": as_of, "period_interval": 60}
        response = self.fetch(route, params)
        for candle in response.get("candlesticks", []):
            if candle["end_period_ts"] != as_of:
                continue
            bid = candle["yes_bid"].get("close_dollars", candle["yes_bid"].get("close"))
            ask = candle["yes_ask"].get("close_dollars", candle["yes_ask"].get("close"))
            if bid is not None and ask is not None:
                bid, ask = float(bid), float(ask)
                if 0 < bid <= ask < 1:
                    return bid, ask
        return None, None


@dataclass(frozen=True)
class Print:
    event: str
    observed: int
    available: int
    value: float


@dataclass
class Event:
    event: str
    close: int
    as_of: int
    print: Print
    markets: list[dict]


def normalize(markets: list[dict], horizon_hours: int) -> list[Event]:
    events = []
    for name, iterator in groupby(sorted(markets, key=lambda row: row["event_ticker"]),
                                  key=lambda row: row["event_ticker"]):
        good = []
        for market in iterator:
            if market.get("result") not in {"yes", "no"} or not market.get("settlement_ts"):
                continue
            try:
                value = float(str(market["expiration_value"]).replace(",", ""))
            except ValueError:
                continue
            good.append((market, value))
        if not good or len({value for _, value in good}) != 1:
            continue
        close = min(utc_timestamp(market["close_time"]) for market, _ in good)
        available = min(utc_timestamp(market["settlement_ts"]) for market, _ in good)
        observed = close
        as_of = (close - horizon_hours * 3600) // CANDLE_SECONDS * CANDLE_SECONDS
        events.append(Event(name, close, as_of, Print(name, observed, available, good[0][1]),
                            [market for market, _ in good]))
    return sorted(events, key=lambda e: e.close)


def select_contracts(event: Event) -> list[dict]:
    mutable = []
    for market in event.markets:
        if market.get("strike_type") not in {"greater", "greater_or_equal"}:
            continue
        strike = market.get("floor_strike")
        if strike is None or utc_timestamp(market["open_time"]) > event.as_of:
            continue
        outcome = market["result"] == "yes"
        reconstructed = event.print.value > strike or (
            market["strike_type"] == "greater_or_equal" and event.print.value == strike
        )
        if outcome == reconstructed:
            mutable.append(market)
    ordered = sorted(mutable, key=lambda m: (m["floor_strike"], m["ticker"]))
    start = max(0, (len(ordered) - MAX_STRIKES) // 2)
    return ordered[start:start + MAX_STRIKES]


def past_prints(prints: list[Print], as_of: int) -> list[Print]:
    return [prior for prior in prints if prior.available <= as_of]


def fuel_bridge(family: str, event: Event, weekly: list[Print], daily: list[Print]) -> float:
    latest = weekly[-1]
    recent_gas = [row for row in daily if row.observed >= latest.observed - 2 * 86400]
    if not recent_gas:
        return latest.value
    current = recent_gas[-1]
    if family == "diesel":
        references = [row for row in recent_gas if row.observed <= latest.observed]
        if not references:
            return latest.value
        return latest.value + 0.75 * (current.value - references[-1].value)
    if current.observed <= latest.observed:
        return latest.value
    anchor = recent_gas[max(0, len(recent_gas) - 4)]
    interval = max((current.observed - anchor.observed) / 86400, 1)
    remaining = min((event.close - current.observed) / 86400, 4)
    return current.value + 0.50 * remaining * (current.value - anchor.value) / interval


def model_location(family: str, event: Event, weekly: list[Print], daily: list[Print]) -> float:
    if family == "jobless_claims":
        return 0.40 * weekly[-1].value + 0.60 * median(row.value for row in weekly[-4:])
    return fuel_bridge(family, event, weekly, daily)


def forecast_scale(errors: list[float], family: str) -> float:
    weighted_sq = 0.0
    total_weight = 0.0
    for lag, error in enumerate(reversed(errors[-20:])):
        weight = 0.90 ** lag
        weighted_sq += weight * error * error
        total_weight += weight
    prior = STARTUP_SCALE[family]
    rms = math.sqrt((weighted_sq + 3 * prior * prior) / (total_weight + 3))
    return max(SCALE_FLOOR[family], rms)


def probability(location: float, scale: float, family: str, market: dict, mixture: bool) -> float:
    step = STEP[family]
    strike_units = Decimal(str(market["floor_strike"])) / step
    if market["strike_type"] == "greater_or_equal":
        first_yes = strike_units.to_integral_value(rounding=ROUND_CEILING)
    else:
        first_yes = strike_units.to_integral_value(rounding=ROUND_FLOOR) + 1
    boundary = float((first_yes - Decimal("0.5")) * step)
    z = (location - boundary) / scale
    cdf = NormalDist().cdf
    value = cdf(z)
    if mixture:
        value = 0.85 * value + 0.15 * cdf(z / 2)
    return max(0.001, min(0.999, value))


def event_predictions(family: str, events: list[Event], daily_prints: list[Print]):
    weekly_prints = [event.print for event in events]
    historical = []
    for event in events:
        weekly = past_prints(weekly_prints, event.as_of)
        if not weekly:
            continue
        daily = past_prints(daily_prints, event.as_of)
        baseline = weekly[-1].value
        location = model_location(family, event, weekly, daily)
        known = [(prev, bm, fm) for prev, bm, fm in historical if prev.print.available <= event.as_of]
        historical.append((event, baseline, location))
        if len(weekly) < MIN_TRAIN:
            continue
        scale_base = forecast_scale([prev.print.value - bm for prev, bm, _ in known], family)
        scale_model = forecast_scale([prev.print.value - fm for prev, _, fm in known], family)
        yield event, baseline, location, scale_base, scale_model


def score_macro(args):
    client = Kalshi(args.cache_dir, args.offline)
    end = args.end
    # Default start predates the first claims contract and gives gasoline a substantial warm-up.
    begin = min(args.start, date(2025, 1, 1))
    relevant_series = {**SERIES, "daily_gas": DAILY_GAS}
    with ThreadPoolExecutor(max_workers=4) as pool:
        downloaded = dict(zip(relevant_series, pool.map(
            lambda series: client.markets(series, begin, end), relevant_series.values()
        )))
    datasets = {k: normalize(rows, args.horizon_hours) for k, rows in downloaded.items()}
    for family, data in datasets.items():
        print(f"{family}: {len(data)} numeric consistent exchange prints", flush=True)
    daily = [event.print for event in datasets.pop("daily_gas")]
    tasks = []
    for family, events in datasets.items():
        for event, baseline, location, scale_base, scale_model in event_predictions(family, events, daily):
            if parse_date(iso(event.close)[:10]) < args.start:
                continue
            for market in select_contracts(event):
                tasks.append((family, event, market, baseline, location, scale_base, scale_model))
    print(f"Fetching {len(tasks)} matching contract quote candles", flush=True)

    def evaluate(row):
        family, event, market, baseline, center, scale_base, scale_model = row
        try:
            bid, ask = client.quote(SERIES[family], market, event.as_of)
        except RuntimeError as exc:
            print(f"Quote unavailable: {exc}", file=sys.stderr, flush=True)
            bid, ask = None, None
        return {
            "family": family, "venue": "kalshi", "series": SERIES[family],
            "ticker": market["ticker"], "event_id": event.event, "as_of": iso(event.as_of),
            "close_at": iso(event.close), "settled_at": iso(event.print.available),
            "strike_type": market["strike_type"], "strike": market["floor_strike"],
            "actual": event.print.value, "outcome": int(market["result"] == "yes"),
            "p_model": round(probability(center, scale_model, family, market, True), 8),
            "p_baseline": round(probability(baseline, scale_base, family, market, False), 8),
            "market_price": round((bid + ask) / 2, 8) if bid is not None else None,
            "bid": bid, "ask": ask,
            "model_location": round(center, 8), "model_scale": round(scale_model, 8),
            "as_of_hours_to_close": round((event.close - event.as_of) / 3600, 4),
        }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(evaluate, tasks))
    if not rows:
        raise SystemExit("No scored contracts in this date range after warm-up.")
    output = args.output_dir / "macro_predictions.csv"
    with output.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    matched = sum(row["market_price"] is not None for row in rows)
    print(f"Wrote {len(rows)} rows ({matched} with a valid quote) to {output}", flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=parse_date, default=date(2026, 1, 1))
    parser.add_argument("--end", type=parse_date, default=date(2026, 12, 7))
    parser.add_argument("--horizon-hours", type=int, default=24)
    parser.add_argument("--cache-dir", type=Path, default=Path(__file__).parent / "macro_cache")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.start > args.end or args.horizon_hours < 1:
        parser.error("start must precede end, and the horizon must be at least one hour")
    score_macro(args)


if __name__ == "__main__":
    main()
