"""Recompute the earlier preliminary comparison reported after Table 7 (Section 7.3) from its run-level records and
compare it with the published values and with the archived analysis output.

    python reproduce/preliminary_comparison.py

The comparison ran Full, K2, F2D, and FS on the 104 broad-benchmark instances with seeds 1-10 in an earlier
configuration of the solver (Boolean-array checking, nominal 60-s budget).  Its records are in
experiments/STORM_reference_config_comparisons_20260728/raw.csv (suite "main"; arms repr_full = Full,
repr_flat = F2D, repr_stack = FS, repr_2lvl = K2).  Gains follow Section 6.2 and Table 5 of the article:
100 (Z_control - Z_Full) / Z_control for each instance-seed pair, the median over the seeds of each instance, and
the median over instances; p is the two-sided exact Wilcoxon signed-rank p-value over the instance medians with zero
differences omitted (experiment_common.exact_wilcoxon, as in the other analyses).  The archived analysis of these
runs (make_paper_tables.py -> paper_tables.tex, first table, rows "all") reports the same medians; its p-values
use SciPy's default normal approximation and are not compared here.
"""
import csv
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FOLDER = REPO / "experiments/STORM_reference_config_comparisons_20260728"
sys.path.insert(0, str(REPO / "experiments/STORM_E2_E4_experiment_package_v1_20260904"))
from experiment_common import exact_wilcoxon  # noqa: E402

# published in Section 7.3: Full's median gain (%) and p over each single-footprint control
PUBLISHED = {"F2D": ("repr_flat", -1.40, 0.002), "FS": ("repr_stack", -1.40, 0.002)}
INSTANCES, SEEDS = 104, 10


def main():
    obj = {}
    with open(FOLDER / "raw.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["suite"] != "main" or r["error"] not in ("", "None"):
                continue
            obj[(r["arm"], r["instance"], int(r["seed"]))] = float(r["objective"])
    archived = (FOLDER / "paper_tables.tex").read_text(encoding="utf-8")
    ok = True
    for name, (arm, med_pub, p_pub) in PUBLISHED.items():
        meds = defaultdict(list)
        for (a, inst, seed), z_full in ((k, v) for k, v in obj.items() if k[0] == "repr_full"):
            z_ctrl = obj.get((arm, inst, seed))
            if z_ctrl is not None:
                meds[inst].append(100.0 * (z_ctrl - z_full) / z_ctrl)
        inst_meds = [statistics.median(v) for v in meds.values()]
        complete = len(meds) == INSTANCES and all(len(v) == SEEDS for v in meds.values())
        med = statistics.median(inst_meds)
        p, n_nonzero = exact_wilcoxon(inst_meds)
        pos = sum(x > 1e-12 for x in inst_meds)
        neg = sum(x < -1e-12 for x in inst_meds)
        m = re.search(r"^%s & competition.*?\\textit\{all\} & 104 & (-?[0-9.]+) &" % name, archived, re.S | re.M)
        arch = float(m.group(1)) if m else None
        good = (complete and round(med, 2) == med_pub and round(p, 3) == p_pub
                and arch is not None and round(med, 2) == arch)
        ok &= good
        print("Full vs %s%s: median gain %.2f%% (published %.2f%%; archived table %s), exact Wilcoxon p = %.4f "
              "(published %.3f), %d instances x %d seeds, positive / zero / negative %d / %d / %d"
              % (name, "" if good else " (DIFFERS)", med, med_pub, "%.2f%%" % arch if arch is not None else "missing",
                 p, p_pub, len(meds), SEEDS, pos, len(inst_meds) - pos - neg, neg))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
