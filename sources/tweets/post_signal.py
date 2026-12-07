"""Fit one posting-burst coefficient and evaluate forecasts and fixed paper trades."""

import argparse
import csv
import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, stdev

from backtest import PostArchive, iso, range_probability
from collect_post_markets import musk48_corpus, read, save
from download import stamp
from edge_model import (
    MAX_WEIGHT, SPLIT, TEMPERATURES, TRAINING_PENALTY, block_interval, calibrated, chronological_slices,
    direction, fit_weight, market_preparation, pace_predictions, tilt,
)
from validate_tweets import categorical_score, market_distribution, normalize

MIN_EV = .02
MIN_UPLIFT = .01
MIN_SHARES = 5
QUOTE_AGE = 120
SIX_HOURS = 6 * 3600
MODELS = ("market", "pace_only", "clock_tilt", "burst_tilt", "market_calibrated")


@dataclass
class Forecast:
    slug: str
    start: int
    end: int
    at: int
    brackets: list
    winner: int
    market: list
    pace: list
    burst: list


def known_count(archive, start, at):
    return archive.count(start, at, imported_by=at)


def price_signals(archive, first, start, end, at, brackets, observed):
    pace, burst, features = pace_predictions(archive, first, start, end, at)
    ladder = [normalize([range_probability(pmf, observed, m["low"], m["high"]) for m in brackets])
              for pmf in (pace, burst)]
    return ladder[0], ladder[1], features


def forecast(event, archive, first):
    start, end, markets = event["start"], event["end"], event["markets"]
    at = end - SIX_HOURS
    winner = next(i for i, m in enumerate(markets) if m["yes"])
    count = archive.count(start, end)
    payout = markets[winner]
    if count < payout["low"] or (payout["high"] is not None and count > payout["high"]):
        return None, "tracker_payout_mismatch"
    observed = known_count(archive, start, at)
    market = market_distribution(markets, 6, at, observed)
    if market is None:
        return None, "missing_feasible_prices"
    market = market_preparation(markets, market, observed)
    try:
        pace, burst, _ = price_signals(archive, first, start, end, at, markets, observed)
    except ValueError as error:
        if str(error) != "Insufficient comparable clock history":
            raise
        return None, "insufficient_tracker_warmup"
    return Forecast(event["slug"], start, end, at, markets, winner, market, pace, burst), None


def nonoverlapping(events):
    last_end = -math.inf
    for event in sorted(events, key=lambda r: (r["end"], r["start"], r["slug"])):
        if event["start"] >= last_end:
            yield event
            last_end = event["end"]


def build(events, archive, first):
    rows, counts = [], Counter()
    for event in nonoverlapping(events):
        counts["nonoverlapping"] += 1
        row, reason = forecast(event, archive, first)
        if row is None:
            counts[reason] += 1
        else:
            rows.append(row)
            counts["matched"] += 1
    counts["listed"] = len(events)
    return rows, dict(counts)


def predictions(market, pace, burst, weight, burst_weight, market_power=1):
    clock = tilt(market, direction(market, pace), weight)
    return dict(market=market, pace_only=pace, clock_tilt=clock,
                burst_tilt=tilt(clock, direction(pace, burst), burst_weight),
                market_calibrated=market if market_power == 1 else calibrated(market, market_power))


def fit_burst(rows, weight):
    evidence = [(predictions(r.market, r.pace, r.burst, weight, 0)["clock_tilt"],
                 direction(r.pace, r.burst), r.winner) for r in rows]

    def derivative(coefficient):
        terms = []
        for clock, shifts, winner in evidence:
            adjusted = tilt(clock, shifts, coefficient)
            terms.append(math.fsum(p * shift for p, shift in zip(adjusted, shifts)) - shifts[winner])
        return mean(terms) + TRAINING_PENALTY * coefficient

    low, high = -MAX_WEIGHT, MAX_WEIGHT
    if derivative(low) >= 0:
        return low
    if derivative(high) <= 0:
        return high
    for _ in range(40):
        mid = (low + high) / 2
        if derivative(mid) < 0:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def fit_train(rows):
    training = [row for row in rows if row.end <= SPLIT]
    weight = fit_weight(training)
    market_power = min(TEMPERATURES, key=lambda power: (
        mean(categorical_score(calibrated(row.market, power), row.winner)[1] for row in training),
        abs(power - 1),
    ))
    return {"clock": weight, "burst": fit_burst(training, weight), "market_power": market_power,
            "development_events": len(training),
            "holdout_start": iso(SPLIT)}


def forecast_rows(rows, params):
    return [
        (row, predictions(row.market, row.pace, row.burst, params["clock"], params["burst"], params.get("market_power", 1)))
        for row in rows if row.start >= SPLIT
    ]


def score(rows):
    if not rows:
        return None
    by_name = {name: [categorical_score(p[name], row.winner) for row, p in rows] for name in MODELS}
    metrics = {}
    for name, scores in by_name.items():
        market_delta = [x[1] - y[1] for x, y in zip(scores, by_name["market"])]
        clock_delta = [x[1] - y[1] for x, y in zip(scores, by_name["clock_tilt"])]
        metrics[name] = {
            "brier": mean(x[0] for x in scores), "log_loss": mean(x[1] for x in scores),
            "hits": sum(x[2] for x in scores),
            "log_delta_vs_market_interval": block_interval(market_delta) if name != "market" else None,
            "log_delta_vs_clock_interval": block_interval(clock_delta) if name == "burst_tilt" else None,
        }
        if name in {"clock_tilt", "burst_tilt"}:
            metrics[name]["log_delta_vs_market_by_time"] = chronological_slices(
                [r for r, _ in rows], market_delta,
            )
    return dict(events=len(rows), scores=metrics)


def fee(ask, schedule):
    rate, exponent = schedule if isinstance(schedule, (list, tuple)) else (schedule, 1)
    return rate * (ask * (1 - ask)) ** exponent


def good_ask(quote):
    return (quote is not None and quote.get("ask") is not None and 0 < quote["ask"] < 1
            and (quote.get("bid") is None or 0 <= quote["bid"] <= quote["ask"])
            and quote.get("size") is not None and quote["size"] >= MIN_SHARES
            and quote.get("age") is not None and 0 <= quote["age"] <= QUOTE_AGE
            and quote.get("depth_age") is not None and 0 <= quote["depth_age"] <= QUOTE_AGE)


def choose(brackets, market, model, quotes, fee_rate, extra):
    options = []
    for index, (market_p, model_p, quote) in enumerate(zip(market, model, quotes)):
        if not good_ask(quote) or model_p - market_p < MIN_UPLIFT:
            continue
        ask = quote["ask"]
        schedule = fee_rate if not isinstance(fee_rate, dict) else fee_rate.get(brackets[index]["condition_id"])
        if schedule is None:
            continue
        net = model_p - ask - fee(ask, schedule) - extra
        if net >= MIN_EV:
            options.append((net, -index, ask))
    if options:
        net, reversed_index, ask = max(options)
        index = -reversed_index
        return {"index": index, "condition_id": brackets[index]["condition_id"], "limit": ask,
                "expected_profit_at_limit": net}


def recheck(entry, quotes):
    if entry:
        quote = quotes[entry["index"]]
        if good_ask(quote) and quote["ask"] <= entry["limit"]:
            return quote["ask"]
    return None


def lookup_quotes(path):
    if path is None:
        return {}
    with path.open(newline="") as source:
        return {
            (r["event_id"], r["condition_id"]): {
                "ask": number(r["ask"]), "bid": number(r["bid"]), "size": number(r["ask_size"]),
                "age": number(r["quote_age_seconds"]), "depth_age": number(r["ask_depth_age_seconds"]),
            }
            for r in csv.DictReader(source)
        }


def number(value):
    return float(value) if value not in (None, "") else None


def sharpe(values):
    if len(values) < 2 or not (volatility := stdev(values)):
        return None
    return mean(values) / volatility


def weekly_metrics(returns):
    weeks = defaultdict(float)
    for end, pnl in returns:
        day = datetime.fromtimestamp(end, timezone.utc)
        monday = (int(end // 86400) - day.weekday()) * 86400
        weeks[monday] += pnl
    if not weeks:
        return {}
    weekdays = list(range(min(weeks), max(weeks) + 1, 7 * 86400))
    profits = [weeks[week] for week in weekdays]
    weekly_sharpe = sharpe(profits)
    # The same weekly series includes idle weeks and same-week dependence.
    rng = random.Random(48)
    draws = []
    if len(profits) >= 8 and weekly_sharpe is not None:
        for _ in range(4000):
            sampled = []
            while len(sampled) < len(profits):
                start = rng.randrange(len(profits))
                sampled.extend((profits[start], profits[(start + 1) % len(profits)]))
            simulated = sharpe(sampled[:len(profits)])
            if simulated is not None:
                draws.append(simulated)
    draws.sort()
    return {
        "weeks": len(profits), "weekly_sharpe": weekly_sharpe,
        "weekly_sharpe_interval": [draws[int(.025 * len(draws))], draws[int(.975 * len(draws))]] if draws else None,
        "total_pnl": sum(profits),
        "pnl_without_biggest_winner": sum(profits) - max(0, max(pnl for _, pnl in returns)),
        "pnl_by_third": [sum(pnl for _, pnl in returns[i * len(returns) // 3:(i + 1) * len(returns) // 3])
                         for i in range(3)],
        "weekly_pnl": {iso(week)[:10]: weeks[week] for week in weekdays},
    }


def historical_paper(rows, quotes, delayed, fee_rate, extra):
    result = {}
    for model in ("clock_tilt", "burst_tilt"):
        returns, entries = [], []
        archive_gaps, selected_at_decision = 0, 0
        for row, p in rows:
            keys = [(row.slug, m["condition_id"]) for m in row.brackets]
            initial = [quotes.get(key) for key in keys]
            if not any(q is not None for q in initial):
                archive_gaps += 1
                continue
            entry = choose(row.brackets, row.market, p[model], initial, fee_rate, extra)
            checked = [delayed.get(key) for key in keys] if delayed is not None else initial
            if not any(q is not None for q in checked):
                archive_gaps += 1
                continue
            selected_at_decision += entry is not None
            ask = recheck(entry, checked)
            pnl = 0.0
            if ask is not None:
                win = row.winner == entry["index"]
                pnl = int(win) - ask - fee(ask, fee_rate) - extra
                entries.append({**entry, "event": row.slug, "paper_ask": ask, "won": win, "pnl": pnl})
            returns.append((row.end, pnl))
        result[model] = {
            "covered_events": len(returns), "archive_gap_events": archive_gaps,
            "selected_at_decision": selected_at_decision, "signals": len(entries), "wins": sum(e["won"] for e in entries),
            "expected_profit": sum(e["expected_profit_at_limit"] for e in entries), "entries": entries,
            **weekly_metrics(returns),
        }
    return result


def midpoint_check(rows, quotes, params):
    """Use raw midpoint for paired binary scores and complete fresh ladders for categorical scores."""
    binary_errors = defaultdict(list)
    complete = []
    for row, probs in rows:
        midprices, matched = [], []
        for index, market in enumerate(row.brackets):
            quote = quotes.get((row.slug, market["condition_id"]))
            if not probs["market"][index]:
                midprices.append(0.0)
                continue
            if (quote is None or quote["bid"] is None or quote["ask"] is None or quote["age"] is None
                    or not 0 < quote["bid"] <= quote["ask"] < 1 or not 0 <= quote["age"] <= QUOTE_AGE):
                midprices.append(None)
                continue
            midpoint = (quote["bid"] + quote["ask"]) / 2
            midprices.append(midpoint)
            matched.append((index, midpoint))
        if matched:
            binary_errors["midpoint"].append(mean((p - (row.winner == k)) ** 2 for k, p in matched))
            for name in MODELS:
                binary_errors[name].append(mean((probs[name][k] - (row.winner == k)) ** 2 for k, _ in matched))
        if all(p is not None for p in midprices):
            market = normalize(midprices)
            complete.append((row, predictions(
                market, row.pace, row.burst, params["clock"], params["burst"], params.get("market_power", 1),
            )))
    return {"two_sided_events": len(binary_errors["midpoint"]),
            "paired_binary_brier": {name: mean(values) for name, values in binary_errors.items() if values},
            "complete_midpoint_ladder": score(complete)}



def transfer(corpus, params, quotes=None, delayed=None):
    grouped = defaultdict(list)
    for event in corpus["events"]:
        grouped[event["account"], round(event["days"], 1)].append(event)
    results = []
    for (account, days), events in sorted(grouped.items()):
        archive = PostArchive(corpus["posts"].get(account, []))
        rows, coverage = build(events, archive, corpus["starts"][account])
        holdout = forecast_rows(rows, params)
        result = {"account": account, "window_days": days, "coverage_all_dates": coverage,
                  "holdout": score(holdout)}
        if quotes is not None and delayed is not None and holdout:
            result["book_midpoint_check"] = midpoint_check(holdout, quotes, params)
            result["paper_five_second"] = historical_paper(holdout, quotes, delayed, .01, 0)
            result["paper_five_second_plus_1_cent"] = historical_paper(holdout, quotes, delayed, .01, .01)
        results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--musk", type=Path)
    parser.add_argument("--transfer", type=Path)
    parser.add_argument("--quotes", type=Path)
    parser.add_argument("--delayed-quotes", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not (args.musk or args.transfer):
        parser.error("specify --musk or --transfer")
    transfer_corpus = read(args.transfer) if args.transfer else None
    corpus = read(args.musk) if args.musk else musk48_corpus(transfer_corpus)
    rows, coverage = build(corpus["events"], PostArchive(corpus["posts"]), corpus["post_start"])
    params = fit_train(rows)
    holdout = forecast_rows(rows, params)
    results = {"params": params, "musk_48h": {"coverage_all_dates": coverage, "holdout": score(holdout)}}
    quotes, delayed = None, None
    if args.quotes:
        quotes = lookup_quotes(args.quotes)
        delayed = lookup_quotes(args.delayed_quotes) if args.delayed_quotes else None
        results["musk_48h"]["book_midpoint_check"] = midpoint_check(holdout, quotes, params)
        results["paper"] = {
            "historical_fee_rate_assumption": .01, "quantity_units_per_event": 1, "actual_fills": False,
            "quotes_at_decision": historical_paper(holdout, quotes, None, .01, 0),
            "five_second_recheck": historical_paper(holdout, quotes, delayed, .01, 0) if delayed is not None else None,
            "five_second_recheck_plus_1_cent": historical_paper(holdout, quotes, delayed, .01, .01)
            if delayed is not None else None,
        }
    if args.transfer:
        results["polymarket_transfer"] = transfer(transfer_corpus, params, quotes, delayed)
    save(args.output, results)


if __name__ == "__main__":
    main()
