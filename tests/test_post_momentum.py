import json
import math
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sources" / "tweets"))

from backtest import DAY, PostArchive, price_count_distribution
from paper_post_signal import database, evaluate_snapshot, freeze, settle_log
from post_trend_bankroll import simulate
from post_trend_live import best_ask_size
from trend_features import growth_forecast, growth_inputs


def book(ask, bid=.20, size=1000):
    return {"bid": bid, "ask": ask, "size": size, "age": 1, "depth_age": 1}


class MomentumTest(unittest.TestCase):
    def test_growth_uses_import_cutoff_and_limits_large_ratios(self):
        cutoff = 100 * DAY
        posts = [(cutoff - hour, cutoff - hour) for hour in range(1, 21)]
        posts.extend([(cutoff - 1, cutoff + 1), (cutoff - 8 * DAY, cutoff - 1)])
        value = growth_inputs(PostArchive(posts), cutoff)
        self.assertEqual(value["last_7d_posts"], 20)
        self.assertEqual(value["prior_7d_posts"], 1)
        self.assertAlmostEqual(value["log_growth_7d_clipped"], math.log(2))

    def test_zero_growth_weight_preserves_clock(self):
        cutoff = 100 * DAY
        archive = PostArchive([(cutoff - 10, cutoff - 9)])
        markets = [{"low": 0, "high": 9}, {"low": 10, "high": None}]
        baseline = [.7, .3]
        upgraded, _ = growth_forecast(archive, cutoff, price_count_distribution(5, 3), 5, markets, 0,
                                      baseline, 0)
        self.assertEqual(upgraded, baseline)

    def test_capture_adds_growth_scenarios_without_replacing_baseline(self):
        at = 100 * DAY
        events = [{"condition_id": "a", "low": 0, "high": 2}, {"condition_id": "b", "low": 3, "high": None}]
        window = {"start": at - DAY, "end": at + DAY, "decision": at, "markets": events}
        archive = PostArchive([(at - DAY + 2, at - DAY + 3)])
        posts = (at - 1, at - DAY, {"id": (at - DAY + 2, at - DAY + 3, at - 1)})
        quotes = (at - 1, [book(.41, .39), book(.61, .59)])
        with (patch("paper_post_signal.price_signals", return_value=([.6, .4], [.6, .4], {"pace_mean_remaining": 4})),
              patch("paper_post_signal.pace_predictions", return_value=(price_count_distribution(4, 3), [], {}))):
            score = evaluate_snapshot(window, archive, 0, {"clock": .2, "burst": 0, "growth": -.06},
                                      posts, quotes, {"a": .01, "b": .01})
        self.assertIn("clock_tilt", score["probabilities"])
        self.assertIn("growth_tilt", score["probabilities"])
        self.assertIn("growth_tilt_1c", score["scenarios"])
        self.assertAlmostEqual(sum(score["probabilities"]["growth_tilt"]), 1)

    def test_summary_can_read_old_and_new_ledger_rows(self):
        with database(Path(":memory:")) as db:
            for i, extra in enumerate(({}, {"growth_tilt": .4})):
                slug = f"market-{i}"
                freeze(db, {"slug": slug, "start": i * DAY, "end": (i + 1) * DAY}, {"forecast": {"status": "scored"}})
                score = {name: [.2, loss, 1] for name, loss in {"market": .8, "clock_tilt": .6, **extra}.items()}
                with db:
                    db.execute("UPDATE paper SET settlement_json=? WHERE slug=?", (json.dumps({"score": score, "pnl": {}}), slug))
            report = settle_log(db)
        self.assertEqual(report["forecast_metrics"]["clock_tilt"]["events"], 2)
        self.assertEqual(report["forecast_metrics"]["growth_tilt"]["events"], 1)
        self.assertEqual(report["forecast_metrics"]["growth_tilt"]["mean_log_loss_delta_vs_market"], -.4)

    def test_bankroll_reserves_cash_until_all_brackets_close(self):
        markets = [{"condition_id": "a", "label": "A", "closed": 300, "yes": 1},
                   {"condition_id": "b", "label": "B", "closed": 400, "yes": 0}]
        forecast = {"settled_bracket": "A", "forecast_probabilities": {"market": [.45, .55], "clock_tilt": [.60, .40]}}
        units = [book(.50), book(.60)]
        sample = {"market": {"slug": "first", "end": 180, "markets": markets}, "forecast": forecast,
                  "decision": 150, "covered": True, "initial": units, "delayed": units}
        second = {**sample, "decision": 210, "market": {**sample["market"], "slug": "second", "end": 250}}
        report = simulate([sample, second], "clock_tilt", Decimal(100), Decimal(100), Decimal(0))
        self.assertEqual(report["fills"], 1)
        self.assertEqual(report["ledger"][1]["status"], "insufficient_available_cash")
        self.assertEqual(report["ledger"][0]["shares"], 199)

    def test_current_order_estimate_honors_depth_and_fees(self):
        q = best_ask_size("kalshi", .5, 19.9, {"multiplier": 1}, 100., 5)
        self.assertEqual(q["contracts"], 19)
        self.assertEqual(q["fee_dollars"], .3325)
        tiny = best_ask_size("polymarket", .4, 4, (.01, 1), 100., 5)
        self.assertIsNone(tiny)


if __name__ == "__main__":
    unittest.main()
