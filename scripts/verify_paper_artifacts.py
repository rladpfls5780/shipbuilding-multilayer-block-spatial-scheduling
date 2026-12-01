#!/usr/bin/env python3
"""Rebuild every manuscript data file and report whether it matches the archive."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "tables"
EXPECTED_FILES = {
    "table3_selected_instances.csv",
    "table5_equivalence_and_cost_summary.csv",
    "table6_quality_contrasts.csv",
    "tableA1_exact_two_block_comparisons.csv",
    "tableC1_search_settings.json",
    "tableC2_recheck_under_merging.csv",
    "tableC3_checking_cost_by_instance.csv",
    "tableC4_full_vs_merge_endtoend.csv",
    "tableC5_objectives_by_instance.csv",
    "tableC6_bay_width_sensitivity.csv",
    "tableC7_exploratory_D_contrasts.csv",
    "fig6_certified_case_FP15.json",
    "fig7_AB_AC_instance_effects.csv",
}


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def rows(name: str) -> list[dict[str, str]]:
    with (TABLES / name).open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def close(value: object, expected: float, tolerance: float = 1e-9) -> None:
    if not math.isclose(float(value), expected, rel_tol=0.0, abs_tol=tolerance):
        raise AssertionError(f"expected {expected}, observed {value}")


def load_builder():
    path = ROOT / "scripts/build_paper_tables.py"
    spec = importlib.util.spec_from_file_location("build_paper_tables", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load table builder")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_settings_hashes() -> None:
    manifest = ROOT / "settings" / "HASHES.sha256"
    checked = 0
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, rel = line.split(maxsplit=1)
        target = ROOT / rel
        if digest(target) != expected:
            raise AssertionError(f"settings hash mismatch: {rel}")
        checked += 1
    if checked != 3:
        raise AssertionError(f"expected three settings hashes, checked {checked}")


def verify_values() -> None:
    table5 = {(row["measure"], row["comparison"]): row for row in rows("table5_equivalence_and_cost_summary.csv")}
    assert int(table5[("decision_mismatches", "accelerated vs full-state reconstruction")]["median"]) == 0
    close(table5[("checking_speedup", "Full")]["median"], 23.29681804289727)
    close(table5[("checking_speedup", "Merge")]["median"], 12.867246611709536)
    close(table5[("Full/Merge checking cost", "full-state reconstruction")]["median"], 1.8293843639305494)
    close(table5[("Full/Merge checking cost", "accelerated")]["median"], 1.0680927814388408)
    close(table5[("Full-Merge checking time", "full-state reconstruction")]["median"], 200.4990317)
    close(table5[("Full-Merge checking time", "accelerated")]["median"], 1.1688533)
    close(table5[("completed ALNS iterations", "A: Full + accelerated")]["median"], 569.0)
    close(table5[("completed ALNS iterations", "C: Full + reconstruction")]["median"], 8.5)

    table6 = {row["contrast"]: row for row in rows("table6_quality_contrasts.csv")}
    close(table6["A-B"]["median_symmetric_gain_percent"], 0.005915430286479577)
    assert (table6["A-B"]["wins"], table6["A-B"]["ties"], table6["A-B"]["losses"]) == ("8", "2", "6")
    close(table6["A-B"]["exact_sign_test_p"], 0.79052734375)
    close(table6["A-C"]["median_symmetric_gain_percent"], 3.2607707389436085)
    assert (table6["A-C"]["wins"], table6["A-C"]["ties"], table6["A-C"]["losses"]) == ("16", "0", "0")

    benefit = json.loads((ROOT / "raw_runs/layer_benefit_diagnostics/final_summary.json").read_text(encoding="utf-8-sig"))
    if benefit.get("checked") != 48 or benefit.get("merge_rejected") != 43:
        raise AssertionError("the 43/48 recheck result changed")

    certificate = json.loads((TABLES / "fig6_certified_case_FP15.json").read_text(encoding="utf-8-sig"))
    if certificate["full"]["reference"]["accepted"] is not True:
        raise AssertionError("Figure 6 Full certificate is not accepted")
    if certificate["merge"]["reference"]["accepted"] is not False:
        raise AssertionError("Figure 6 Merge certificate is not rejected")
    if certificate["merge"]["reference"]["reject_code"] != "C1_OVERLAP":
        raise AssertionError("Figure 6 Merge rejection code changed")

    c6 = {row["area_pct"]: row for row in rows("tableC6_bay_width_sensitivity.csv")}
    close(c6["100"]["median_gain_pct"], -0.0866939321920056)
    close(c6["90"]["median_gain_pct"], -0.0511090027, 1e-8)
    close(c6["80"]["median_gain_pct"], -0.0644681781, 1e-8)

    c7 = {row["contrast"]: row for row in rows("tableC7_exploratory_D_contrasts.csv")}
    close(c7["A-D"]["median_symmetric_gain_percent"], 3.258421480146703)
    close(c7["B-D"]["median_symmetric_gain_percent"], 3.1828392441652347)
    close(c7["C-D"]["median_symmetric_gain_percent"], -0.014018785428412691)


def main() -> int:
    actual = {path.name for path in TABLES.iterdir() if path.is_file()}
    if actual != EXPECTED_FILES:
        raise AssertionError(f"unexpected table set: missing={EXPECTED_FILES-actual}, extra={actual-EXPECTED_FILES}")
    verify_settings_hashes()
    before = {name: digest(TABLES / name) for name in EXPECTED_FILES}
    load_builder().build_all()
    after = {name: digest(TABLES / name) for name in EXPECTED_FILES}
    if before != after:
        changed = sorted(name for name in EXPECTED_FILES if before[name] != after[name])
        raise AssertionError(f"MISMATCH: regenerated files differed: {changed}")
    verify_values()
    print("MATCH: 13 manuscript data files regenerated byte-for-byte; published summary values agree.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
