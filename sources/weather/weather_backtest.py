#!/usr/bin/env python3
"""Run a point-in-time Kalshi New York daily-high forecast comparison."""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
from statistics import mean, stdev
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


KALSHI = "https://external-api.kalshi.com/trade-api/v2"
OPEN_METEO = "https://previous-runs-api.open-meteo.com/v1/forecast"
IEM_METAR = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
SERIES = "KXHIGHNY"
UTC = timezone.utc
MODELS = ["gfs_seamless", "ecmwf_ifs025"]
ARCHIVED_FORECAST = "temperature_2m_previous_day1"
MONTHS = {month: number for number, month in enumerate(
    "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), start=1
)}
SCORES = ["p_climatology", "p_baseline", "p_weather_only", "p_model", "market_price", "p_blend"]


@dataclass(frozen=True)
class Event:
    day: date
    settlement_ts: datetime
    actual: int
    contracts: tuple[dict, ...]
    forecast: tuple[float, float]
    morning_error: float | None

    @property
    def as_of(self):
        return stamp(self.day, 12)

    @property
    def forecast_mean(self):
        return mean(self.forecast)

    @property
    def disagreement(self):
        return abs(self.forecast[0] - self.forecast[1])


def stamp(day, hour):
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


def read_timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(timestamp):
    return timestamp.isoformat().replace("+00:00", "Z")


def cached_download(url, params, path, pace=lambda: None):
    if path.exists():
        return path.read_bytes()
    if params:
        url = f"{url}?{urlencode(params)}"
    for attempt in range(5):
        pace()
        try:
            with urlopen(Request(url, headers={"User-Agent": "point-in-time-weather-research/1.0"}), timeout=25) as response:
                result = response.read()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(result)
            return result
        except HTTPError as exc:
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 4:
                raise
        except (TimeoutError, URLError):
            if attempt == 4:
                raise
        sleep(2 ** attempt)
    raise RuntimeError(f"could not retrieve {url}")


def cached_json(url, params, path, pace=lambda: None):
    return json.loads(cached_download(url, params, path, pace))


def market_day(event_ticker):
    suffix = event_ticker.rsplit("-", 1)[1]
    return date(2000 + int(suffix[:2]), MONTHS[suffix[2:5]], int(suffix[5:]))


def market_manifest(start, end, cache):
    rows = []
    for route, params in [
        ("historical/markets", {}),
        ("markets", {"status": "settled", "min_close_ts": int(stamp(start, 0).timestamp())}),
    ]:
        cursor = ""
        seen_cursors = set()
        index = 0
        while True:
            page = cached_json(
                f"{KALSHI}/{route}",
                {"series_ticker": SERIES, "limit": 1000, "cursor": cursor, **params},
                cache / f"{route.replace('/', '-')}-{start}-{end}-{index}.json",
            )
            archive = route.startswith("historical")
            for row in page["markets"]:
                day = market_day(row["event_ticker"])
                if start <= day <= end:
                    rows.append({**row, "archive": archive})
            cursor = page.get("cursor")
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            index += 1
    return list({row["ticker"]: row for row in rows}.values())


def morning_observations(start, end, cache):
    forecast_through = end + timedelta(days=1)
    raw = cached_download(
        IEM_METAR,
        {
            "station": "NYC", "data": "tmpf", "year1": start.year, "month1": start.month, "day1": start.day,
            "year2": forecast_through.year, "month2": forecast_through.month, "day2": forecast_through.day,
            "format": "onlycomma", "tz": "Etc/UTC", "report_type": 3, "latlon": "no", "missing": "empty",
        },
        cache / f"iem_NYC_{start}_{forecast_through}.csv",
    )
    observations = defaultdict(list)
    for row in csv.DictReader(raw.decode().splitlines()):
        when = datetime.fromisoformat(row["valid"]).replace(tzinfo=UTC)
        if row["tmpf"] and 7 <= when.hour < 11:
            observations[when.date()].append((when, float(row["tmpf"])))
    return observations


def weather_forecasts(start, end, cache, observations):
    forecast_through = end + timedelta(days=1)
    data = cached_json(
        OPEN_METEO,
        {
            "latitude": 40.779, "longitude": -73.969,
            "start_date": start, "end_date": forecast_through, "models": ",".join(MODELS),
            "hourly": ARCHIVED_FORECAST, "temperature_unit": "fahrenheit", "timezone": "UTC",
        },
        cache / f"forecast_{start}_{forecast_through}.json",
    )["hourly"]
    by_hour = {
        datetime.fromisoformat(when).replace(tzinfo=UTC): pair
        for when, pair in zip(data["time"], zip(*(data[f"{ARCHIVED_FORECAST}_{model}"] for model in MODELS)))
    }
    result = {}
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        # NYC climate day begins at 05:00Z all year, including during summer time.
        hours = [by_hour.get(stamp(day, 5) + timedelta(hours=h), (None, None)) for h in range(24)]
        if not all(x is not None for pair in hours for x in pair):
            continue
        errors = []
        for when, observed in observations.get(day, []):
            hourly_index = when.hour - 5
            frac = when.minute / 60
            expected = mean(hours[hourly_index]) * (1 - frac) + mean(hours[hourly_index + 1]) * frac
            errors.append(observed - expected)
        result[day] = (tuple(max(values) for values in zip(*hours)), mean(errors) if len(errors) >= 2 else None)
    return result


def integer_range(contract):
    style = contract["strike_type"]
    floor = contract.get("floor_strike")
    cap = contract.get("cap_strike")
    if style == "less":
        return (None, math.ceil(cap) - 1)
    if style == "less_or_equal":
        return (None, math.floor(cap))
    if style == "greater":
        return (math.floor(floor) + 1, None)
    if style == "greater_or_equal":
        return (math.ceil(floor), None)
    if style == "between":
        return (math.ceil(floor), math.floor(cap))
    raise ValueError(f"unsupported strike {style}")


def exhaustive_ladder(contracts):
    ordered = sorted(contracts, key=lambda row: -math.inf if row["lo"] is None else row["lo"])
    return (
        len(ordered) > 1 and ordered[0]["lo"] is None and ordered[-1]["hi"] is None and
        all(
            left["hi"] is not None and right["lo"] == left["hi"] + 1
            for left, right in zip(ordered, ordered[1:])
        )
    )


def event_rows(markets, forecasts):
    by_event = defaultdict(list)
    for contract in markets:
        by_event[contract["event_ticker"]].append(contract)
    counts = Counter()
    events = []
    for event_id, contracts in sorted(by_event.items()):
        day = market_day(event_id)
        if day not in forecasts:
            counts["no_forecast"] += 1
            continue
        if not all("National Weather Service" in c["rules_primary"] for c in contracts):
            counts["settlement_source_excluded"] += 1
            continue
        try:
            actuals = {float(c["expiration_value"]) for c in contracts}
            settlements = {read_timestamp(c["settlement_ts"]) for c in contracts}
            if len(actuals) != 1 or any(not value.is_integer() for value in actuals):
                raise ValueError("missing/ambiguous expiration value")
            actual = int(actuals.pop())
            good = []
            for contract in contracts:
                lo, hi = integer_range(contract)
                yes = (lo is None or actual >= lo) and (hi is None or actual <= hi)
                if contract["result"] not in {"yes", "no"} or yes != (contract["result"] == "yes"):
                    raise ValueError("strike or result did not match reported expiration")
                good.append({**contract, "lo": lo, "hi": hi, "outcome": int(yes)})
            if not exhaustive_ladder(good) or sum(c["outcome"] for c in good) != 1:
                raise ValueError("outcomes did not form a partition")
        except (KeyError, TypeError, ValueError):
            counts["missing_or_inconsistent_outcome"] += 1
            continue
        forecast, morning_error = forecasts[day]
        events.append(Event(day, max(settlements), actual, tuple(good), forecast, morning_error))
    return sorted(events, key=lambda row: row.day), dict(counts)


def sample_for_market_comparison(event, first, stride):
    return event.day >= first and (event.day - first).days % stride == 0


def download_candles(events, first, cache, stride):
    ready_after = monotonic()

    def pace():
        nonlocal ready_after
        delay = max(0.0, ready_after - monotonic())
        sleep(delay)
        ready_after = monotonic() + 0.5

    def fetch(pair):
        event, contract = pair
        ticker = contract["ticker"]
        if contract["archive"]:
            route = f"historical/markets/{ticker}/candlesticks"
        else:
            route = f"series/{SERIES}/markets/{ticker}/candlesticks"
        cutoff = int(event.as_of.timestamp())
        return cached_json(
            f"{KALSHI}/{route}",
            {"start_ts": cutoff - 3600, "end_ts": cutoff, "period_interval": 60},
            cache / "candles" / f"{ticker}-{cutoff}.json",
            pace,
        )

    items = [
        (event, contract)
        for event in events
        if sample_for_market_comparison(event, first, stride)
        for contract in event.contracts
        if read_timestamp(contract["open_time"]) < event.as_of < read_timestamp(contract["close_time"])
    ]
    print(f"Collecting {len(items)} contracts' hourly candles", flush=True)
    for i, item in enumerate(items, 1):
        fetch(item)
        if i % 50 == 0:
            print(f"{i}/{len(items)} candles", flush=True)


def quote(event, contract, cache):
    cutoff = int(event.as_of.timestamp())
    path = cache / "candles" / f"{contract['ticker']}-{cutoff}.json"
    if not path.exists():
        raise FileNotFoundError(f"{path}: run download first")
    for candle in json.loads(path.read_text())["candlesticks"]:
        if candle["end_period_ts"] != cutoff:
            continue
        bid_obj, ask_obj = candle.get("yes_bid", {}), candle.get("yes_ask", {})
        bid = bid_obj.get("close_dollars", bid_obj.get("close"))
        ask = ask_obj.get("close_dollars", ask_obj.get("close"))
        if bid is not None and ask is not None and 0 < float(bid) <= float(ask) < 1:
            return float(bid), float(ask)
    return None


def rung_probability(location, scale, lo, hi):
    def cdf(x):
        return 0.5 * math.erfc(-(x - location) / (scale * math.sqrt(2)))
    lower = 0.0 if lo is None else cdf(lo - 0.5)
    upper = 1.0 if hi is None else cdf(hi + 0.5)
    return max(0.0, upper - lower)


def model_rows(events, cache, calibration_start, test_start, stride):
    training = [
        event for event in events
        if event.settlement_ts < stamp(calibration_start, 12) and event.day < calibration_start
    ]
    if len(training) < 50:
        raise ValueError("at least 50 settled training events are required")
    errors = [event.actual - event.forecast_mean for event in training]
    base_bias = mean(errors)
    base_scale = max(1.0, stdev(errors))
    morning_pairs = [(event.morning_error, e) for event, e in zip(training, errors) if event.morning_error is not None]
    if len(morning_pairs) < 50:
        raise ValueError("at least 50 training events must have same-morning METAR")
    morning_errors, daily_errors = zip(*morning_pairs)
    morning_center = mean(morning_errors)
    variance = sum((morning - morning_center) ** 2 for morning in morning_errors)
    slope = min(1.0, max(0.0, sum(
        (morning - morning_center) * (daily - base_bias)
        for morning, daily in morning_pairs
    ) / max(variance, 1e-9)))
    nowcast_errors = [
        e if old.morning_error is None else e - slope * (old.morning_error - morning_center)
        for old, e in zip(training, errors)
    ]
    nowcast_bias = mean(nowcast_errors)
    nowcast_scale = max(1.0, stdev(nowcast_errors))
    rows = []
    for event in events:
        if not sample_for_market_comparison(event, calibration_start, stride):
            continue
        # Residuals are estimated once from training. Similar dates receive more
        # weight, and forecast disagreement influences the predictive dispersion.
        season = event.day.timetuple().tm_yday
        season_weights = [
            math.exp(2 * (math.cos(2 * math.pi * (old.day.timetuple().tm_yday - season) / 365.25) - 1))
            for old in training
        ]
        climatology_mu = sum(w * old.actual for w, old in zip(season_weights, training)) / sum(season_weights)
        climatology_sd = max(1.0, math.sqrt(
            sum(w * (old.actual - climatology_mu) ** 2 for w, old in zip(season_weights, training)) / sum(season_weights)
        ))
        weights = [
            sw / (1 + (old.disagreement - event.disagreement) ** 2 / 4)
            for sw, old in zip(season_weights, training)
        ]
        bias, dispersion = shrunk_residual(errors, weights, base_bias, base_scale)
        location = event.forecast_mean + bias
        nowcast_location, nowcast_dispersion = location, dispersion
        if event.morning_error is not None:
            adjusted_bias, nowcast_dispersion = shrunk_residual(nowcast_errors, weights, nowcast_bias, nowcast_scale)
            nowcast_location = event.forecast_mean + adjusted_bias + slope * (event.morning_error - morning_center)
        split = "calibration" if event.day < test_start else "test"
        for contract in event.contracts:
            if not (read_timestamp(contract["open_time"]) < event.as_of < read_timestamp(contract["close_time"])):
                continue
            prices = quote(event, contract, cache)
            if prices is None:
                continue
            bid, ask = prices
            bounds = (contract["lo"], contract["hi"])
            rows.append({
                "split": split, "day": event.day.isoformat(), "as_of": iso(event.as_of),
                "event_id": contract["event_ticker"], "ticker": contract["ticker"],
                "window_start": iso(stamp(event.day, 5)),
                "window_end": iso(stamp(event.day + timedelta(days=1), 5)),
                "settlement_ts": contract["settlement_ts"], "outcome": contract["outcome"],
                "p_climatology": rung_probability(climatology_mu, climatology_sd, *bounds),
                "p_baseline": rung_probability(event.forecast_mean + base_bias, base_scale, *bounds),
                "p_weather_only": rung_probability(location, dispersion, *bounds),
                "p_model": rung_probability(nowcast_location, nowcast_dispersion, *bounds),
                "market_price": (bid + ask) / 2, "bid": bid, "ask": ask,
            })
    return rows, {
        "training_events": len(training), "global_bias_f": base_bias, "global_sigma_f": base_scale,
        "metar_training_events": len(morning_pairs), "morning_adjustment_beta": slope,
    }


def shrunk_residual(errors, weights, global_bias, global_scale):
    # Forty global pseudo-observations shrink local residual estimates.
    weight_sum = 40 + sum(weights)
    bias = (40 * global_bias + sum(w * e for w, e in zip(weights, errors))) / weight_sum
    scale = max(1.0, math.sqrt((
        40 * (global_scale ** 2 + (global_bias - bias) ** 2) +
        sum(w * (e - bias) ** 2 for w, e in zip(weights, errors))
    ) / weight_sum))
    return bias, scale


def by_day(rows):
    data = defaultdict(list)
    for row in rows:
        data[row["day"]].append(row)
    return dict(sorted(data.items()))


def event_scores(rows, column):
    def logloss(prob, outcome):
        p = min(1 - 1e-6, max(1e-6, prob))
        return -math.log(p if outcome else 1 - p)
    return (
        mean((r[column] - r["outcome"]) ** 2 for r in rows),
        mean(logloss(r[column], r["outcome"]) for r in rows),
    )


def blend_score(rows, forecaster_weight):
    return mean(
        mean(((1 - forecaster_weight) * r["market_price"] + forecaster_weight * r["p_model"] - r["outcome"]) ** 2
             for r in contracts)
        for contracts in rows.values()
    )


def model_difference_ci(events, column, baseline, stride):
    differences = [event_scores(day, column)[0] - event_scores(day, baseline)[0] for day in events.values()]
    rng = random.Random(20261207)
    estimates = []
    n = len(differences)
    block_size = min(n, math.ceil(7 / stride))
    for _ in range(2000):
        sample = []
        while len(sample) < n:
            start = rng.randrange(n - block_size + 1)
            sample.extend(differences[start:start + block_size])
        estimates.append(mean(sample[:n]))
    estimates.sort()
    return [estimates[50], estimates[1950]]


def backtest(events, args, exclusions):
    rows, fit = model_rows(events, args.cache, args.calibration_start, args.test_start, args.event_stride)
    calibration = by_day([
        r for r in rows
        if r["split"] == "calibration" and read_timestamp(r["settlement_ts"]) < stamp(args.test_start, 12)
    ])
    test_rows = [r for r in rows if r["split"] == "test"]
    test = by_day(test_rows)
    if not calibration or not test:
        raise ValueError("both calibration and test must include pre-cutoff two-sided quotes")
    weight = min((i / 20 for i in range(21)), key=lambda w: blend_score(calibration, w))
    for r in rows:
        r["p_blend"] = weight * r["p_model"] + (1 - weight) * r["market_price"]
    metrics = {
        "contract_family": "Kalshi New York Central Park daily maximum temperature, NWS CLI rule",
        "start": args.start.isoformat(), "end": args.end.isoformat(),
        "calibration_start": args.calibration_start.isoformat(), "test_start": args.test_start.isoformat(),
        "forecast_as_of": "12:00 UTC on climate date",
        "holdout_first": min(test), "holdout_last": max(test),
        "calibration_events": len(calibration), "holdout_events": len(test),
        "holdout_contracts": len(test_rows),
        "event_stride_calendar_days": args.event_stride,
        "holdout_eligible_events": sum(
            event.day >= args.test_start and sample_for_market_comparison(event, args.calibration_start, args.event_stride)
            for event in events
        ),
        "holdout_eligible_contracts": sum(
            len(event.contracts)
            for event in events
            if event.day >= args.test_start and sample_for_market_comparison(event, args.calibration_start, args.event_stride)
        ),
        "contract_source_exclusions": exclusions,
        "blend_forecaster_weight": weight,
        "fit": fit,
        "metrics": {},
    }
    for column in SCORES:
        briers, losses = zip(*(event_scores(day, column) for day in test.values()))
        metrics["metrics"][column] = {
            "brier": mean(briers), "log_loss": mean(losses),
            "test_minus_market_brier_95_ci": model_difference_ci(test, column, "market_price", args.event_stride),
        }
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "weather_metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    with (args.output / "weather_predictions.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(metrics, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    here = Path(__file__).resolve().parent
    parser.add_argument("action", choices=["download", "backtest"])
    parser.add_argument("--start", type=date.fromisoformat, default=date(2025, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 9, 29))
    parser.add_argument("--calibration-start", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--test-start", type=date.fromisoformat, default=date(2026, 4, 1))
    parser.add_argument("--event-stride", type=int, default=3)
    parser.add_argument("--cache", type=Path, default=here / "raw")
    parser.add_argument("--output", type=Path, default=here / "results")
    args = parser.parse_args()
    if not args.start < args.calibration_start < args.test_start <= args.end:
        parser.error("dates must be ordered: start < calibration start < test start <= end")
    if args.event_stride < 1:
        parser.error("event stride must be at least 1 calendar day")
    markets = market_manifest(args.start, args.end, args.cache)
    observations = morning_observations(args.start, args.end, args.cache)
    forecasts = weather_forecasts(args.start, args.end, args.cache, observations)
    events, exclusions = event_rows(markets, forecasts)
    print(f"{len(events)} eligible market dates. Exclusions: {exclusions}", flush=True)
    if args.action == "download":
        download_candles(events, args.calibration_start, args.cache, args.event_stride)
    else:
        backtest(events, args, exclusions)


if __name__ == "__main__":
    main()
