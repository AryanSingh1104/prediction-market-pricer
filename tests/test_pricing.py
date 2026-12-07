"""Regression tests for temporal alignment, payout coherence, and market scoring."""

import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sources" / "tweets"))
sys.path.insert(0, str(ROOT / "sources" / "macro"))

from price import price_contracts, quote_adjusted_distribution
from paper_snapshots import replay
from score_snapshot import score
from threshold_audit import monotone_decreasing
from validate_tweets import as_power, market_distribution, ranked_probability_score


class PricingTests(unittest.TestCase):
    def test_quote_fit_prices_a_complete_partition(self):
        prior = {Decimal(80): 0.30, Decimal(81): 0.70}
        contracts = {"under_81": (None, Decimal(80)), "at_least_81": (Decimal(81), None)}
        fitted = quote_adjusted_distribution(prior, contracts, {"under_81": (0.48, 0.52)})
        prices = price_contracts(fitted, contracts)
        self.assertGreater(prices["under_81"]["p_yes"], 0.30)
        self.assertAlmostEqual(prices["under_81"]["p_yes"] + prices["at_least_81"]["p_yes"], 1)

    def test_only_impossible_unquoted_rungs_can_be_zeroed(self):
        rows = [
            {"high": 99, "price_history": {}, "opened": 0, "closed": 4000},
            {"high": 199, "price_history": {"6": [2999, 0.43]}, "opened": 0, "closed": 4000},
            {"high": None, "price_history": {"6": [2980, 0.50]}, "opened": 0, "closed": 4000},
        ]
        self.assertIsNone(market_distribution(rows, 6, 3000, 80))
        self.assertAlmostEqual(sum(market_distribution(rows, 6, 3000, 100)), 1)

    def test_future_quote_fails_instead_of_leaking(self):
        rows = [{"high": None, "price_history": {"6": [3001, 0.67]},
                 "opened": 0, "closed": 4000, "condition_id": "test-market"}]
        with self.assertRaisesRegex(ValueError, "invalid historical"):
            market_distribution(rows, 6, 3000, 100)

    def test_power_transform_keeps_support_and_order(self):
        transformed = as_power([0.0, 0.3, 0.7], 1.5)
        self.assertEqual(transformed[0], 0)
        self.assertGreater(transformed[2], 0.7)
        self.assertAlmostEqual(sum(transformed), 1)

    def test_ranked_score_penalizes_a_distant_miss_more(self):
        self.assertLess(ranked_probability_score([0, 1, 0], 0),
                        ranked_probability_score([0, 0, 1], 0))

    def test_threshold_projection_pools_an_inverted_pair(self):
        result = monotone_decreasing([0.8, 0.2, 0.4, 0.1], [1, 1, 3, 1])
        for value, expected in zip(result, (0.8, 0.35, 0.35, 0.1)):
            self.assertAlmostEqual(value, expected)

    def test_snapshot_pending_and_settled(self):
        event = {
            "slug": "week", "start_utc": "2026-12-01T17:00:00Z",
            "end_utc": "2026-12-08T17:00:00Z", "count_as_of_utc": "2026-12-07T21:00:00Z",
            "markets": [
                {"condition_id": "a", "label": "0-99", "probability_model": 0.25},
                {"condition_id": "b", "label": "100+", "probability_model": 0.75},
            ],
        }
        market = {"slug": "week", "endDate": event["end_utc"], "startTime": event["start_utc"],
                  "closed": False}
        self.assertEqual(score(event, market)["status"], "pending")
        params = {"outcomes": '["Yes","No"]', "resolutionStatus": "resolved"}
        market.update({"closed": True, "markets": [
            {**params, "conditionId": "a", "outcomePrices": '["0","1"]'},
            {**params, "conditionId": "b", "outcomePrices": '["1","0"]'},
        ]})
        report = score(event, market)
        self.assertEqual(report["winning_range"], "100+")
        self.assertAlmostEqual(report["scores"]["model"]["brier"], 0.125)
        self.assertNotIn("market", report["scores"])

    def test_no_quote_means_paper_exit_is_unmarked(self):
        event = {
            "slug": "weekly", "forecast": True, "official_count_matches_as_of_replay": True,
            "markets": [{
                "label": "100+", "condition_id": "a", "probability_blend": 0.7,
                "accepting_orders": True,
                "quote": {"yes_ask": 0.5, "yes_ask_size": 20, "book_age_seconds": 1},
            }],
        }
        start = {"snapshot_started_utc": "2026-12-01T17:00:00Z",
                 "snapshot_completed_utc": "2026-12-01T17:00:01Z", "events": [event]}
        exit_snapshot = {"snapshot_started_utc": "2026-12-01T18:00:00Z", "events": []}
        report = replay(start, exit_snapshot)
        self.assertEqual(report["entry_signals"], 1)
        self.assertEqual(report["unmarked_exits"], 1)
        self.assertIsNone(report["paper_positions"][0]["quoted_round_trip_per_share"])


if __name__ == "__main__":
    unittest.main()
