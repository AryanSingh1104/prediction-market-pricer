"""Point-in-time posting growth used by the six-hour Musk research forecast."""

import math

from backtest import DAY, price_count_distribution, range_probability
from edge_model import direction, tilt
from validate_tweets import normalize


WINDOW = 7 * DAY
PSEUDOCOUNT = 5
LOG_GROWTH_LIMIT = math.log(2)


def growth_inputs(archive, cutoff):
    recent = archive.count(cutoff - WINDOW, cutoff, imported_by=cutoff)
    previous = archive.count(cutoff - 2 * WINDOW, cutoff - WINDOW, imported_by=cutoff)
    change = math.log((recent + PSEUDOCOUNT) / (previous + PSEUDOCOUNT))
    return {"last_7d_posts": recent, "prior_7d_posts": previous, "log_growth_7d": change,
            "log_growth_7d_clipped": min(LOG_GROWTH_LIMIT, max(-LOG_GROWTH_LIMIT, change))}


def bucket_probabilities(distribution, markets, observed):
    return normalize([range_probability(distribution, observed, row["low"], row["high"]) for row in markets])


def growth_evidence(archive, cutoff, pace, mean_remaining, markets, observed):
    features = growth_inputs(archive, cutoff)
    change = features["log_growth_7d_clipped"]
    pace_ladder = bucket_probabilities(pace, markets, observed)
    if not change:
        return [0.] * len(pace_ladder), features
    variance = math.fsum(weight * (count - mean_remaining) ** 2 for count, weight in enumerate(pace))
    dispersion = mean_remaining ** 2 / max(.001, variance - mean_remaining)
    shifted = price_count_distribution(mean_remaining * math.exp(change), dispersion)
    return direction(pace_ladder, bucket_probabilities(shifted, markets, observed)), features


def growth_forecast(archive, cutoff, pace, mean_remaining, markets, observed, clock_probs, growth_weight):
    evidence, features = growth_evidence(archive, cutoff, pace, mean_remaining, markets, observed)
    return tilt(clock_probs, evidence, growth_weight), features
