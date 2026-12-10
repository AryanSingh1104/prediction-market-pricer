"""Compare public post-count models and $100 best-ask paper estimates."""

import argparse
import json
import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from urllib.error import URLError

from backtest import DAY, EASTERN, PostArchive, iso, range_probability
from collect_post_markets import KALSHI, event_slug, post_chunk, read
from download import GAMMA, XTRACKER, bucket, fetch, stamp
from edge_model import market_preparation, pace_predictions
from kalshi_post_transfer import rule_window, strike_range
from live import order_books, quantiles
from paper_post_signal import discover, live_fee
from post_signal import MIN_EV, MIN_SHARES, MIN_UPLIFT, QUOTE_AGE, SIX_HOURS, fee, predictions
from trend_features import growth_forecast
from validate_tweets import normalize


TRUMP_SERIES = "KXTRUTHSOCIALD"
MUSK_SERIES = {"elon-tweets": 7, "elon-tweets-48h": 2}
RELEASE = Path(__file__).resolve().parents[2]
DEFAULT_PARAMS = RELEASE / "results/post_signal_parameters.json"
TAIL_PRICE = .02


def refresh_archive(corpus, handle, platform, as_of):
    first, through = int(corpus["starts"][handle]), int(corpus["through"])
    splice = max(first, min(as_of, through) - 7 * DAY)
    retained = [tuple(row) for row in corpus["posts"][handle] if row[0] < splice and row[1] <= as_of]
    jobs = [(handle, platform, t, min(as_of, t + 7 * DAY)) for t in range(splice, as_of, 7 * DAY)]
    fresh = {}
    with ThreadPoolExecutor(max_workers=4) as group:
        for _, rows in group.map(post_chunk, jobs):
            for identifier, created, imported in rows:
                if not identifier or not splice <= created < as_of or imported > as_of:
                    continue
                pair = (created, imported)
                if fresh.setdefault(str(identifier), pair) != pair:
                    raise ValueError(f"Conflicting XTracker timestamps for {handle}")
    return PostArchive(retained + list(fresh.values())), first


def complete_ladder(markets):
    ordered = sorted(markets, key=lambda market: market["low"])
    lower = 0
    for market in ordered:
        if market["low"] != lower or (market["high"] is not None and market["high"] < market["low"]):
            raise ValueError("Invalid settlement bracket partition")
        lower = None if market["high"] is None else market["high"] + 1
    if lower is not None:
        raise ValueError("Settlement bracket partition lacks an upper tail")
    return ordered


def local_days(start, end):
    return (datetime.fromtimestamp(end, EASTERN) - datetime.fromtimestamp(start, EASTERN)).total_seconds() / DAY


def musk_events(as_of):
    events = defaultdict(list)
    for row in discover():
        start, end = stamp(row["startDate"]), stamp(row["endDate"]) + 1
        slug = event_slug(row.get("marketLink"))
        if slug and end > as_of and local_days(start, end) in MUSK_SERIES.values():
            metadata = fetch(f"{GAMMA}/events/slug/{slug}")
            family = metadata.get("seriesSlug")
            if (family not in MUSK_SERIES or MUSK_SERIES[family] != local_days(start, end)
                    or metadata.get("closed") or slug != metadata.get("slug")
                    or stamp(metadata["startTime"]) != start or stamp(metadata["endDate"]) != end):
                continue
            markets = []
            for market in metadata["markets"]:
                if "xtracker" not in market["description"].lower():
                    raise ValueError("Unexpected Polymarket settlement source")
                outcomes = json.loads(market["outcomes"])
                if sorted(outcomes) != ["No", "Yes"]:
                    raise ValueError("Invalid outcome names in the Polymarket bracket")
                low, high = bucket(market["groupItemTitle"])
                yes_token = json.loads(market["clobTokenIds"])[outcomes.index("Yes")]
                minimum = int(math.ceil(float(market.get("orderMinSize") or MIN_SHARES)))
                markets.append({"label": market["groupItemTitle"], "low": low, "high": high,
                                "condition_id": market["conditionId"], "token": yes_token,
                                "accepting_orders": bool(market["acceptingOrders"]), "minimum_order": minimum})
            events[family].append({"event": slug, "family": family, "start": start, "end": end,
                                   "tracker_id": row["id"], "markets": complete_ladder(markets)})
    return [min(rows, key=lambda item: (item["start"] > as_of, item["end"]))
            for _, rows in sorted(events.items())]


def trump_events(as_of):
    response = fetch(f"{KALSHI}/markets", {"series_ticker": TRUMP_SERIES, "status": "open", "limit": 200})
    if response.get("cursor"):
        raise ValueError("Kalshi open listing was truncated")
    grouped = defaultdict(list)
    for market in response["markets"]:
        grouped[market["event_ticker"]].append(market)
    events = []
    for ticker, group in grouped.items():
        windows = {rule_window(market["rules_secondary"]) for market in group}
        if len(windows) != 1:
            raise ValueError("Kalshi brackets disagree about the observation window")
        start, end = next(iter(windows))
        if not start <= as_of < end or local_days(start, end) != 1:
            continue
        metadata = fetch(f"{KALSHI}/events/{ticker}")["event"]
        if not metadata["mutually_exclusive"] or metadata["series_ticker"] != TRUMP_SERIES:
            raise ValueError("Unexpected Kalshi event series or payout structure")
        markets = []
        for market in group:
            low, high = strike_range(market)
            markets.append({"label": market["yes_sub_title"], "low": low, "high": high,
                            "condition_id": market["ticker"], "token": market["ticker"],
                            "accepting_orders": bool(market["open_time"] and stamp(market["open_time"]) <= as_of
                                                     < stamp(market["close_time"])),
                            "minimum_order": MIN_SHARES})
        events.append({"event": ticker, "family": TRUMP_SERIES, "start": start, "end": end,
                       "markets": complete_ladder(markets)})
    return events


def kalshi_book(market):
    orderbook = fetch(f"{KALSHI}/markets/{market['token']}/orderbook", {"depth": 1})["orderbook_fp"]
    yes = max(((float(p), float(q)) for p, q in (orderbook.get("yes_dollars") or [])), default=(None, None))
    no = max(((float(p), float(q)) for p, q in (orderbook.get("no_dollars") or [])), default=(None, None))
    return {"bid": yes[0], "bid_size": yes[1], "ask": round(1 - no[0], 4) if no[0] is not None else None,
            "ask_size": no[1], "venue_age_seconds": None, "received_utc": iso(time.time())}


def polyp_book(quote, received):
    if not quote:
        return None
    return {"bid": quote["yes_bid"], "bid_size": quote["yes_bid_size"], "ask": quote["yes_ask"],
            "ask_size": quote["yes_ask_size"], "venue_age_seconds": quote["book_age_seconds"],
            "received_utc": received, "venue_timestamp_utc": quote["order_book_updated_utc"]}


def get_quotes(event, venue):
    active = [m for m in event["markets"] if m["accepting_orders"]]
    if venue == "polymarket":
        book, received = order_books([m["token"] for m in active])
        with ThreadPoolExecutor(max_workers=6) as pool:
            fees = {m["condition_id"]: schedule for m, schedule in zip(active, pool.map(live_fee, active))}
        return {m["token"]: polyp_book(book.get(m["token"]), received) for m in active}, fees
    info = fetch(f"{KALSHI}/series/{TRUMP_SERIES}")["series"]
    multiplier = float(info["fee_multiplier"])
    # Both listed quadratic schedules charge the same taker coefficient.
    if (info["fee_type"] not in {"quadratic", "quadratic_with_maker_fees"}
            or not math.isfinite(multiplier) or multiplier < 0):
        raise ValueError("Unsupported Kalshi series taker schedule")
    with ThreadPoolExecutor(max_workers=6) as pool:
        quotes = {m["token"]: q for m, q in zip(active, pool.map(kalshi_book, active))}
    return quotes, {m["condition_id"]: {"type": info["fee_type"], "multiplier": multiplier} for m in active}


def market_anchor(markets, quotes, observed):
    prices, missing, bounded = [], [], []
    for m in markets:
        q = quotes.get(m["token"])
        if m["high"] is not None and m["high"] < observed:
            prices.append(0.)
            continue
        bid, ask = q and q["bid"], q and q["ask"]
        age = q and q["venue_age_seconds"]
        if q and (age is None or 0 <= age <= QUOTE_AGE):
            if bid is not None and ask is not None and 0 < bid <= ask < 1:
                prices.append((bid + ask) / 2)
                continue
            if bid is None and ask is not None and 0 < ask <= TAIL_PRICE:
                prices.append(ask / 2)
                bounded.append(m["label"])
                continue
            if ask is None and bid is not None and 1 - TAIL_PRICE <= bid < 1:
                prices.append((bid + 1) / 2)
                bounded.append(m["label"])
                continue
        missing.append(m["label"])
    if missing or not any(prices):
        return None, {"status": "incomplete_ladder", "blocked_brackets": missing, "tail_bounds": bounded}
    return market_preparation(markets, prices, observed), {
        "status": "illustrative_with_tail_bounds" if bounded else "displayed_two_sided_ladder",
        "blocked_brackets": missing, "tail_bounds": bounded}


def price_ladder(pmf, observed, markets):
    return normalize([range_probability(pmf, observed, m["low"], m["high"]) for m in markets])


def charge(venue, price, shares, schedule):
    if venue == "polymarket":
        return Decimal(str(fee(float(price), schedule))) * shares
    model = Decimal(".07") * Decimal(str(schedule["multiplier"])) * shares * price * (1 - price)
    trade_fee = model.quantize(Decimal(".000001"), rounding=ROUND_CEILING)
    # One hypothetical match for a direct member, using Kalshi's balance precision.
    return (price * shares + trade_fee).quantize(Decimal(".0001"), rounding=ROUND_CEILING) - price * shares


def best_ask_size(venue, ask, depth, schedule, cash, minimum, stress=0):
    price, budget, buffer = Decimal(str(ask)), Decimal(str(cash)), Decimal(str(stress))
    if not (0 < price < 1 and math.isfinite(depth) and depth > 0 and budget > 0 and buffer >= 0):
        raise ValueError("Invalid paper size inputs")
    left, right = 0, min(int(depth), int(budget / price))
    while left < right:
        middle = (left + right + 1) // 2
        cost = (price + buffer) * middle + charge(venue, price, middle, schedule)
        if cost <= budget:
            left = middle
        else:
            right = middle - 1
    if left < minimum:
        return None
    trade_fee = charge(venue, price, left, schedule)
    spent = (price + buffer) * left + trade_fee
    return {"contracts": left, "fee_dollars": float(trade_fee), "all_in_cash_dollars": float(spent),
            "cash_unallocated_dollars": float(budget - spent), "settlement_profit_if_yes_dollars": float(left - spent),
            "settlement_loss_if_no_dollars": float(spent)}


def compare_candidates(venue, markets, quotes, fees, forecasts, cash):
    tests = {}
    for name in ("clock_tilt", "updated"):
        rows = []
        for i, m in enumerate(markets):
            q, schedule = quotes.get(m["token"]), fees.get(m["condition_id"])
            ask, depth, age = (q.get(field) if q else None for field in ("ask", "ask_size", "venue_age_seconds"))
            if (ask is None or not 0 < ask < 1 or depth is None or depth < m["minimum_order"]
                    or schedule is None or (age is not None and not 0 <= age <= QUOTE_AGE)):
                continue
            normal = best_ask_size(venue, ask, depth, schedule, cash, m["minimum_order"])
            if not normal:
                continue
            probability = forecasts[name][i]
            uplift = probability - forecasts["market"][i]
            ev = probability - normal["all_in_cash_dollars"] / normal["contracts"]
            stress = best_ask_size(venue, ask, depth, schedule, cash, m["minimum_order"], stress=.01)
            rows.append({"bracket": m["label"], "condition_id": m["condition_id"], "ask_dollars": ask,
                         "displayed_size": depth, "estimated_probability_yes": probability,
                         "market_probability_yes": forecasts["market"][i], "model_uplift": uplift,
                         "expected_net_per_share": ev, "indicative_expected_pnl_dollars": ev * normal["contracts"],
                         "meets_price_and_uplift_screen": ev >= MIN_EV and uplift >= MIN_UPLIFT,
                         "single_quote_mock": normal, "single_quote_plus_one_cent_mock": stress})
        tests[name] = {"candidates_at_observed_asks": len(rows),
                       "price_and_uplift_matches": sum(row["meets_price_and_uplift_screen"] for row in rows),
                       "best_quote_estimates": sorted(rows, key=lambda row: row["expected_net_per_share"], reverse=True)[:3]}
    return tests


def describe_market(event, venue, archive, first, cutoff, params, growth_weight, cash):
    start, end, markets = (event[key] for key in ("start", "end", "markets"))
    result = {"event": event["event"], "venue": venue, "family": event["family"], "start_utc": iso(start),
              "end_utc": iso(end), "observation_cutoff_utc": iso(cutoff), "six_hour_checkpoint_utc": iso(end - SIX_HOURS),
              "observed_posts": 0, "paper_entries": 0, "realized_pnl_dollars": None}
    if cutoff < start:
        return {**result, "status": "awaiting_count_window"}
    observed = archive.count(start, cutoff, imported_by=cutoff)
    verification = None
    if venue == "polymarket":
        tracker = fetch(f"{XTRACKER}/trackings/{event['tracker_id']}", {"includeStats": "true"})
        verification = tracker["data"].get("stats", {}).get("total") if tracker["success"] else None
    quotes, schedules = get_quotes(event, venue)
    pace, burst, features = pace_predictions(archive, first, start, end, cutoff)
    count_forecast = quantiles(pace, observed)
    result.update(observed_posts=observed, tracker_official_total_at_later_read=verification,
                  tracker_count_agrees=(verification == observed) if verification is not None else None,
                  count_source="XTracker" if venue == "polymarket" else "XTracker proxy for Kalshi Roll Call",
                  expected_remaining_posts=features["pace_mean_remaining"],
                  pace_count_p10_p50_p90=count_forecast, features=features,
                  brackets=[{**m, "quote": quotes.get(m["token"]), "taker_schedule": schedules.get(m["condition_id"])} for m in markets])
    # A cross-source count cannot make a Kalshi outcome impossible.
    reference, status = market_anchor(markets, quotes, observed if verification == observed else 0)
    result["market_anchor"] = status
    if reference is None:
        return {**result, "status": "incomplete_ladder", "mock_comparison": {}}
    pace_ladder, burst_ladder = [price_ladder(dist, observed, markets) for dist in (pace, burst)]
    baseline = predictions(reference, pace_ladder, burst_ladder, params["clock"], params["burst"], params.get("market_power", 1))
    if venue == "polymarket":
        updated, growth_signals = growth_forecast(archive, cutoff, pace, features["pace_mean_remaining"], markets,
                                                  observed, baseline["clock_tilt"], growth_weight)
        update_name = "Musk seven-day growth tilt"
        result["features"].update(growth_signals)
    else:
        updated = baseline["burst_tilt"]
        update_name = "Trump two-hour versus twelve-hour burst tilt"
    baseline["updated"] = updated
    for i, row in enumerate(result["brackets"]):
        row.update(market_probability=reference[i], clock_probability=baseline["clock_tilt"][i],
                   updated_probability=updated[i])
    return {**result, "status": "indicative_snapshot_only", "updated_variant": update_name,
            "mock_comparison": compare_candidates(venue, markets, quotes, schedules, baseline, cash)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--params", type=Path, default=DEFAULT_PARAMS)
    parser.add_argument("--trend-report", type=Path, help="Override the pinned growth weight with a completed replay")
    parser.add_argument("--growth-weight", type=float)
    parser.add_argument("--cash", type=float, default=100.)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not math.isfinite(args.cash) or args.cash <= 0:
        parser.error("--cash must be a positive finite dollar amount")
    cutoff, corpus, params = int(time.time()), read(args.corpus), read(args.params)
    weight = args.growth_weight
    if weight is None:
        weight = read(args.trend_report)["method"]["growth_weight_fit"] if args.trend_report else params.get("growth")
    if weight is None:
        parser.error("The parameter file needs a growth weight. Supply --growth-weight or --trend-report.")
    if not math.isfinite(weight) or not -.5 <= weight <= .5:
        parser.error("--growth-weight must be finite and within [-0.5, 0.5]")
    venues = (("polymarket", "elonmusk", "X", musk_events), ("kalshi", "realDonaldTrump", "TRUTH_SOCIAL", trump_events))
    events, errors = [], {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {venue: (pool.submit(refresh_archive, corpus, handle, platform, cutoff), pool.submit(collect, cutoff))
                 for venue, handle, platform, collect in venues}
        pending = {}
        for venue, (posts, markets) in tasks.items():
            try:
                archive, first = posts.result()
                for event in markets.result():
                    pending[event["event"]] = pool.submit(describe_market, event, venue, archive, first, cutoff, params, weight, args.cash)
            except (URLError, TimeoutError, KeyError, ValueError) as error:
                errors[venue] = str(error)
        for key, task in pending.items():
            try:
                events.append(task.result())
            except (URLError, TimeoutError, KeyError, ValueError) as error:
                errors[key] = str(error)
    document = {"as_of_utc": iso(cutoff), "finished_utc": iso(time.time()), "cash_dollars": args.cash,
                "growth_weight": weight, "events": events, "source_errors": errors,
                "method": "Public read-only snapshot. Six-hour timing requires a prospective capture and five-second recheck. "
                          "Each mock separately sizes whole contracts to cash and the visible best-ask size. "
                          "Payout scenarios are conditional. One-sided tails within 2 cents may provide indicative midpoint bounds. "
                          "Polymarket fees use the live condition schedule. Kalshi uses the verified series taker multiplier "
                          "and single-fill direct member rounding. The weekly Musk comparison is exploratory transfer. "
                          "Historical Kalshi reference uses completed candle quotes; live snapshot reference uses visible books.",
                "sources": ["https://xtracker.polymarket.com/docs", "https://docs.polymarket.com/trading/fees",
                            "https://docs.kalshi.com/api-reference/market/get-market-orderbook",
                            "https://kalshi.com/docs/kalshi-fee-schedule.pdf", "https://docs.kalshi.com/getting_started/fee_rounding"]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in document.items() if key in ("as_of_utc", "source_errors")} | {
        "events": [[event["event"], event["status"], event["observed_posts"], event["paper_entries"]] for event in events]}))


if __name__ == "__main__":
    main()
