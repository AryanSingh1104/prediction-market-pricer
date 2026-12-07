"""Same-clock remaining counts and a bounded correction to the market ladder."""

import math
import random
from datetime import datetime
from statistics import mean

from backtest import clock_shift, iso, price_count_distribution, weighted_mean
from validate_tweets import normalize

SPLIT = datetime.fromisoformat("2026-10-01T00:00:00+00:00").timestamp()
MIN_PRICE = 1e-4
LOG_CAP = math.log(4)
TRAINING_PENALTY = 0.10
MAX_WEIGHT = 0.5
TEMPERATURES = (0.8, 0.9, 1, 1.1, 1.25)
PACE_LOOKBACK_HOURS = 12
PACE_ELASTICITY = 0.35
BLOCK_LENGTH = 4


def pace_predictions(archive, history_start, start, end, at):
    """Estimate same-clock activity and nudge it toward recent observed pace."""
    historical_recent, historical_remaining, weights = [], [], []
    historical_short = []
    for week in range(1, 17):
        past_start, past_at, past_end = (clock_shift(point, week) for point in (start, at, end))
        if min(past_start, past_at - PACE_LOOKBACK_HOURS * 3600) < history_start:
            break
        if past_end > at:
            continue
        historical_recent.append(archive.count(
            past_at - PACE_LOOKBACK_HOURS * 3600, past_at, imported_by=past_at,
        ))
        historical_short.append(archive.count(past_at - 2 * 3600, past_at, imported_by=past_at))
        late = archive.count(past_start, past_at, imported_by=at, after_import=past_at)
        historical_remaining.append(archive.count(past_at, past_end, imported_by=at) + late)
        weights.append(2 ** (-week / 4))
    if len(weights) < 6:
        raise ValueError("Insufficient comparable clock history")

    base = weighted_mean(historical_remaining, weights)
    variance = weighted_mean([(value - base) ** 2 for value in historical_remaining], weights)
    dispersion = max(2, base ** 2 / max(1e-3, variance - base))
    typical_recent = weighted_mean(historical_recent, weights)
    recent = archive.count(at - PACE_LOOKBACK_HOURS * 3600, at, imported_by=at)
    change = min(3, max(0.33, (recent + 5) / (typical_recent + 5)))
    paced = max(1, base * change ** PACE_ELASTICITY)
    short = archive.count(at - 2 * 3600, at, imported_by=at)
    expected_share = (weighted_mean(historical_short, weights) + 1) / (typical_recent + 6)
    innovation = math.log((short + 1) / (recent * expected_share + 1))
    pace_ratio = math.exp(min(math.log(3), max(-math.log(3), innovation)))
    metrics = {"last_2h_posts": short, "last_12h_posts": recent,
               "clock_adjusted_expected_2h_posts": recent * expected_share,
               "log_burst_surprise": innovation, "pace_mean_remaining": paced,
               "unshrunk_burst_mean_remaining": paced * pace_ratio}
    return price_count_distribution(paced, dispersion), price_count_distribution(paced * pace_ratio, dispersion), metrics


def market_preparation(markets, prices, observed):
    return normalize([
        max(MIN_PRICE, price) if contract["high"] is None or contract["high"] >= observed else 0
        for contract, price in zip(markets, prices)
    ])


def direction(prices, domain):
    """Cap the effect of large model/market disagreements and vanishing tails."""
    return [
        min(LOG_CAP, max(-LOG_CAP, math.log(max(MIN_PRICE, independent) / market))) if market else 0
        for market, independent in zip(prices, domain)
    ]


def tilt(prices, evidence, weight):
    if weight == 0:
        return prices
    return normalize([price * math.exp(weight * shift) for price, shift in zip(prices, evidence)])


def fit_weight(examples):
    observations = [(row.market, direction(row.market, row.pace), row.winner) for row in examples]

    def derivative(weight):
        scores = []
        for market, evidence, winner in observations:
            adjusted = tilt(market, evidence, weight)
            scores.append(math.fsum(p * shift for p, shift in zip(adjusted, evidence)) - evidence[winner])
        return mean(scores) + TRAINING_PENALTY * weight

    if derivative(0) >= 0:
        return 0.0
    if derivative(MAX_WEIGHT) <= 0:
        return MAX_WEIGHT
    low, high = 0.0, MAX_WEIGHT
    for _ in range(40):
        mid = (low + high) / 2
        if derivative(mid) < 0:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def calibrated(market, power):
    return normalize([p ** power for p in market])


def block_interval(values):
    if len(values) < 8:
        return None
    rng = random.Random(4806)
    draws = []
    for _ in range(4000):
        resample = []
        while len(resample) < len(values):
            i = rng.randrange(len(values))
            resample.extend(values[(i + j) % len(values)] for j in range(BLOCK_LENGTH))
        draws.append(mean(resample[:len(values)]))
    draws.sort()
    return [draws[100], draws[3899]]


def chronological_slices(rows, values):
    groups = []
    for offset in range(3):
        low, high = len(values) * offset // 3, len(values) * (offset + 1) // 3
        if low < high:
            groups.append({
                "events": high - low, "first_start": iso(rows[low].start), "last_end": iso(rows[high - 1].end),
                "mean_log_loss_delta": mean(values[low:high]),
            })
    return groups
