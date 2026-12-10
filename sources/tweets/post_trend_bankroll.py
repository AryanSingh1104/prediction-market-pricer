"""Replay a cash-funded Musk paper account against archived five-second asks."""

import argparse
import csv
import json
import math
from collections import Counter
from decimal import Decimal
from pathlib import Path

from backtest import DAY, PostArchive, iso
from download import stamp
from edge_model import pace_predictions
from paper_post_signal import RECHECK_SECONDS, normalized_live_book
from post_signal import MIN_SHARES, SIX_HOURS, choose, number, predictions, recheck
from trend_features import bucket_probabilities, growth_forecast


COHORT = "polymarket_musk_48h"
MODELS = ("clock_tilt", "growth_tilt")
FEE_RATE = Decimal("0.01")
STRESS_COSTS = (Decimal(0), Decimal("0.01"))
LOWER_CAP = Decimal(20)


def read_quotes(path):
    quotes = {}
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = (row["event_id"], row["condition_id"])
            if key in quotes:
                raise ValueError(f"Duplicate order book row for {key}")
            quotes[key] = {
                "ask": number(row["ask"]), "bid": number(row["bid"]), "size": number(row["ask_size"]),
                "age": number(row["quote_age_seconds"]), "depth_age": number(row["ask_depth_age_seconds"]),
                "receipt": stamp(row["quote_received_at"]) if row["quote_received_at"] else None,
                "token": row["yes_token"],
            }
    return quotes


def snapshot(quotes, event, at):
    levels = []
    for market in event["markets"]:
        quote = quotes.get((event["slug"], market["condition_id"]))
        if quote and quote["token"] != market["token"]:
            raise ValueError(f"Order book token differs from {market['condition_id']}")
        if not (quote and quote["receipt"] is not None and quote["receipt"] <= at
                and market["opened"] <= at < market["closed"]):
            quote = None
        elif quote["age"] is not None and not math.isclose(quote["age"], at - quote["receipt"], abs_tol=.002):
            raise ValueError(f"Order book age differs from the replay clock for {event['slug']}")
        levels.append(quote)
    return levels


def prepare(cohort_report, corpus, at_cutoff, at_recheck):
    events = {item["slug"]: item for item in corpus["events"]}
    prepared = []
    previous_end = float("-inf")
    for row in sorted(cohort_report["samples"], key=lambda sample: sample["start_utc"]):
        event = events[row["event"]]
        start, end, cutoff = (stamp(row[field]) for field in ("start_utc", "end_utc", "cutoff_utc"))
        brackets = event["markets"]
        winners = [market["label"] for market in brackets if market["yes"] == 1]
        if ((start, end, cutoff) != (event["start"], event["end"], event["end"] - SIX_HOURS)
                or start < previous_end or row["brackets"] != [market["label"] for market in brackets]
                or winners != [row["settled_bracket"]]):
            raise ValueError(f"Forecast does not align with the resolved market {event['slug']}")
        previous_end = end
        initial = snapshot(at_cutoff, event, cutoff)
        delayed = snapshot(at_recheck, event, cutoff + RECHECK_SECONDS)
        prepared.append({"market": event, "forecast": row, "decision": cutoff,
                         "initial": initial, "delayed": delayed,
                         "covered": any(initial) and any(delayed),
                         "strict_book": normalized_live_book(brackets, initial, row["observed_posts"]) is not None})
    return prepared


def simulate(events, model, starting_cash, max_stake, extra):
    cash = starting_cash
    equity = peak = starting_cash
    max_drawdown = largest_winner = Decimal(0)
    rows, pending = [], []

    def release(until):
        nonlocal cash, equity, peak, max_drawdown, largest_winner
        ready = sorted((row for row in pending if row["release_time"] <= until), key=lambda row: row["release_time"])
        for row in ready:
            cash += row["payout"]
            equity += row["pnl"]
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
            largest_winner = max(largest_winner, row["pnl"])
            row["cash_after_settlement"] = cash
            row["equity_after_settlement"] = equity
        pending[:] = [row for row in pending if row["release_time"] > until]

    for item in events:
        active_at = item["decision"] + RECHECK_SECONDS
        release(active_at)
        market, forecast = item["market"], item["forecast"]
        row = {"event": market["slug"], "decision_utc": iso(item["decision"]), "recheck_utc": iso(active_at),
               "starting_available_cash": cash, "settled_bracket": forecast["settled_bracket"]}
        rows.append(row)
        if not item["covered"]:
            row["status"] = "missing_snapshot"
            continue
        probabilities = forecast["forecast_probabilities"]
        entry = choose(market["markets"], probabilities["market"], probabilities[model], item["initial"],
                       float(FEE_RATE), float(extra))
        if entry is None:
            row["status"] = "no_signal"
            continue
        bracket = market["markets"][entry["index"]]
        row.update(bracket=bracket["label"], signal_limit=entry["limit"],
                   expected_value_after_costs=entry["expected_profit_at_limit"])
        ask = recheck(entry, item["delayed"])
        if ask is None:
            row["status"] = "recheck_failed" if item["delayed"][entry["index"]] else "selected_quote_unavailable"
            continue

        ask = Decimal(str(ask))
        depth = Decimal(str(item["delayed"][entry["index"]]["size"]))
        per_share_fee = FEE_RATE * ask * (1 - ask)
        all_in = ask + per_share_fee + extra
        shares = min(int(depth), int(min(cash, max_stake) // all_in))
        if shares < MIN_SHARES:
            row["status"] = "insufficient_available_cash"
            continue
        cost = all_in * shares
        payout = Decimal(shares) if bracket["yes"] else Decimal(0)
        cash -= cost
        release_time = max(level["closed"] for level in market["markets"])
        release_time = max(release_time, market["end"])
        row.update(status="filled", shares=shares, ask=ask, displayed_ask_depth=depth,
                   taker_fee=per_share_fee * shares, added_cost=extra * shares,
                   cost=cost, cash_after_entry=cash, settlement_utc=iso(release_time),
                   payout=payout, pnl=payout - cost, release_time=release_time)
        pending.append(row)
    release(float("inf"))
    fills = [row for row in rows if row["status"] == "filled"]
    for row in fills:
        row.pop("release_time")
    return {"model": model, "extra_cost_per_share": extra,
            "starting_cash": starting_cash, "ending_cash": cash, "total_pnl": cash - starting_cash,
            "maximum_settled_equity_drawdown": max_drawdown,
            "pnl_excluding_largest_winner": cash - starting_cash - largest_winner,
            "fills": len(fills), "wins": sum(row["payout"] > 0 for row in fills),
            "total_shares": sum(row["shares"] for row in fills),
            "total_capital_deployed_across_entries": sum((row["cost"] for row in fills), Decimal(0)),
            "total_taker_fees": sum((row["taker_fee"] for row in fills), Decimal(0)),
            "decisions_by_status": dict(Counter(row["status"] for row in rows)), "ledger": rows}


def run_arms(events, cash, limit):
    return [simulate(events, model, cash, limit, extra) for model in MODELS for extra in STRESS_COSTS]


def strict_reference(events, corpus, params, growth_weight):
    archive = PostArchive(corpus["posts"]["elonmusk"])
    first = corpus["starts"]["elonmusk"]
    comparable = []
    for item in events:
        if not item["strict_book"] or not item["covered"]:
            continue
        event, forecast, cutoff = item["market"], item["forecast"], item["decision"]
        markets, observed = event["markets"], forecast["observed_posts"]
        reference = normalized_live_book(markets, item["initial"], observed)
        pace, burst, features = pace_predictions(archive, first, event["start"], event["end"], cutoff)
        pace_brackets, burst_brackets = (bucket_probabilities(pmf, markets, observed) for pmf in (pace, burst))
        probs = predictions(reference, pace_brackets, burst_brackets, params["clock"], params["burst"],
                            params.get("market_power", 1))
        probs["growth_tilt"], _ = growth_forecast(archive, cutoff, pace, features["pace_mean_remaining"],
                                                markets, observed, probs["clock_tilt"], growth_weight)
        comparable.append({**item, "forecast": {**forecast, "forecast_probabilities": probs}})
    return comparable


def without_largest_win(events, arms, cash, limit):
    counterfactuals = []
    for arm in arms:
        wins = [row for row in arm["ledger"] if row.get("pnl", 0) > 0]
        if not wins:
            continue
        omit = max(wins, key=lambda row: row["pnl"])["event"]
        remaining = [item for item in events if item["market"]["slug"] != omit]
        adjusted = simulate(remaining, arm["model"], cash, limit, arm["extra_cost_per_share"])
        counterfactuals.append({"model": arm["model"], "extra_cost_per_share": arm["extra_cost_per_share"],
                                "excluded_event": omit, "ending_cash": adjusted["ending_cash"],
                                "fill_count": adjusted["fills"]})
    return counterfactuals


def dollar_value(text):
    try:
        number = Decimal(text)
    except ArithmeticError as error:
        raise argparse.ArgumentTypeError("Use a positive dollar amount") from error
    if not number.is_finite() or number <= 0:
        raise argparse.ArgumentTypeError("Use a positive dollar amount")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trend-report", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, required=True)
    parser.add_argument("--delayed-quotes", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--starting-cash", type=dollar_value, default=Decimal(100))
    parser.add_argument("--max-stake", type=dollar_value, help="Maximum amount spent per event, including fees")
    args = parser.parse_args()
    trend = json.loads(args.trend_report.read_text())
    forecasts = trend["cohorts"][COHORT]["holdout"]
    corpus = json.loads(args.corpus.read_text())
    events = prepare(forecasts, corpus, read_quotes(args.quotes), read_quotes(args.delayed_quotes))
    if not events:
        raise ValueError("No forecasts for the selected holdout cohort")
    maximum = args.max_stake or args.starting_cash
    variants = run_arms(events, args.starting_cash, maximum)
    strict_events = strict_reference(events, corpus, trend["method"]["frozen_clock_and_burst_coefficients"],
                                     trend["method"]["growth_weight_fit"])
    latest = [item for item in events if item["decision"] >= events[-1]["decision"] - 30 * DAY]
    lower_limit = min(maximum, LOWER_CAP)
    result = {
        "cohort": COHORT, "first_decision_utc": iso(events[0]["decision"]),
        "last_decision_utc": iso(events[-1]["decision"]), "sample_events": len(events),
        "events_with_both_quote_snapshots": sum(item["covered"] for item in events),
        "events_with_complete_fresh_book_at_decision": sum(item["strict_book"] for item in events),
        "starting_cash_per_arm": args.starting_cash, "max_stake_per_event": maximum,
        "input_names": {"decision_quotes": args.quotes.name, "delayed_quotes": args.delayed_quotes.name,
                        "forecast": args.trend_report.name, "post_corpus": args.corpus.name},
        "method": (
            "These are simulated buys using a historical price-history probability anchor. Separate cash accounts per strategy. "
            "One YES leg per nonoverlapping event, original signal and limit, then five-second recheck. Spend up to available "
            "cash and the per-event limit using displayed ask-side depth, whole shares, and a five-share minimum. "
            "Credit the payout at the last archived market close or the end of the observation window, whichever is later. "
            "Historical fees are illustrative at 1% × price × (1−price) per share. The stress adds 1¢ to the entry test "
            "and to each filled share's cost. Drawdown uses settled equity. This replay models no live fills or intra-trade marks."
        ),
        "variants": variants,
        "sensitivity": {
            "lower_max_stake_per_event": {"max_stake": lower_limit,
                                          "variants": run_arms(events, args.starting_cash, lower_limit)},
            "latest_30_days": {"events": len(latest), "variants": run_arms(latest, args.starting_cash, maximum)},
            "replayed_without_each_arms_largest_winner": without_largest_win(events, variants, args.starting_cash, maximum),
            "strict_book_reference": {"events": len(strict_events),
                                      "variants": run_arms(strict_events, args.starting_cash, maximum)},
        },
    }
    convert = lambda value: float(value) if isinstance(value, Decimal) else value
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, default=convert, indent=2, allow_nan=False) + "\n")
    print(json.dumps([{key: value for key, value in arm.items() if key != "ledger"}
                      for arm in variants], default=convert, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
