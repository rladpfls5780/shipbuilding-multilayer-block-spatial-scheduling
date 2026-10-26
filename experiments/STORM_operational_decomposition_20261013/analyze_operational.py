"""Post hoc operational decomposition of existing E9/EB bit-packed runs.

No solver is executed. Raw files are read only. A paired reduction is K2 - Full.
For every metric, take the median of paired-seed reductions within each instance,
then the median of those instance values within the reported population.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics as st
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parent
PAPER = OUT.parents[2]
ROOT = PAPER.parent
E9 = PAPER / "STORM_E9_unified_depth_checking_20261001"
EB = PAPER / "STORM_EB_broad_complete_config_20261007"
E9_SUITE = "e9_main_depth_x_scan_strict180"
EB_SUITE = "eb_broad_complete_strict180"
ARMS = ("K2_packed", "Full_packed")
SOURCES = {}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    path = Path(path)
    SOURCES[str(path)] = sha(path)
    return json.loads(path.read_text(encoding="utf-8"))


def canonical_sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def read_rows(folder, suite):
    completion = read_json(folder / "results" / (suite + "_completion.json"))
    path = folder / "results" / (suite + ".jsonl")
    assert completion["complete"] is True
    assert sha(path) == completion["output_sha256"], str(path)
    SOURCES[str(path)] = sha(path)
    rows = [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]
    assert len(rows) == completion.get("rows", completion.get("runs"))
    by = {}
    for row in rows:
        key = row["label"], row["arm"], row["seed"]
        assert key not in by, key
        by[key] = row
    return rows, by, completion


def check_weighted(row, instance):
    weights = instance["weights"]
    expected = sum(weights.get("w" + str(k), 1) * row["obj" + str(k)] for k in (1, 2, 3))
    assert math.isclose(expected, row["objective"], rel_tol=1e-12, abs_tol=1e-6)


def schedule_metrics(solution, instance):
    entries, exits = {}, {}
    for day_str, operations in solution["operations"].items():
        day = int(day_str)
        for operation in operations:
            bid = operation["block_id"]
            if operation["type"] == "ENTRY":
                assert bid not in entries
                entries[bid] = (day, operation["bay_id"])
            elif operation["type"] == "EXIT":
                assert bid not in exits
                exits[bid] = day
            else:
                raise AssertionError(operation["type"])
    n = len(instance["blocks"])
    assert set(entries) == set(exits) == set(range(n))
    tardiness = []
    loads = [0] * len(instance["bays"])
    preference = 0
    for i, block in enumerate(instance["blocks"]):
        entry, bay = entries[i]
        assert exits[i] - entry == block["processing_time"]
        tardiness.append(max(0, exits[i] - block["due_date"]))
        loads[bay] += block["workload"]
        preference += max(block["bay_preferences"]) - block["bay_preferences"][bay]
    areas = [b["width"] * b["height"] for b in instance["bays"]]
    avg_area = sum(areas) / len(areas)
    normalized = [(avg_area / area) * load for area, load in zip(areas, loads)]
    imbalance = math.floor(max(abs(a-b) for a in normalized for b in normalized))
    return {"obj1": sum(tardiness), "obj2": imbalance, "obj3": preference,
            "tardy_blocks": sum(t > 0 for t in tardiness)}


def metric_values(row, n):
    result = {"z1_days": row["obj1"], "z2_workload_units": row["obj2"],
              "z3_preference_units": row["obj3"], "tardiness_days_per_block": row["obj1"] / n}
    if "tardy_blocks" in row:
        result["tardy_blocks"] = row["tardy_blocks"]
        result["tardy_block_percent"] = 100 * row["tardy_blocks"] / n
    return result


def summarize_population(per, population, labels):
    result = {"population": population, "n_instances": len(labels), "metrics": {}}
    metric_names = list(per[labels[0]]["metrics"])
    for metric in metric_names:
        vals = [per[l]["metrics"][metric]["reduction"] for l in labels]
        result["metrics"][metric] = {
            "reduction_median": st.median(vals),
            "instance_reductions_min": min(vals),
            "instance_reductions_max": max(vals),
            "positive_zero_negative": [sum(v > 0 for v in vals), sum(v == 0 for v in vals), sum(v < 0 for v in vals)],
            "K2_median": st.median(per[l]["metrics"][metric]["K2"] for l in labels),
            "Full_median": st.median(per[l]["metrics"][metric]["Full"] for l in labels),
        }
    result["n_blocks_range"] = [min(per[l]["n_blocks"] for l in labels), max(per[l]["n_blocks"] for l in labels)]
    result["valid_paired_seeds_per_instance_range"] = [min(per[l]["n_pairs"] for l in labels), max(per[l]["n_pairs"] for l in labels)]
    return result


def analyze(suite, by, metadata, seeds):
    per = {}
    pair_rows = []
    for label, meta in metadata.items():
        n = meta["n_blocks"]
        vals = defaultdict(list)
        k2_vals, full_vals = defaultdict(list), defaultdict(list)
        for seed in seeds:
            k2, full = (by[(label, arm, seed)] for arm in ARMS)
            if not all(r.get("ok") is True and r.get("feasible") is True for r in (k2, full)):
                continue
            km, fm = metric_values(k2, n), metric_values(full, n)
            for metric in km:
                delta = km[metric] - fm[metric]
                if metric == "tardiness_days_per_block":
                    delta = (k2["obj1"] - full["obj1"]) / n
                elif metric == "tardy_block_percent":
                    delta = 100 * (k2["tardy_blocks"] - full["tardy_blocks"]) / n
                vals[metric].append(delta)
                k2_vals[metric].append(km[metric])
                full_vals[metric].append(fm[metric])
                pair_rows.append({"suite": suite, "instance": label, "seed": seed, "metric": metric,
                                  "K2": km[metric], "Full": fm[metric], "reduction": delta})
        assert len(vals["z1_days"]) == len(seeds), label
        per[label] = {"n_blocks": n, "set": meta["set"], "geometry": meta["geometry"],
                      "n_pairs": len(vals["z1_days"]), "metrics": {
                          m: {"reduction": st.median(v), "K2": st.median(k2_vals[m]), "Full": st.median(full_vals[m])}
                          for m, v in vals.items()}}
    groups = {"all": list(metadata)}
    for category in ("set", "geometry"):
        for value in sorted({m[category] for m in metadata.values()}):
            groups[category + "=" + value] = [l for l, m in metadata.items() if m[category] == value]
    if suite == "EB":
        groups["OGC_changed"] = [l for l, m in metadata.items() if m["set"] == "OGC" and m["geometry"] == "changed"]
    else:
        groups["four_layers"] = [l for l in metadata if "_d4_" in l]
        groups["six_layers"] = [l for l in metadata if "_d6_" in l]
    summary = [summarize_population(per, group, labels) for group, labels in groups.items()]
    return {"populations": summary, "per_instance": per}, pair_rows


def main():
    e9m = read_json(E9 / "e9_manifest.json")
    ebm = read_json(EB / "eb_manifest.json")
    e9rows, e9by, e9completion = read_rows(E9, E9_SUITE)
    ebrows, ebby, ebcompletion = read_rows(EB, EB_SUITE)
    e9meta = {}
    for label, digest in e9m["instances"].items():
        path = ROOT / "scratch/fairness_D_v43_smoke_runtime/instance_generator/benchmark/klevel_ext" / (label + ".json")
        instance = read_json(path)
        assert SOURCES[str(path)] == digest
        e9meta[label] = {"n_blocks": len(instance["blocks"]), "set": "extension", "geometry": "changed"}
        for arm in ARMS:
            for seed in range(1, e9m["main"]["seeds"] + 1):
                row = e9by[(label, arm, seed)]
                assert row["instance_sha"] == digest
                check_weighted(row, instance)
    assert {m["n_blocks"] for m in e9meta.values()} == {150}
    ebmeta = {item["label"]: item for item in ebm["instances"]}
    checked_schedules = 0
    for label, meta in ebmeta.items():
        path = EB / meta["file"]
        instance = read_json(path)
        assert SOURCES[str(path)] == meta["sha256"]
        assert len(instance["blocks"]) == meta["n_blocks"]
        for seed in range(1, ebm["runs"]["seeds"] + 1):
            block_path = EB / "results" / (EB_SUITE + "_blocks") / f"{label}__seed{seed:02}.json"
            entries = read_json(block_path)
            assert SOURCES[str(block_path)] == ebcompletion["block_sha256"][block_path.name]
            for entry in entries:
                row = entry["row"]
                if row["arm"] not in ARMS:
                    continue
                key = label, row["arm"], seed
                assert row == ebby[key]
                assert row["instance_sha"] == meta["sha256"]
                assert row["solution_sha256"] == canonical_sha(entry["solution"])
                calc = schedule_metrics(entry["solution"], instance)
                for component in ("obj1", "obj2", "obj3"):
                    assert math.isclose(calc[component], row[component], abs_tol=1e-6), (key, component)
                check_weighted(row, instance)
                ebby[key]["tardy_blocks"] = calc["tardy_blocks"]
                checked_schedules += 1
    e9, p9 = analyze("E9", e9by, e9meta, range(1, 21))
    eb, pb = analyze("EB", ebby, ebmeta, range(1, 11))
    assert e9["populations"][0]["metrics"]["z1_days"]["reduction_median"] == 54.25
    result = {
        "analysis_type": "post hoc descriptive operational decomposition; no new optimization experiments",
        "contrast": "K2_packed minus Full_packed; positive reductions favor Full",
        "aggregation": "median across paired seeds within each instance, then median across instances; no subtraction of separately aggregated medians",
        "budget": "strict 180 seconds in the existing complete-configuration runs",
        "units": {"z1_days": "sum of block tardiness (days); not project completion-time reduction",
                  "z2_workload_units": "area-normalized bay-workload imbalance in original objective units (floor as in official scorer)",
                  "z3_preference_units": "bay-preference loss in original score units",
                  "tardiness_days_per_block": "total block tardiness divided by total block count (including on-time blocks)",
                  "tardy_blocks": "number of blocks whose actual exit day exceeds due date",
                  "tardy_block_percent": "100 times tardy-block count / total block count; differences are percentage points"},
        "E9": e9, "EB": eb,
        "validation": {"E9_raw_rows": len(e9rows), "EB_raw_rows": len(ebrows),
                       "EB_schedules_recomputed_and_matched": checked_schedules,
                       "E9_schedule_counts_available": False,
                       "E9_total_tardiness_reduction_days": 54.25,
                       "E9_per_block_reduction_days": 54.25 / 150,
                       "raw_output_and_EB_block_sha256_matched": True,
                       "instance_and_retained_solution_sha256_matched": True,
                       "weighted_objective_matches_all_selected_rows": True},
        "sources_sha256": SOURCES,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "operational_metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, rows in (("paired_metrics.csv", p9 + pb),):
        with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    summary_rows = []
    for suite_name, suite_result in (("E9", e9), ("EB", eb)):
        for pop in suite_result["populations"]:
            for metric, res in pop["metrics"].items():
                summary_rows.append({"suite": suite_name, "population": pop["population"], "n_instances": pop["n_instances"],
                                     "metric": metric, "reduction_median": res["reduction_median"],
                                     "K2_median": res["K2_median"], "Full_median": res["Full_median"],
                                     "positive": res["positive_zero_negative"][0], "zero": res["positive_zero_negative"][1],
                                     "negative": res["positive_zero_negative"][2]})
    with (OUT / "summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0]))
        w.writeheader()
        w.writerows(summary_rows)
    print(json.dumps({"validation": result["validation"], "summary_path": str(OUT / "summary.csv")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
