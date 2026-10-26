"""Read-only adapter checks: no generation, design lock, or solver invocation."""
import collections
import json
from pathlib import Path

import prepare_validation as P

design = P.read(P.DESIGN_PATH)
long = P.long_items(design)
untouched = [P.LOCK_PATH, P.DATA_PATH, P.HERE / "execution.lock",
             P.HERE / "instances", P.HERE / "runs", P.HERE / "analysis"]
assert not any(path.exists() for path in untouched)
assert len(long) == 24
assert collections.Counter(i["set"] for i in long) == {"extension": 24}
assert len({i["stratum"] for i in long}) == 8
assert set(collections.Counter(i["stratum"] for i in long).values()) == {3}
assert {int(i["label"].rsplit("_s", 1)[1]) for i in long} == {1, 2, 3}
cfg = design["long_budget"]
assert cfg["budgets_s"] == [180, 600] and cfg["solver_seeds"] == 5
assert cfg["primary_budget_s"] == 600 and cfg["reference_budget_s"] == 180
assert cfg["arms"] == ["K2_packed", "Full_packed"]
assert "holdout" not in design
assert len(long) * cfg["solver_seeds"] * len(cfg["arms"]) * len(cfg["budgets_s"]) == 480
assert len(long) * cfg["solver_seeds"] * len(cfg["arms"]) * sum(cfg["budgets_s"]) / 3600 == 52
assert 2 * len(cfg["arms"]) * len(cfg["budgets_s"]) == 8
assert abs(2 * len(cfg["arms"]) * sum(cfg["budgets_s"]) / 3600 - 13 / 15) < 1e-12

# Unsupported requests must stop before lock or production-environment setup.
def unexpected_setup():
    raise AssertionError("unsupported request reached data-lock setup")


P.validate_data = unexpected_setup
for suite, budget in [("holdout", 180), ("long", 1800)]:
    try:
        P.configure(design, suite, budget)
    except SystemExit:
        pass
    else:
        raise AssertionError("unsupported suite/budget was accepted")

# Supply manifest-shaped records in memory to inspect adaptation without creating locks/data.
data = {"instances": {"long": [dict(i, file=i["source_path"]) for i in long]}}
P.validate_data = lambda: data
checks = []
for budget in cfg["budgets_s"]:
    suite = "long"
    C, runner = P.configure(design, suite, budget)
    assert C.HERE.is_relative_to(P.HERE)
    assert C.HERE != P.EB and C.HERE != P.E9
    assert C.RUNS["smoke_labels"] == [long[0]["label"], long[-1]["label"]]
    assert C.RUNS["budget_s"] == budget
    orders = collections.Counter(C.order(label, seed) for label in C.LABELS
                                 for seed in range(1, cfg["solver_seeds"] + 1))
    assert orders == {("K2_packed", "Full_packed"): 60, ("Full_packed", "K2_packed"): 60}
    label, seed = C.LABELS[0], 1
    entries = []
    for position, arm in enumerate(C.order(label, seed), 1):
        failure = {"ok": False, "stage": "selfcheck", "err": "synthetic failure, no run"}
        row = runner.stamp_row(failure, C.SUITE_MAIN, label, arm, seed, position, design["workers"], budget, None)
        entries.append({"row": row, "solution": None})
    violations = runner.validate_entries({(label, seed): entries}, C.SUITE_MAIN, C.LABELS,
                                         (1,), budget, design["workers"])
    assert not violations, violations
    checks.append({"suite": suite, "budget": budget, "arms": list(C.ARMS), "path": str(C.HERE)})

import analyze_validation as A
assert A.effect(0, 0) == 0 and A.effect(0, 1) is None
assert A.effect(100, 90) == 10

# Exercise reporting on synthetic in-memory rows, including failure/undefined pairs.
synthetic = {(i["label"], seed, arm): {"ok": True, "objective": 100 if arm == "K2_packed" else 90}
             for i in long for seed in range(1, 6) for arm in cfg["arms"]}
for seed in (1, 2, 3):
    synthetic[(long[0]["label"], seed, "Full_packed")]["ok"] = False
synthetic[(long[1]["label"], 1, "K2_packed")]["objective"] = 0
for primary in (False, True):
    result = A.contrast(design, long, synthetic, cfg, "synthetic_readonly",
                        cfg["arms"], lambda z: A.effect(*z), primary=primary)
    assert len(result["per_instance"]) == 24 and result["n_instances"] == 23
    assert result["excluded_instances"] == [long[0]["label"]]
    assert result["per_instance"][0]["failed_seed_cells"] == 3
    assert result["per_instance"][1]["undefined_seed_cells"] == 1
    assert ("exact_wilcoxon_two_sided_p" in result) is primary
    assert ("bootstrap_95_ci" in result) is primary
    assert "exact_sign_two_sided_p" not in result
assert not any(path.exists() for path in untouched)
print(json.dumps({"status": "PASS_READ_ONLY_ADAPTER_CHECK", "cases": checks,
                  "optimization_runs": 0, "generated_instances": 0}, ensure_ascii=False, indent=2))
