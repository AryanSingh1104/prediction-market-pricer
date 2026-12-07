import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sources" / "tweets"))

from backtest import PostArchive
from kalshi_post_transfer import candle_quote, rule_window, strike_range
from paper_post_signal import (
    check_at_delay, database, evaluate_snapshot, freeze, normalized_live_book, prior,
    write_recheck,
)
from post_signal import choose, fee, nonoverlapping, predictions, recheck, weekly_metrics


def quote(ask=.40, bid=.36, size=7, age=1, depth=1):
    return {"bid": bid, "ask": ask, "size": size, "age": age, "depth_age": depth}


class PostSignalTest(unittest.TestCase):
    def setUp(self):
        self.brackets = [{"condition_id": "first", "low": 0, "high": 19},
                         {"condition_id": "second", "low": 20, "high": None}]
        self.event = {"slug": "two-day", "start": 100, "end": 300, "decision": 200,
                      "markets": self.brackets}

    def test_no_burst_keeps_baseline_and_scores_are_distributions(self):
        market, pace, burst = [.4, .6], [.5, .5], [.7, .3]
        vanilla = predictions(market, pace, burst, .2, 0)
        extended = predictions(market, pace, burst, .2, .18)
        self.assertEqual(vanilla["clock_tilt"], vanilla["burst_tilt"])
        self.assertGreater(extended["burst_tilt"][0], extended["clock_tilt"][0])
        for values in extended.values():
            self.assertAlmostEqual(math.fsum(values), 1)

    def test_only_executable_fresh_ask_passes(self):
        market, model = [.40, .60], [.45, .55]
        fees = {"first": [.01, 1], "second": [.01, 1]}
        entry = choose(self.brackets, market, model, [quote(), quote(.6)], fees, 0)
        self.assertEqual(entry["condition_id"], "first")
        self.assertAlmostEqual(entry["expected_profit_at_limit"], .0476)
        self.assertIsNone(choose(self.brackets, market, model, [quote(), quote(.6)], {}, 0))
        self.assertIsNone(choose(self.brackets, market, model, [quote(depth=121), quote(.6)], fees, 0))
        self.assertIsNone(choose(self.brackets, market, model, [quote(bid=.45), quote(.6)], fees, 0))
        self.assertIsNone(recheck(entry, [quote(.41), None]))
        self.assertIsNone(recheck(entry, [quote(.39, size=4), None]))
        self.assertEqual(recheck(entry, [quote(.39), None]), .39)
        self.assertAlmostEqual(fee(.4, (.02, 2)), .001152)

    def test_incomplete_book_only_allows_zero_for_impossible_brackets(self):
        self.assertIsNone(normalized_live_book(self.brackets, [None, quote(.7)], 1))
        self.assertIsNone(normalized_live_book(self.brackets, [quote(bid=0), quote(.7)], 1))
        self.assertEqual(normalized_live_book(self.brackets, [None, quote(.7)], 21), [0, 1])

    @patch("paper_post_signal.price_signals", return_value=([.6, .4], [.7, .3], {}))
    def test_snapshot_uses_local_receipt_and_rejects_after_cutoff_book(self, price):
        archive = PostArchive([(105, 106), (155, 156)])
        seen = {"present": [155, 156, 189], "arrives_after_cutoff": [160, 161, 201]}
        observation = (199, 150, seen)
        book = (198, [quote(), quote(.6, .59)])
        params = {"clock": .2, "burst": .18}
        result = evaluate_snapshot(self.event, archive, 1, params, observation, book, {"first": [.01, 1]})
        self.assertEqual(result["status"], "scored")
        self.assertEqual(result["observed"], 2)
        self.assertEqual(price.call_args.args[-1], 2)
        self.assertEqual(
            evaluate_snapshot(self.event, archive, 1, params, observation, (201, book[1]), {})["status"],
            "missed_or_stale_decision_inputs",
        )

    def test_delay_starts_at_five_seconds_and_expires(self):
        now = [200]

        def sleep(seconds):
            now[0] += seconds

        def capture(markets):
            self.assertEqual(now[0], 205)
            return 206, [quote(.39), None]

        cases = {"clock_tilt_0c": {"entry": {"index": 0, "limit": .4}}}
        delay = check_at_delay(self.event, cases, lambda: now[0], sleep, capture)
        self.assertEqual(delay["paper_asks"], {"clock_tilt_0c": .39})
        missed = check_at_delay(self.event, cases, lambda: now[0], sleep, lambda m: (209, []))
        self.assertEqual(missed["status"], "missed_recheck")

    def test_ledger_is_immutable_and_prevents_overlapping_windows(self):
        with tempfile.TemporaryDirectory() as root:
            with database(Path(root) / "paper.sqlite3") as db:
                self.assertTrue(freeze(db, self.event, {"run": 1}))
                self.assertFalse(freeze(db, self.event, {"run": 2}))
                self.assertFalse(freeze(db, {**self.event, "slug": "overlap", "start": 299}, {"run": 3}))
                self.assertTrue(freeze(db, {**self.event, "slug": "next", "start": 300, "end": 500}, {}))
                write_recheck(db, self.event["slug"], {"recheck": 1})
                write_recheck(db, self.event["slug"], {"recheck": 2})
                self.assertEqual(prior(db, self.event["slug"]), ('{"run": 1}', '{"recheck": 1}'))

    def test_weekly_sharpe_includes_idle_weeks_and_is_undefined_without_variation(self):
        week = 7 * 86400
        rows = [(0, .3), (10, .2), (2 * week, -.25)]
        result = weekly_metrics(rows)
        self.assertEqual(result["weeks"], 3)
        self.assertAlmostEqual(result["total_pnl"], .25)
        self.assertAlmostEqual(result["weekly_pnl"]["1970-01-05"], 0)
        self.assertAlmostEqual(result["pnl_without_biggest_winner"], -.05)
        self.assertIsNone(weekly_metrics([(0, 0), (week, 0)])["weekly_sharpe"])

    def test_earliest_finishing_nonoverlapping_market_is_selected(self):
        events = [self.event, {"slug": "early", "start": 110, "end": 250},
                  {"slug": "next", "start": 250, "end": 350}]
        self.assertEqual([x["slug"] for x in nonoverlapping(events)], ["early", "next"])

    def test_kalshi_observation_clock_strict_strikes_and_candle_no_lookahead(self):
        start, end = rule_window(
            "The observation period begins at 12:00:00 AM ET on Nov 1, 2026 and ends at "
            "11:59:59 PM ET on Nov 1, 2026. The settlement source is Roll Call."
        )
        self.assertEqual(end - start, 25 * 3600)
        self.assertEqual(strike_range({"strike_type": "greater", "floor_strike": 240}), (241, None))
        candle = lambda ts: {"end_period_ts": ts, "yes_bid": {"close_dollars": ".10"},
                             "yes_ask": {"close_dollars": ".14"}}
        self.assertEqual(candle_quote([candle(201), candle(199), candle(197)], 200, 100), [199, .1, .14])
        self.assertIsNone(candle_quote([candle(101)], 200, 102))


if __name__ == "__main__":
    unittest.main()
