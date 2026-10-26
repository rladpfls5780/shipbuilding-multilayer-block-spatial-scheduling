"""Recompute the kernel comparison of Section 7.2 from the archived state-level timings and compare
it with the archived analysis.

    python reproduce/kernel_speedup.py

``run_matched_cellwise_kernel.py`` (in ``experiments/STORM_matched_cellwise_kernel_20260909/``) timed
the bit-packed scan kernel against a compiled cell-by-cell kernel and a compiled sparse-cell kernel
on 480 pre-built states, wrote the timings to ``matched_kernel.jsonl``, and summarized them in
``matched_kernel_analysis.json``.  The summary is computed inside the timing run, so this script
repeats that computation from the archived timings: the ratio of median times per state, the median
ratio per instance, and the median over the 20 instances with its stratified bootstrap interval
(``experiment_common.stratified_bootstrap_median_ci``, 100,000 resamples, seed 20260909).
"""
import json
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # the repository is read only
REPO = Path(__file__).resolve().parents[1]
K = REPO / "experiments/STORM_matched_cellwise_kernel_20260909"
sys.path.insert(0, str(REPO / "experiments/STORM_E2_E4_experiment_package_v1_20260904"))
import experiment_common as ec  # noqa: E402


def same(a, b):
    return json.loads(json.dumps(a)) == json.loads(json.dumps(b))


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    rows = [json.loads(line) for line in (K / "matched_kernel.jsonl").read_text(encoding="utf-8").splitlines() if line]
    archived = json.loads((K / "matched_kernel_analysis.json").read_text(encoding="utf-8"))
    timed = [r for r in rows if r.get("timed")]
    bad_rows = [r for r in timed if not r["candidate_order_exact"]
                or r["compiled_cell_over_packed"] != statistics.median(r["compiled_cell_ns_per_call"])
                / statistics.median(r["packed_ns_per_call"])
                or r["compiled_sparse_cell_over_packed"] != statistics.median(r["compiled_sparse_cell_ns_per_call"])
                / statistics.median(r["packed_ns_per_call"])]
    per_instance = [{"instance": label,
                     "median_dense_cell_ratio": statistics.median(r["compiled_cell_over_packed"] for r in timed if r["instance"] == label),
                     "median_sparse_cell_ratio": statistics.median(r["compiled_sparse_cell_over_packed"] for r in timed if r["instance"] == label)}
                    for label in ec.INSTANCES]
    dense = [r["median_dense_cell_ratio"] for r in per_instance]
    sparse = [r["median_sparse_cell_ratio"] for r in per_instance]
    labels = [r["instance"] for r in per_instance]
    new = {"states": len(rows), "timed_scan_eligible_states": len(timed), "empty_lattice_states": len(rows) - len(timed),
           "instances": len(per_instance), "per_instance": per_instance,
           "median_dense_cell_over_packed": statistics.median(dense),
           "dense_stratified_bootstrap_95_ci": ec.stratified_bootstrap_median_ci(dense, labels, 100000, 20260909),
           "median_sparse_cell_over_packed": statistics.median(sparse),
           "sparse_stratified_bootstrap_95_ci": ec.stratified_bootstrap_median_ci(sparse, labels, 100000, 20260909)}
    differ = [k for k in new if not same(new[k], archived.get(k))]
    if bad_rows or differ:
        print("DIFF   %d state rows inconsistent; fields differing from matched_kernel_analysis.json: %s"
              % (len(bad_rows), ", ".join(differ)))
        return 1
    print("MATCH  matched_kernel_analysis.json reproduced from matched_kernel.jsonl")
    lo, hi = new["sparse_stratified_bootstrap_95_ci"]
    print("       bit-packed vs compiled sparse-cell kernel: median per-instance speedup %.2f, 95%% CI [%.2f, %.2f]"
          " (%d timed states, all with candidate_order_exact; %d instances)"
          % (new["median_sparse_cell_over_packed"], lo, hi, len(timed), len(per_instance)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
