#!/usr/bin/env python3
"""Recompute the archived Flat (E) comparison summaries from seed-level results."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

import numpy as np
from scipy.stats import beta, binomtest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "raw_runs/flat_projection/analysis/seed_effects.csv"


def read_rows() -> list[dict[str, str]]:
    with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def summarize(values: list[float], *, inferential: bool) -> dict[str, object]:
    positive = sum(value > 1e-6 for value in values)
    negative = sum(value < -1e-6 for value in values)
    tied = len(values) - positive - negative
    result: dict[str, object] = {
        "n_instances": len(values),
        "median": float(median(values)),
        "q1": float(np.quantile(values, 0.25)),
        "q3": float(np.quantile(values, 0.75)),
        "positive": positive,
        "tie": tied,
        "negative": negative,
    }
    if inferential:
        non_ties = positive + negative
        result["non_ties"] = non_ties
        result["exact_sign_test_p"] = float(binomtest(positive, non_ties, 0.5).pvalue)
        result["clopper_pearson_95_low"] = float(beta.ppf(0.025, positive, negative + 1))
        result["clopper_pearson_95_high"] = float(beta.ppf(0.975, positive + 1, negative))
    return result


def build() -> dict[str, object]:
    rows = read_rows()
    if len(rows) != 96:
        raise RuntimeError(f"expected 96 seed rows, got {len(rows)}")
    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[(row["budget"], row["instance_id"])].append(row)
    if len(grouped) != 32 or any(len(items) != 3 for items in grouped.values()):
        raise RuntimeError("expected three paired seeds for each of 16 instances and two budgets")

    summaries = {}
    for budget in ("4T", "T"):
        for contrast, column in (("A_vs_E", "g_AE"), ("B_vs_E", "g_BE")):
            instance_values = [
                float(median(float(row[column]) for row in grouped[(budget, instance)]))
                for instance in sorted({key[1] for key in grouped if key[0] == budget})
            ]
            summaries[f"{contrast}_{budget}"] = summarize(
                instance_values,
                inferential=(contrast == "A_vs_E" and budget == "4T"),
            )
    return {"schema": "flat-analysis-public-v1", "source_rows": len(rows), "summaries": summaries}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = build()
    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())