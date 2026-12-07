"""Price binary event contracts from a distribution in settlement units."""

import argparse
import json
from decimal import Decimal, ROUND_CEILING
from math import isclose, isfinite
from pathlib import Path


def inside_interval(value, bounds):
    lower, upper = bounds
    return (lower is None or lower <= value) and (upper is None or value <= upper)


def price_contracts(masses, contracts, payout=1.0, discount_factor=1.0):
    """Map mutually exclusive settlement values to inclusive contract ranges."""
    if not masses or any(
        not value.is_finite() or not isfinite(mass) or mass < 0
        for value, mass in masses.items()
    ):
        raise ValueError("Provide finite settlement values and nonnegative masses")
    total = sum(masses.values())
    if not isclose(total, 1.0, abs_tol=1e-8, rel_tol=0):
        raise ValueError("Settlement probability masses must sum to 1")
    if not isfinite(payout) or payout <= 0 or not 0 < discount_factor <= 1:
        raise ValueError("Invalid payout or discount factor")

    result = {}
    for name, (lower, upper) in contracts.items():
        if any(bound is not None and not bound.is_finite() for bound in (lower, upper)):
            raise ValueError(f"{name}: bounds must be finite or null")
        if lower is not None and upper is not None and lower > upper:
            raise ValueError(f"{name}: lower exceeds upper")
        probability = sum(mass for value, mass in masses.items() if inside_interval(
            value, (lower, upper)
        )) / total
        result[name] = {
            "p_yes": probability,
            "fair_yes_usd": payout * discount_factor * probability,
            "fair_no_usd": payout * discount_factor * (1 - probability),
        }
    return result


def project_to_simplex(values):
    ordered = sorted(values, reverse=True)
    total = 0.0
    offset = 0.0
    for count, value in enumerate(ordered, 1):
        total += value
        candidate = (total - 1) / count
        if value <= candidate:
            break
        offset = candidate
    return [max(0, value - offset) for value in values]


def quote_adjusted_distribution(masses, contracts, quotes, anchor=1.0):
    """Fit a coherent distribution anchored to fundamentals and quoted price bands."""
    price_contracts(masses, contracts)
    if not isfinite(anchor) or anchor <= 0:
        raise ValueError("The anchor must be positive")
    support = list(masses)
    ranges = []
    for contract, (bid, ask) in quotes.items():
        if not 0 <= bid <= ask <= 1:
            raise ValueError(f"{contract}: invalid quote band")
        indices = [i for i, value in enumerate(support) if inside_interval(value, contracts[contract])]
        ranges.append((indices, bid, ask))
    if not ranges:
        return masses.copy()

    prior = list(masses.values())
    fitted = prior
    # Sum of squared indicator norms bounds the curvature of the quote loss.
    step = 1 / (anchor + sum(len(indices) for indices, _, _ in ranges))
    for _ in range(20_000):
        gradient = [anchor * (current - base) for base, current in zip(prior, fitted)]
        for indices, bid, ask in ranges:
            probability = sum(fitted[i] for i in indices)
            displacement = probability - min(ask, max(bid, probability))
            for i in indices:
                gradient[i] += displacement
        updated = project_to_simplex([p - step * g for p, g in zip(fitted, gradient)])
        if max(abs(a - b) for a, b in zip(fitted, updated)) < 1e-10:
            return dict(zip(support, updated))
        fitted = updated
    raise ArithmeticError("Quote projection did not converge")


def rounded_taker_fee(price, quantity=1, rate="0.07", increment="0.01"):
    """Round the illustrative p(1-p) order fee up to the specified increment."""
    price, rate, increment = (Decimal(str(x)) for x in (price, rate, increment))
    if quantity <= 0 or not 0 <= price <= 1 or rate < 0 or increment <= 0:
        raise ValueError("Invalid fee inputs")
    fee = quantity * rate * price * (1 - price)
    return float((fee / increment).to_integral_value(rounding=ROUND_CEILING) * increment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("distribution", type=Path)
    args = parser.parse_args()
    config = json.loads(args.distribution.read_text(), parse_float=Decimal)
    masses = {}
    for value, mass in config["masses"]:
        number = Decimal(value)
        if number in masses:
            raise ValueError(f"Duplicate settlement value {value}")
        masses[number] = float(mass)
    contracts = {
        name: tuple(Decimal(x) if x is not None else None for x in bounds)
        for name, bounds in config["contracts"].items()
    }
    if config.get("quotes"):
        quotes = {name: tuple(map(float, bounds)) for name, bounds in config["quotes"].items()}
        masses = quote_adjusted_distribution(masses, contracts, quotes, float(config.get("anchor", 1)))
    print(json.dumps(price_contracts(
        masses, contracts, float(config.get("payout", 1)), float(config.get("discount_factor", 1))
    ), indent=2))


if __name__ == "__main__":
    main()
