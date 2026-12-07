"""Render a compact comparison of the matched probability forecasts."""

import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator


def label(row):
    plain = {
        "nyc_central_park_daily_high": "NYC daily high",
        "jobless_claims": "Initial jobless claims",
        "gasoline": "Regular gasoline",
        "diesel": "Retail diesel",
        "musk_weekly_posts": "Musk post count",
    }[row["family"]]
    lead = row["horizon"].split()[0] if row["family"] == "musk_weekly_posts" else ""
    venue = {"kalshi": "Kalshi", "polymarket": "Polymarket"}[row["venue"]]
    return f"{plain}  ·  {venue}" + (f"  ·  {lead}" if lead else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metrics", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = [row for row in json.loads(args.metrics.read_text()) if row["market"]]
    order = ["nyc_central_park_daily_high", "jobless_claims", "gasoline", "diesel", "musk_weekly_posts"]
    rows.sort(key=lambda r: (order.index(r["family"]), r["venue"], -int(
        r["horizon"].split("h ")[0]
    ) if r["family"] == "musk_weekly_posts" else 0))

    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 11, "text.color": "#1c2939",
        "axes.labelcolor": "#1c2939", "xtick.color": "#536476", "ytick.color": "#1c2939",
        "savefig.facecolor": "white",
    })
    fig, axis = plt.subplots(figsize=(12, 5.7))
    fig.subplots_adjust(left=0.36, right=0.89, top=0.79, bottom=0.19)
    fig.text(0.055, 0.94, "Exchange prices are the benchmark to beat", fontsize=20, weight="bold")
    fig.text(0.055, 0.885, "Matched Brier scores by venue and contract family · lower is better", color="#536476")
    for index, row in enumerate(rows):
        if index % 2 == 0:
            axis.axhspan(index - 0.43, index + 0.43, color="#f4f7fa", zorder=0)
    fields = [
        ("market", "Market price", "#224766", "o", -0.21),
        ("domain_model_on_matched", "Domain model", "#c95d39", "^", 0),
        ("fixed_25_percent_on_matched", "75% market / 25% model", "#158878", "s", 0.21),
    ]
    for field, legend, color, marker, shift in fields:
        axis.scatter([row[field]["brier"] for row in rows], [i + shift for i in range(len(rows))],
                     s=47, c=color, marker=marker, label=legend, zorder=4)
    axis.set_yticks(range(len(rows)), [label(row) for row in rows])
    maximum = max(row["domain_model_on_matched"]["brier"] for row in rows)
    axis.set_xlim(0, maximum * 1.10)
    axis.set_ylim(len(rows) - 0.5, -0.5)
    axis.xaxis.set_major_locator(MultipleLocator(0.05))
    axis.grid(axis="x", color="#dae1ea", zorder=1)
    axis.tick_params(axis="both", length=0, pad=8)
    for spine in axis.spines.values():
        spine.set_visible(False)
    for i, row in enumerate(rows):
        axis.text(1.015, i, str(row["market"]["events"]), va="center", transform=axis.get_yaxis_transform())
    axis.text(1.015, -0.7, "Events", transform=axis.get_yaxis_transform(), fontsize=9, color="#536476")
    handles, labels = axis.get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower left", bbox_to_anchor=(0.049, 0.055), ncol=3, frameon=False)
    fig.savefig(args.output, dpi=170, bbox_inches="tight", pad_inches=0.22)


if __name__ == "__main__":
    main()
