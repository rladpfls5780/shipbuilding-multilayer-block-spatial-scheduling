#!/usr/bin/env python3
"""Shared definitions for EA (see protocol_EA.md).

EA reuses the E9 runtime, manifest, search wrapper, and checker wrapper without changing them.
This module loads the EA manifest, checks the E9 reference files, and points the shared
experiment helpers (experiment_common.py of the E2/E4 package) at the E9 manifest, exactly as
run_e9.py does.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
E9_DIR = PAPER / "STORM_E9_unified_depth_checking_20261001"
BASE_PACKAGE = PAPER / "STORM_E2_E4_experiment_package_v1_20260904"
DEFAULT_RUNTIME = Path(
    r"C:\Users\USER\Desktop\OGC 2026\scratch\fairness_D_v43_smoke_runtime"
    r"\instance_generator\bitpack_ablation_20260904"
)
DEFAULT_ACCURACY_GATE = (PAPER / "STORM_matched_cellwise_kernel_20260909" /
                         "targeted_candidate_accuracy.json")

MANIFEST_PATH = HERE / "ea_manifest.json"
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

sys.path.insert(0, str(BASE_PACKAGE))
import experiment_common as ec  # noqa: E402

E9_MANIFEST_PATH = E9_DIR / "e9_manifest.json"
E9_MANIFEST = json.loads(E9_MANIFEST_PATH.read_text(encoding="utf-8"))
ec.MANIFEST = E9_MANIFEST
ec.MANIFEST_PATH = E9_MANIFEST_PATH
ec.INSTANCES = tuple(E9_MANIFEST["instances"])

RUNS = MANIFEST["runs"]
ANALYSIS = MANIFEST["analysis"]
LABELS = tuple(E9_MANIFEST["instances"])            # the 40 extension instances, E9 order
INSTANCE_SHA = dict(E9_MANIFEST["instances"])
ARMS = tuple(RUNS["arms"])                          # K2_packed, Full_packed
ORDERS = tuple(tuple(row) for row in RUNS["orders"])
ARM_SPECS = {arm: E9_MANIFEST["main"]["arms"][arm] for arm in ARMS}
EXECUTION = E9_MANIFEST["execution_overrides"]
BUILD = E9_MANIFEST["expected_build"]
BUILD_FIELDS = ("engine_sha", "checker_sha", "solver_md5", "checker_md5")
NUMERIC_FIELDS = ("objective", "objective_internal", "total_s", "iterations",
                  "feasibility_queries", "feasibility_scan_s", "cpu_s",
                  "peak_rss_mb", "time_to_first_incumbent_s")

SUITE_MAIN = RUNS["suite"]
SUITE_SMOKE = RUNS["smoke_suite"]
SUITE_DRYRUN = "ea_dryrun"

for _order in ORDERS:
    if sorted(_order) != sorted(ARMS):
        raise SystemExit("order rows must be permutations of the arms")


def verify_e9_reference():
    """The E9 files that EA reuses must be byte-identical to those of the E9 run."""
    bad = []
    for name, digest in MANIFEST["e9_reference"]["files_sha256"].items():
        path = E9_DIR / name
        if not path.is_file() or ec.sha256(path) != digest:
            bad.append(name)
    if bad:
        raise SystemExit("E9 reference files missing or changed: " + ", ".join(bad))


def order(label, seed):
    return ORDERS[(LABELS.index(label) + seed - 1) % len(ORDERS)]


def sequence_index(label, seed):
    return (LABELS.index(label) + seed - 1) % len(ORDERS)


def representation_of(arm):
    return arm.split("_", 1)[0]


def design_cell(label):
    """Depth x overhang x utilization cell (eight cells of five instances), as in E9."""
    match = re.search(r"_d(4|6)_o([HM])_r(35|50)_s", label)
    if not match:
        raise ValueError("cannot identify design cell: " + label)
    return "d%s_o%s_r%s" % match.groups()


def depth_of(label):
    return design_cell(label)[:2]


def arm_config(fl, arm):
    spec = ARM_SPECS[arm]
    return {
        "solver_dir": fl.YR16,
        "transform": spec["transform"],
        "nest": bool(EXECUTION["nest"]),
        "res": int(EXECUTION["res"]),
        "overrides": dict(EXECUTION["overrides"]),
        "scan_backend": spec["scan_backend"],
    }


def results_dir(mode):
    return HERE / ("results_dryrun" if mode == "dryrun" else "results")


def suite_name(mode):
    return {"smoke": SUITE_SMOKE, "full": SUITE_MAIN, "dryrun": SUITE_DRYRUN}[mode]


def block_dir(mode):
    return results_dir(mode) / (suite_name(mode) + "_blocks")


def block_file(directory, label, seed):
    return Path(directory) / ("%s__seed%02d.json" % (label, seed))


def load_block_entries(directory):
    """{(label, seed): [entry, entry]} where entry = {"row": ..., "sidecar": ...}."""
    blocks = {}
    directory = Path(directory)
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, list) or len(value) != len(ARMS):
                raise SystemExit("invalid atomic block file: " + str(path))
            first = value[0].get("row", {})
            blocks[(first.get("label"), first.get("seed"))] = value
    return blocks


def write_json_atomic(path, value, indent=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as sink:
        json.dump(value, sink, ensure_ascii=False, indent=indent)
        sink.flush()
        os.fsync(sink.fileno())
    os.replace(tmp, path)
