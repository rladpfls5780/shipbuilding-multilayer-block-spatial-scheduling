"""Create the fixed CORE240 revision tables and figures from verified results.

The script refuses to analyze incomplete or unverified main runs.  The primary
unit is an instance: three paired seed effects are reduced to one median before
the across-instance sign test and summaries are computed.
"""

from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import statistics
import sys

import campaign_config as campaign

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from scipy.stats import binomtest  # noqa: E402


ROOT = Path(__file__).resolve().parent
RUN_ROOT = ROOT / "runs" / "TIME_QUALITY_20261116"
FREEZE = RUN_ROOT / "freeze_manifest.json"
VERIFY_SUMMARY = RUN_ROOT / "verification" / "main_independent_summary.json"
VERIFY_DIR = RUN_ROOT / "verification" / "main"
MAIN_STATE = RUN_ROOT / "main_controller_state.json"
SPEED_ROOT = RUN_ROOT / "speed"
SPEED_SUMMARY = SPEED_ROOT / "speed_summary.json"
SPEED_INSTANCE = SPEED_ROOT / "speed_by_instance.csv"
ANALYSIS = RUN_ROOT / "analysis"
TABLES = RUN_ROOT / "tables"
FIGURES = RUN_ROOT / "figures"
TOL = 1e-6
CHECKPOINTS = ("0.5T", "T", "2T", "4T")


def digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def canonical_hash(value: object) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise RuntimeError(f"refusing to write an empty table: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def q(values: list[float], percentile: float) -> float:
    if not values:
        raise ValueError("a quantile requires observations")
    return float(np.percentile(np.asarray(values, dtype=float), percentile, method="linear"))


def symmetric_gain(baseline: float, proposed: float) -> float:
    """Positive means the proposed (second) value is lower and therefore better."""

    if abs(baseline - proposed) <= TOL:
        return 0.0
    denominator = abs(baseline) + abs(proposed)
    return 0.0 if denominator == 0.0 else 200.0 * (baseline - proposed) / denominator


def direction(value: float) -> int:
    # symmetric_gain already applies the inherited objective-scale tolerance.
    if value == 0.0:
        return 0
    return 1 if value > 0 else -1


def instance_summary(values: list[float]) -> dict:
    return {
        "n_instances": len(values),
        "median": statistics.median(values),
        "q1": q(values, 25),
        "q3": q(values, 75),
        "positive": sum(direction(value) > 0 for value in values),
        "tie": sum(direction(value) == 0 for value in values),
        "negative": sum(direction(value) < 0 for value in values),
    }


def primary_inference(values: list[float]) -> dict:
    summary = instance_summary(values)
    wins = summary["positive"]
    non_ties = wins + summary["negative"]
    if non_ties == 0:
        low = high = None
    else:
        interval = binomtest(wins, non_ties, 0.5).proportion_ci(0.95, method="exact")
        low, high = float(interval.low), float(interval.high)
    p_value = float(binomtest(wins, non_ties, 0.5).pvalue) if non_ties >= 6 else None
    return {
        **summary,
        "non_ties": non_ties,
        "exact_sign_test_p": p_value,
        "full_win_fraction_among_non_ties": wins / non_ties if non_ties else None,
        "clopper_pearson_95_low": low,
        "clopper_pearson_95_high": high,
    }


def validate_frozen_analysis() -> dict:
    freeze = read_json(FREEZE)
    payload = dict(freeze)
    expected = payload.pop("payload_sha256")
    if canonical_hash(payload) != expected or freeze.get("status") != "FROZEN_BEFORE_MAIN":
        raise RuntimeError("invalid CORE240 freeze manifest")
    if freeze.get("campaign_id") != campaign.CAMPAIGN_ID:
        raise RuntimeError("freeze belongs to a different campaign")
    relative = Path(__file__).relative_to(ROOT).as_posix()
    if freeze.get("auxiliary_scripts", {}).get(relative) != digest(Path(__file__)):
        raise RuntimeError("analysis script is absent from, or differs from, the freeze manifest")
    return freeze


def load_verified() -> tuple[list[dict], dict[str, dict]]:
    summary = read_json(VERIFY_SUMMARY)
    if (summary.get("status") != "PASS"
            or summary.get("campaign_id") != campaign.CAMPAIGN_ID
            or int(summary.get("verified", 0)) != campaign.CORE_ROWS):
        raise RuntimeError("independent verification is not complete PASS (240/240)")
    if digest(MAIN_STATE) != summary["main_state_sha256"]:
        raise RuntimeError("verified main state changed")
    state = read_json(MAIN_STATE)
    if state.get("state") != "MAIN_PASS" or len(state.get("results", [])) != campaign.CORE_ROWS:
        raise RuntimeError("main controller is not complete PASS")
    details = {}
    for path in VERIFY_DIR.glob("*.json"):
        row = read_json(path)
        payload = dict(row)
        expected = payload.pop("payload_sha256")
        if row.get("status") != "PASS" or canonical_hash(payload) != expected:
            raise RuntimeError(f"invalid independent verification record: {path}")
        details[row["run_id"]] = row
    if len(details) != campaign.CORE_ROWS:
        raise RuntimeError(f"expected {campaign.CORE_ROWS} verification records, found {len(details)}")
    run_records = []
    for result in state["results"]:
        attempt = Path(result["attempt"])
        request = read_json(attempt / "request.json")
        run = read_json(attempt / "run.json")
        run_id = request["run_id"]
        if run_id not in details or digest(attempt / "run.json") != details[run_id]["run_sha256"]:
            raise RuntimeError(f"unverified or changed adopted run: {run_id}")
        run_records.append({"request": request, "run": run, "verified": details[run_id]})
    return run_records, details


def indexed(records: list[dict]) -> dict[tuple[str, int, str, str], dict]:
    result = {}
    for item in records:
        request = item["request"]
        key = (
            request["instance_id"],
            int(request["search_seed"]),
            request["budget_label"],
            request["cell"],
        )
        if key in result:
            raise RuntimeError(f"duplicate adopted run: {key}")
        result[key] = item
    if len(result) != campaign.CORE_ROWS:
        raise RuntimeError("the adopted CORE240 index is not 240 unique rows")
    return result


def objective(item: dict) -> float:
    return float(item["verified"]["objective"]["total"])


def build_effects(records: list[dict]) -> tuple[list[dict], list[dict], dict]:
    lookup = indexed(records)
    instances = sorted({key[0] for key in lookup})
    seeds = sorted({key[1] for key in lookup})
    if len(instances) != campaign.INSTANCE_COUNT or seeds != list(campaign.MAIN_SEARCH_SEEDS):
        raise RuntimeError("CORE240 instance/seed set differs from the frozen 16 x 3 design")
    seed_rows = []
    instance_rows = []
    for instance in instances:
        per_instance = []
        for seed in seeds:
            a4 = lookup[(instance, seed, "4T", "A")]
            b4 = lookup[(instance, seed, "4T", "B")]
            c4 = lookup[(instance, seed, "4T", "C")]
            at = lookup[(instance, seed, "T", "A")]
            bt = lookup[(instance, seed, "T", "B")]
            row = {
                "instance_id": instance,
                "search_seed": seed,
                "g_ab_4t": symmetric_gain(objective(b4), objective(a4)),
                "g_ab_t": symmetric_gain(objective(bt), objective(at)),
                "g_ac_4t": symmetric_gain(objective(c4), objective(a4)),
                "delta_g_ab_4t_minus_t": symmetric_gain(objective(b4), objective(a4))
                - symmetric_gain(objective(bt), objective(at)),
                "z_a_4t": objective(a4),
                "z_b_4t": objective(b4),
                "z_c_4t": objective(c4),
                "z_a_t": objective(at),
                "z_b_t": objective(bt),
            }
            for component in ("tardiness", "imbalance", "preference_loss"):
                a_value = float(a4["verified"]["objective"][component])
                b_value = float(b4["verified"]["objective"][component])
                c_value = float(c4["verified"]["objective"][component])
                row[f"a_4t_{component}"] = a_value
                row[f"b_4t_{component}"] = b_value
                row[f"c_4t_{component}"] = c_value
                row[f"g_ab_4t_{component}"] = symmetric_gain(b_value, a_value)
            seed_rows.append(row)
            per_instance.append(row)
        instance_rows.append(
            {
                "instance_id": instance,
                "paired_seeds": len(per_instance),
                "median_g_ab_4t": statistics.median(row["g_ab_4t"] for row in per_instance),
                "median_g_ab_t": statistics.median(row["g_ab_t"] for row in per_instance),
                "median_g_ac_4t": statistics.median(row["g_ac_4t"] for row in per_instance),
                "median_delta_g_ab_4t_minus_t": statistics.median(
                    row["delta_g_ab_4t_minus_t"] for row in per_instance
                ),
                "median_z_a_4t": statistics.median(row["z_a_4t"] for row in per_instance),
                "median_z_b_4t": statistics.median(row["z_b_4t"] for row in per_instance),
                "median_z_c_4t": statistics.median(row["z_c_4t"] for row in per_instance),
                **{
                    f"median_a_4t_{component}": statistics.median(
                        row[f"a_4t_{component}"] for row in per_instance
                    )
                    for component in ("tardiness", "imbalance", "preference_loss")
                },
                **{
                    f"median_b_4t_{component}": statistics.median(
                        row[f"b_4t_{component}"] for row in per_instance
                    )
                    for component in ("tardiness", "imbalance", "preference_loss")
                },
                **{
                    f"median_g_ab_4t_{component}": statistics.median(
                        row[f"g_ab_4t_{component}"] for row in per_instance
                    )
                    for component in ("tardiness", "imbalance", "preference_loss")
                },
            }
        )
    summaries = {
        "primary_ab_4t": primary_inference([row["median_g_ab_4t"] for row in instance_rows]),
        "descriptive_ab_t": instance_summary([row["median_g_ab_t"] for row in instance_rows]),
        "descriptive_ac_4t": instance_summary([row["median_g_ac_4t"] for row in instance_rows]),
        "descriptive_delta_time": instance_summary(
            [row["median_delta_g_ab_4t_minus_t"] for row in instance_rows]
        ),
        "primary_components": {
            component: {
                **instance_summary(
                    [row[f"median_g_ab_4t_{component}"] for row in instance_rows]
                ),
                "median_a_raw": statistics.median(
                    row[f"median_a_4t_{component}"] for row in instance_rows
                ),
                "median_b_raw": statistics.median(
                    row[f"median_b_4t_{component}"] for row in instance_rows
                ),
            }
            for component in ("tardiness", "imbalance", "preference_loss")
        },
    }
    return seed_rows, instance_rows, summaries


def build_curve(records: list[dict]) -> tuple[list[dict], list[dict]]:
    lookup = indexed(records)
    instances = sorted({key[0] for key in lookup})
    seeds = sorted({key[1] for key in lookup})
    seed_rows = []
    for instance in instances:
        for seed in seeds:
            pair = {
                cell: lookup[(instance, seed, "4T", cell)]["verified"] for cell in ("A", "B")
            }
            for checkpoint in CHECKPOINTS:
                za = float(pair["A"]["checkpoints"][checkpoint]["total"])
                zb = float(pair["B"]["checkpoints"][checkpoint]["total"])
                initial_a = float(pair["A"]["checkpoints"]["0.5T"]["total"])
                initial_b = float(pair["B"]["checkpoints"]["0.5T"]["total"])
                # The true initial values are read from each adopted run's history below.
                item_a = lookup[(instance, seed, "4T", "A")]
                item_b = lookup[(instance, seed, "4T", "B")]
                initial_a = float(item_a["run"]["best_so_far_history"][0]["total"])
                initial_b = float(item_b["run"]["best_so_far_history"][0]["total"])
                if abs(initial_a - initial_b) > TOL:
                    raise RuntimeError(f"paired A/B runs do not share an initial value: {instance} {seed}")
                seed_rows.append(
                    {
                        "instance_id": instance,
                        "search_seed": seed,
                        "checkpoint": checkpoint,
                        "time_over_t": {"0.5T": 0.5, "T": 1.0, "2T": 2.0, "4T": 4.0}[checkpoint],
                        "a_initial_reduction_pct": 0.0
                        if initial_a == 0
                        else 100.0 * (initial_a - za) / initial_a,
                        "b_initial_reduction_pct": 0.0
                        if initial_b == 0
                        else 100.0 * (initial_b - zb) / initial_b,
                        "g_ab": symmetric_gain(zb, za),
                    }
                )
    aggregate = []
    for checkpoint in CHECKPOINTS:
        instance_values = []
        for instance in instances:
            subset = [
                row for row in seed_rows if row["instance_id"] == instance and row["checkpoint"] == checkpoint
            ]
            instance_values.append(
                {
                    "a": statistics.median(row["a_initial_reduction_pct"] for row in subset),
                    "b": statistics.median(row["b_initial_reduction_pct"] for row in subset),
                    "g": statistics.median(row["g_ab"] for row in subset),
                }
            )
        aggregate.append(
            {
                "checkpoint": checkpoint,
                "time_over_t": {"0.5T": 0.5, "T": 1.0, "2T": 2.0, "4T": 4.0}[checkpoint],
                "median_a_initial_reduction_pct": statistics.median(row["a"] for row in instance_values),
                "q1_a_initial_reduction_pct": q([row["a"] for row in instance_values], 25),
                "q3_a_initial_reduction_pct": q([row["a"] for row in instance_values], 75),
                "median_b_initial_reduction_pct": statistics.median(row["b"] for row in instance_values),
                "q1_b_initial_reduction_pct": q([row["b"] for row in instance_values], 25),
                "q3_b_initial_reduction_pct": q([row["b"] for row in instance_values], 75),
                "median_g_ab": statistics.median(row["g"] for row in instance_values),
                "q1_g_ab": q([row["g"] for row in instance_values], 25),
                "q3_g_ab": q([row["g"] for row in instance_values], 75),
            }
        )
    return seed_rows, aggregate


def build_instance_table(records: list[dict]) -> list[dict]:
    requests = {item["request"]["instance_id"]: item["request"] for item in records}
    rows = []
    for instance, request in sorted(requests.items(), key=lambda pair: (pair[1]["block_count"], pair[0])):
        data = read_json(ROOT / request["instance_path"])
        layer_counts = []
        for block in data["blocks"]:
            orientations = {len(shape["layers"]) for shape in block["shape"]}
            if len(orientations) != 1:
                raise RuntimeError(f"orientation-dependent layer count: {instance}")
            layer_counts.append(orientations.pop())
        weights = data["weights"]
        rows.append(
            {
                "instance_id": instance,
                "blocks": len(data["blocks"]),
                "blocks_with_3plus_layers": sum(value >= 3 for value in layer_counts),
                "max_layers": max(layer_counts),
                "w1": weights["w1"],
                "w2": weights["w2"],
                "w3": weights["w3"],
                "T_s": int(request["time_limit_s"]) // (4 if request["budget_label"] == "4T" else 1),
                "4T_s": (int(request["time_limit_s"]) // (4 if request["budget_label"] == "4T" else 1)) * 4,
            }
        )
    return rows


def build_search_table(records: list[dict]) -> list[dict]:
    rows = []
    for cell, budget in (("A", "T"), ("B", "T"), ("A", "4T"), ("B", "4T"), ("C", "4T")):
        subset = [
            item for item in records if item["request"]["cell"] == cell and item["request"]["budget_label"] == budget
        ]
        layer_generated = []
        layer_selected = []
        rollbacks = []
        rebuilds = []
        for item in subset:
            diagnostics = item["run"]["search_diagnostics"]
            layer_generated.append(int(diagnostics.get("candidate_streams", {}).get("layer_cross_band", 0)))
            layer_selected.append(int(diagnostics.get("selected_streams", {}).get("layer_cross_band", 0)))
            tx = item["run"]["mechanism_snapshot"].get("transaction_counters", {})
            rollbacks.append(int(tx.get("rollback_count", 0)))
            rebuilds.append(int(tx.get("full_rebuild_count", 0)))
        rows.append(
            {
                "cell": cell,
                "budget": budget,
                "valid_runs": len(subset),
                "median_completed_iterations": statistics.median(
                    int(item["run"]["counters"]["completed_iterations"]) for item in subset
                ),
                "median_feasibility_checks": statistics.median(
                    int(item["run"]["counters"]["feasibility_checks"]) for item in subset
                ),
                "median_candidate_pools": statistics.median(
                    int(item["run"]["counters"]["candidate_pools"]) for item in subset
                ),
                "median_layer_candidates_generated": statistics.median(layer_generated),
                "median_layer_candidates_selected": statistics.median(layer_selected),
                "median_rollbacks": statistics.median(rollbacks),
                "max_full_rebuilds": max(rebuilds),
            }
        )
    return rows


def load_speed_table(freeze: dict) -> list[dict]:
    summary = read_json(SPEED_SUMMARY)
    payload = dict(summary)
    expected = payload.pop("payload_sha256", None)
    if summary.get("status") != "PASS" or int(summary.get("trace_count", 0)) != 32:
        raise RuntimeError("speed replay is not complete PASS (32 traces)")
    if expected is None or canonical_hash(payload) != expected:
        raise RuntimeError("speed replay summary payload hash is invalid")
    if digest(SPEED_INSTANCE) != summary["instance_csv_sha256"]:
        raise RuntimeError("speed instance table changed after speed analysis")
    if summary["quality_source_bundle_sha256"] != freeze["source_bundle_sha256"]:
        raise RuntimeError("speed replay used a different quality source")
    with SPEED_INSTANCE.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 32 or any(int(row["valid_pairs"]) != 5 for row in rows):
        raise RuntimeError("speed table is incomplete")
    return rows


def markdown_table(path: Path, headers: list[str], rows: list[list[object]], note: str) -> None:
    text = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    text.extend("| " + " | ".join(str(value) for value in row) + " |" for row in rows)
    text.extend(["", note, ""])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("\n".join(text), encoding="utf-8")
    os.replace(temporary, path)


def make_figures(instance_effects: list[dict], curve: list[dict]) -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    ordered = sorted(instance_effects, key=lambda row: row["median_g_ab_4t"])
    colors = ["#b54a4a" if row["median_g_ab_4t"] < -TOL else "#4b78a8" if row["median_g_ab_4t"] > TOL else "#888888" for row in ordered]
    fig, ax = plt.subplots(figsize=(8.4, 4.8))
    ax.barh(range(len(ordered)), [row["median_g_ab_4t"] for row in ordered], color=colors)
    ax.set_yticks(range(len(ordered)), [row["instance_id"] for row in ordered], fontsize=8)
    ax.axvline(0, color="black", linewidth=0.8)
    ax.set_xlabel("Symmetric Full gain at 4T (%) — positive favors Full")
    ax.set_title("Paired Full–Merge effect by instance (median of three seeds)")
    fig.tight_layout()
    fig.savefig(FIGURES / "full_merge_effect_4T.png", dpi=220)
    fig.savefig(FIGURES / "full_merge_effect_4T.pdf")
    plt.close(fig)

    x = [row["time_over_t"] for row in curve]
    fig, (left, right) = plt.subplots(1, 2, figsize=(10.2, 4.2))
    for prefix, label, color in (("a", "Full + M2", "#2b6cb0"), ("b", "Merge + M2", "#dd6b20")):
        med = [row[f"median_{prefix}_initial_reduction_pct"] for row in curve]
        low = [row[f"q1_{prefix}_initial_reduction_pct"] for row in curve]
        high = [row[f"q3_{prefix}_initial_reduction_pct"] for row in curve]
        left.plot(x, med, marker="o", label=label, color=color)
        left.fill_between(x, low, high, color=color, alpha=0.16)
    left.set_xlabel("Elapsed time / T")
    left.set_ylabel("Reduction from common initial objective (%)")
    left.set_title("Best-so-far quality")
    left.legend(frameon=False)
    med = [row["median_g_ab"] for row in curve]
    low = [row["q1_g_ab"] for row in curve]
    high = [row["q3_g_ab"] for row in curve]
    right.plot(x, med, marker="o", color="#2f855a")
    right.fill_between(x, low, high, color="#2f855a", alpha=0.16)
    right.axhline(0, color="black", linewidth=0.8)
    right.set_xlabel("Elapsed time / T")
    right.set_ylabel("Symmetric Full gain (%)")
    right.set_title("Paired representation effect")
    fig.suptitle("4T-run histories; medians across equally weighted instances")
    fig.tight_layout()
    fig.savefig(FIGURES / "time_quality_curve.png", dpi=220)
    fig.savefig(FIGURES / "time_quality_curve.pdf")
    plt.close(fig)


def analyze() -> int:
    freeze = validate_frozen_analysis()
    records, _ = load_verified()
    speed = load_speed_table(freeze)
    seed_effects, instance_effects, summaries = build_effects(records)
    curve_seed, curve = build_curve(records)
    instances = build_instance_table(records)
    search = build_search_table(records)
    write_csv(ANALYSIS / "paired_seed_effects.csv", seed_effects)
    write_csv(ANALYSIS / "instance_effects.csv", instance_effects)
    write_csv(ANALYSIS / "time_quality_seed.csv", curve_seed)
    write_csv(ANALYSIS / "time_quality_aggregate.csv", curve)
    write_csv(TABLES / "instance_characteristics.csv", instances)
    write_csv(TABLES / "search_volume.csv", search)
    write_csv(TABLES / "speed_by_instance.csv", speed)
    atomic_json(ANALYSIS / "quality_summary.json", summaries)

    primary = summaries["primary_ab_4t"]
    markdown_table(
        TABLES / "quality_summary.md",
        ["Comparison", "Median (%)", "IQR (%)", "Positive/Tie/Negative", "Exact p"],
        [
            [
                "Full–Merge, 4T (primary)",
                f"{primary['median']:.3f}",
                f"[{primary['q1']:.3f}, {primary['q3']:.3f}]",
                f"{primary['positive']}/{primary['tie']}/{primary['negative']}",
                "NA" if primary["exact_sign_test_p"] is None else f"{primary['exact_sign_test_p']:.4g}",
            ],
            *[
                [
                    label,
                    f"{summaries[key]['median']:.3f}",
                    f"[{summaries[key]['q1']:.3f}, {summaries[key]['q3']:.3f}]",
                    f"{summaries[key]['positive']}/{summaries[key]['tie']}/{summaries[key]['negative']}",
                    "—",
                ]
                for key, label in (
                    ("descriptive_ab_t", "Full–Merge, T (descriptive)"),
                    ("descriptive_ac_4t", "M2 gain within Full, 4T (descriptive)"),
                    ("descriptive_delta_time", "Full effect: 4T minus T (descriptive)"),
                )
            ],
        ],
        "Positive favors Full in A–B rows and M2 in A–C. Seed effects are reduced to an instance median; the 16 instances then receive equal weight. Only the fixed primary 4T A–B row is tested. This is a post-observation rollback-repair revision, not a new preregistration.",
    )
    components = summaries["primary_components"]
    markdown_table(
        TABLES / "quality_components.md",
        ["Unweighted component", "Full median", "Merge median", "Symmetric Full gain, median [IQR] (%)"],
        [
            [
                component.replace("_", " ").title(),
                f"{components[component]['median_a_raw']:.3f}",
                f"{components[component]['median_b_raw']:.3f}",
                f"{components[component]['median']:.3f} [{components[component]['q1']:.3f}, {components[component]['q3']:.3f}]",
            ]
            for component in ("tardiness", "imbalance", "preference_loss")
        ],
        "Raw components and gains are first reduced across three paired seeds within each instance and then summarized across 16 equally weighted instances. Lower raw values are better; positive gain favors Full.",
    )
    markdown_table(
        TABLES / "instance_characteristics.md",
        ["Instance", "Blocks", "Blocks with ≥3 layers", "Max layers", "w1/w2/w3", "T / 4T (s)"],
        [
            [row["instance_id"], row["blocks"], row["blocks_with_3plus_layers"], row["max_layers"], f"{row['w1']}/{row['w2']}/{row['w3']}", f"{row['T_s']} / {row['4T_s']}"]
            for row in instances
        ],
        "All 16 frozen instances have an audited Full–Merge representation difference. Time budgets and weights are inherited unchanged; this revised three-seed campaign was fixed after observing partial results from the original version.",
    )
    speed_groups = []
    for representation in ("full", "merge"):
        values = [float(row["median_total_speed_ratio"]) for row in speed if row["representation"] == representation]
        qps = [float(row["median_qps_ratio"]) for row in speed if row["representation"] == representation]
        speed_groups.append(
            [
                representation.title(),
                len(values),
                f"{statistics.median(values):.3f} [{q(values, 25):.3f}, {q(values, 75):.3f}]",
                f"{statistics.median(qps):.3f} [{q(qps, 25):.3f}, {q(qps, 75):.3f}]",
            ]
        )
    markdown_table(
        TABLES / "checker_cost.md",
        ["Representation", "Traces", "Reference/M2 total-time ratio, median [IQR]", "M2/Reference QPS ratio, median [IQR]"],
        speed_groups,
        "Each instance trace contains the same accepted and rejected operations for both checkers. Ratios are paired within five fresh-process repeats and then summarized by instance; values above one favor M2.",
    )
    make_figures(instance_effects, curve)
    outputs = sorted(
        [path for path in [*ANALYSIS.glob("*"), *TABLES.glob("*"), *FIGURES.glob("*")]
         if path.name != "analysis_manifest.json"],
        key=lambda path: path.as_posix(),
    )
    manifest = {
        "schema": "core400-analysis-manifest-v1",
        "status": "PASS",
        "campaign_id": campaign.CAMPAIGN_ID,
        "provenance": campaign.PROVENANCE,
        "verified_runs": campaign.CORE_ROWS,
        "instances": campaign.INSTANCE_COUNT,
        "paired_seeds_per_instance": len(campaign.MAIN_SEARCH_SEEDS),
        "primary_comparison": "A versus B at 4T",
        "analysis_script_sha256": digest(Path(__file__)),
        "freeze_manifest_sha256": digest(FREEZE),
        "independent_verification_summary_sha256": digest(VERIFY_SUMMARY),
        "speed_summary_sha256": digest(SPEED_SUMMARY),
        "outputs": {path.relative_to(ROOT).as_posix(): digest(path) for path in outputs},
    }
    manifest["payload_sha256"] = canonical_hash(manifest)
    atomic_json(ANALYSIS / "analysis_manifest.json", manifest)
    print(json.dumps({"status": "PASS", "outputs": len(outputs), "primary": primary}, indent=2))
    return 0


def self_test() -> int:
    assert symmetric_gain(90.0, 80.0) > 0
    assert symmetric_gain(80.0, 90.0) < 0
    assert symmetric_gain(1.0, 1.0 + 0.5e-6) == 0.0
    summary = primary_inference([1.0] * 8 + [-1.0] * 2 + [0.0] * 6)
    assert summary["positive"] == 8 and summary["negative"] == 2 and summary["tie"] == 6
    assert summary["non_ties"] == 10 and summary["exact_sign_test_p"] is not None
    assert instance_summary([1.0, 2.0, 3.0])["median"] == 2.0
    print(json.dumps({"status": "PASS", "tests": 7}, indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("analyze", "self-test"))
    args = parser.parse_args(argv)
    return self_test() if args.command == "self-test" else analyze()


if __name__ == "__main__":
    raise SystemExit(main())
