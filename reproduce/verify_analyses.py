"""Recompute the reported analyses from the archived run-level records and compare them with the
archived analysis outputs.

The script copies the repository into a temporary folder that has the folder layout of the
authors' original project (the archived scripts locate each other by relative paths), runs each
archived analysis script there through ``compat.py``, and compares the regenerated outputs with the
archived ones.  Some checks run scripts of this folder instead: the input files
(``check_inputs.py``), Table 2 (``table2_instance_characteristics.py``), the convex-hull replacement counts
(``convex_hull_shares.py``), the admission-rule diagnostic (``admission_rule_slack.py``), the earlier preliminary
comparison (``preliminary_comparison.py``), the kernel comparison (``kernel_speedup.py``), the check of the
rounded K2 transform (``k2_mask_inclusion.py``, ``k2_rounding_effects.py``), and, on request, the regeneration of the
synthetic instances (``regenerate_instances.py``).  The repository itself is never
modified.

    python reproduce/verify_analyses.py --skip-heavy          # analyses that need no OGC files
    python reproduce/verify_analyses.py --ogc-utils PATH/utils.py --ogc-train DIR
    python reproduce/verify_analyses.py --regenerate          # also regenerate the synthetic instances
    python reproduce/verify_analyses.py --list
    python reproduce/verify_analyses.py --only E9-main EB

``--ogc-utils`` is ``utils.py`` (the benchmark checker) from the OGC 2026 organizer package and
``--ogc-train`` the folder with the 40 OGC 2026 training instances (prob_1.json ... prob_40.json).
These files are distributed by the organizers and are not part of this repository.

All scripts run in Python's UTF-8 mode, so the results do not depend on the system's default encoding.

Exit status: 0 if every check that was run reproduced the archived result, 1 otherwise.
"""
import argparse
import csv
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
P = "논문준비"  # name of the manuscript folder in the original project layout

# repository folder -> folder in the original project layout
LAYOUT = {
    "instance_generator": "instance_generator",
    "runtime": "scratch/fairness_D_v43_smoke_runtime",
    "experiments/STORM_long_budget_followup_20261013": P + "/_work/rev45_20261013/experiments",
    "experiments/STORM_crane_interference_diagnostic_20261011": P + "/_work/rev31_20261011/e4_crane_diag",
    "experiments/STORM_OGC_instance_statistics_20261007": P + "/_work/ogc_stats_20261007",
    "experiments/STORM_operational_decomposition_20261013": P + "/_work/rev44_20261013/metrics",
}
EXTRA_FILES = {  # files that the original layout keeps outside their package folder
    "experiments/STORM_long_budget_followup_20261013/protocol/STORM_추가검증_실행계획_v45.md":
        P + "/STORM_추가검증_실행계획_v45.md",
}
VOLATILE = {"analyzed", "analysed", "analyzed_at", "generated", "generated_at", "created", "created_at",
            "timestamp", "source_path", "environment", "analysis_environment", "elapsed_s",
            "analysis_seconds", "analysis_s", "analysis_wall_s", "python", "platform"}
# every script runs in UTF-8 mode: the archived files are UTF-8, and the default encoding of a Korean Windows
# installation (CP949) cannot write some of the characters the scripts print
CHILD_ENV = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def job(name, package, script, args=(), outputs=(), stdout_vs=None, needs=(), relax=False,
        where="", heavy=False, lock=False, optional=False):
    return dict(name=name, package=package, script=script, args=list(args), outputs=list(outputs),
                stdout_vs=stdout_vs, needs=set(needs), relax=relax, where=where, heavy=heavy,
                lock=lock, optional=optional)


E = "experiments/"
JOBS = [
    job("Inputs", "reproduce", "check_inputs.py", ["{ogc_train}", "{ogc_utils}"],
        where="Section 6.1 (instance files equal to the inputs recorded for the runs)"),
    job("Table2", "reproduce", "table2_instance_characteristics.py", ["{ogc_train}"],
        where="Table 2 (instance characteristics; OGC row needs --ogc-train)"),
    job("RA6", "reproduce", "convex_hull_shares.py", ["{ogc_train}"],
        where="Sections 4.2 and 6.2 (convex-hull replacement shares; OGC row needs --ogc-train)"),
    job("E10", "reproduce", "admission_rule_slack.py", ["{ogc_train}"],
        where="Section 6.2 (instances on which the admission rule can act)"),
    job("MILP", E + "STORM_exact_MILP_comparison_20260828", "scripts/analyze_milp_exact.py",
        ["--runs", "runs.jsonl"], stdout_vs="analyze_final_출력.txt", where="Table 3, Appendix A"),
    job("E9-main", E + "STORM_E9_unified_depth_checking_20261001", "analyze_e9.py", ["main"],
        ["results/e9_main_depth_x_scan_strict180_analysis.json",
         "results/e9_main_depth_x_scan_strict180_summary.md"],
        where="Table 5 (extension-set row), Table 6, Section 7.3"),
    job("EB", E + "STORM_EB_broad_complete_config_20261007", "analyze_eb.py", ["full"],
        ["results/eb_broad_complete_strict180_analysis.json",
         "results/eb_broad_complete_strict180_summary.md",
         "results/eb_broad_complete_strict180_instances.csv"],
        where="Table 5 (broad benchmark rows), Table 7, Section 7.3"),
    job("Prelim", "reproduce", "preliminary_comparison.py",
        where="Section 7.3 (earlier preliminary comparison with F2D and FS)"),
    job("K2round", "reproduce", "k2_rounding_effects.py",
        where="Appendix C (rounded K2: comparisons without the changed instances)"),
    job("LB600", E + "STORM_long_budget_followup_20261013", "analyze_validation.py", ["long"],
        ["analysis/long_analysis.json", "analysis/long_instance_effects.csv"], lock=True, relax=True,
        where="Table 5 (600-s follow-up row), Section 7.3"),
    job("E8", E + "STORM_E8_compiled_reconstruction_20260911", "analyze_e8.py", ["full"],
        ["results/e8_compiled_reconstruction_analysis.json"], relax=True,
        where="Table 4 (field reuse), Section 7.2"),
    job("E5", E + "STORM_E5_sparse_endtoend_20260909", "analyze_e5.py", ["full"],
        ["results/e5_sparse_analysis.json"], where="Table 4 (bit-packed checking)"),
    job("kernel", "reproduce", "kernel_speedup.py", where="Section 7.2 (kernel speedup on pre-built states)"),
    job("OPS", E + "STORM_operational_decomposition_20261013", "analyze_operational.py", [],
        ["operational_metrics.json", "summary.csv", "paired_metrics.csv"], needs=["train"],
        where="Section 7.3 (tardiness reductions), operational decomposition"),
    job("RA4", E + "STORM_RA_post_hoc_reanalysis_20261012", "ra4_opportunity.py", ["--summarize"],
        ["ra4_summary.json", "ra4_summary.md"], where="Section 7.1 (re-scan of final K2 schedules)"),
    job("crane", E + "STORM_crane_interference_diagnostic_20261011", "summarize_e4.py",
        stdout_vs="e4_summary.json", where="Section 7.1 (crane-interference diagnostic)"),
    job("OGC-stats", E + "STORM_OGC_instance_statistics_20261007", "ogc_instance_stats.py",
        ["{train}", "{tmp}"], ["ogc_instance_stats.json", "ogc_instance_stats.csv"], needs=["train"],
        where="Section 6.1 (OGC set statistics)"),
    job("EA", E + "STORM_EA_full_only_mechanism_20261007", "analyze_ea.py",
        ["full", "--runtime-dir", "{runtime}", "--workers", "{workers}"],
        ["results/ea_main_k2_full_strict180_analysis.json",
         "results/ea_main_k2_full_strict180_conflicts.json",
         "results/ea_main_k2_full_strict180_per_run.csv"], needs=["utils"], heavy=True,
        where="Section 7.1 (conflicting pairs in final Full schedules)"),
    job("K2masks", "reproduce", "k2_mask_inclusion.py", ["{ogc_train}", "--jobs", "{workers}"], heavy=True,
        where="Appendix C (masks of rounded and unrounded K2; OGC row needs --ogc-train)"),
    job("K2sched", "reproduce", "k2_rounding_effects.py", ["--schedules"], heavy=True,
        where="Appendix C (rounded K2: stored final K2 schedules re-checked)"),
    job("Regenerate", "reproduce", "regenerate_instances.py", optional=True,
        where="Section 6.1 (synthetic instances regenerated by the generator; run with --regenerate)"),
]


def mirror_path(repo_rel):
    for src, dst in sorted(LAYOUT.items(), key=lambda kv: -len(kv[0])):
        if repo_rel == src or repo_rel.startswith(src + "/"):
            return dst + repo_rel[len(src):]
    if repo_rel.startswith("experiments/"):
        return P + "/" + repo_rel[len("experiments/"):]
    return repo_rel


def build_mirror(root, ogc):
    for top in ("instance_generator", "runtime", "experiments"):
        src = REPO / top
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for f in filenames:
                rel = Path(dirpath, f).relative_to(REPO).as_posix()
                dst = root / mirror_path(rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / rel, dst)
    for src, dst in EXTRA_FILES.items():
        (root / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / src, root / dst)
    rt = root / "scratch/fairness_D_v43_smoke_runtime"
    if ogc.get("utils"):
        for d in (rt / "YR_16", rt / "BEST"):
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ogc["utils"], d / "utils.py")
    if ogc.get("train"):
        for d in (rt / "train", root / P / "STORM_EB_broad_complete_config_20261007/instances/OGC", root / "train"):
            d.mkdir(parents=True, exist_ok=True)
            for f in Path(ogc["train"]).glob("prob_*.json"):
                shutil.copy2(f, d / f.name)


def path_keys(d):
    """Dictionaries keyed by absolute file paths (hash lists) are compared by the last two path
    components, because the archived files hold the authors' Windows paths."""
    if d and all(isinstance(k, str) and ("/" in k or "\\" in k) for k in d):
        return {"/".join(k.replace("\\", "/").rstrip("/").split("/")[-2:]): v for k, v in d.items()}
    return d


def compare_json(a, b, path="", out=None):
    out = [] if out is None else out
    if isinstance(a, dict) and isinstance(b, dict):
        a, b = path_keys(a), path_keys(b)
        for k in sorted(set(a) | set(b)):
            if k in VOLATILE or k.endswith("_sha256") and k.startswith(("analysis", "tool")):
                continue
            if k not in a or k not in b:
                out.append("%s/%s: present in only one file" % (path, k))
            else:
                compare_json(a[k], b[k], "%s/%s" % (path, k), out)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append("%s: %d vs %d items" % (path, len(a), len(b)))
        for i, (x, y) in enumerate(zip(a, b)):
            compare_json(x, y, "%s[%d]" % (path, i), out)
    elif isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) \
            or not isinstance(b, (int, float)):
        if a != b:
            out.append("%s: %r vs %r" % (path, str(a)[:60], str(b)[:60]))
    elif not (a == b or (math.isfinite(a) and math.isfinite(b)
                         and abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b)))):
        out.append("%s: %r vs %r" % (path, a, b))
    return out


def normalized_text(data):
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return "\n".join(line.rstrip() for line in text.strip().split("\n"))


def same_value(x, y):
    if x == y:
        return True
    try:
        a, b = float(x), float(y)
    except (TypeError, ValueError):
        return False
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def compare_csv(archived, regenerated):
    """Cell by cell; columns named in VOLATILE (run times of the analysis itself) are ignored."""
    def rows(path):
        return list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8", errors="replace"))))
    a, b = rows(archived), rows(regenerated)
    if not a or not b or a[0] != b[0]:
        return [] if a == b else ["header differs"]
    keep = [i for i, h in enumerate(a[0]) if h not in VOLATILE]
    diffs = [] if len(a) == len(b) else ["%d vs %d rows" % (len(a), len(b))]
    for n, (ra, rb) in enumerate(zip(a[1:], b[1:]), start=2):
        if len(ra) != len(rb):
            diffs.append("line %d: %d vs %d cells" % (n, len(ra), len(rb)))
            continue
        diffs += ["line %d, %s: %r vs %r" % (n, a[0][i], ra[i][:30], rb[i][:30])
                  for i in keep if i < len(ra) and not same_value(ra[i], rb[i])]
    return diffs


def compare_files(archived, regenerated):
    if archived.suffix == ".json":
        diffs = compare_json(json.loads(archived.read_bytes()), json.loads(regenerated.read_bytes()))
        return diffs
    if archived.suffix == ".csv":
        return compare_csv(archived, regenerated)
    a, b = normalized_text(archived.read_bytes()), normalized_text(regenerated.read_bytes())
    if a == b:
        return []
    al, bl = a.split("\n"), b.split("\n")
    diffs = ["line %d: %r vs %r" % (i + 1, x[:60], y[:60]) for i, (x, y) in enumerate(zip(al, bl)) if x != y]
    if len(al) != len(bl):
        diffs.append("%d vs %d lines" % (len(al), len(bl)))
    return diffs


def run_job(j, root, ogc, workers, tmp):
    missing = [n for n in sorted(j["needs"]) if not ogc.get(n)]
    if missing:
        return "SKIPPED", ["needs organizer files: " + ", ".join("--ogc-" + n for n in missing)]
    if j["package"] == "reproduce":  # checks that compare with published values themselves
        args = []
        for a in j["args"]:
            if a in ("{ogc_train}", "{ogc_utils}"):
                key = a[5:-1]
                args += ["--ogc-" + key, ogc[key]] if ogc.get(key) else []
            elif a == "{workers}":
                args.append(str(workers))
            else:
                args.append(a)
        proc = subprocess.run([sys.executable, "-B", str(HERE / j["script"])] + args, cwd=REPO, env=CHILD_ENV,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        notes = [line.strip() for line in proc.stdout.splitlines() if line.strip() and "MATCH" not in line]
        if proc.returncode != 0 and proc.stderr.strip():
            notes.append(proc.stderr.strip().splitlines()[-1])
        return ("MATCH" if proc.returncode == 0 else "DIFFERENT"), notes
    cwd = root / mirror_path(j["package"])
    script = cwd / j["script"]
    fill = {"train": str(root / "train"), "tmp": str(tmp), "workers": str(workers),
            "runtime": str(root / "scratch/fairness_D_v43_smoke_runtime/instance_generator/bitpack_ablation_20260904")}
    args = [a.format(**fill) for a in j["args"]]
    targets = []
    for out in j["outputs"]:
        target = (tmp / Path(out).name) if "{tmp}" in j["args"] else cwd / out
        if target.exists():
            target.unlink()
        targets.append((REPO / j["package"] / out, target))
    # --keep: the outputs folder lies next to the mirror and must not be redirected into it
    cmd = [sys.executable, "-B", str(HERE / "compat.py"), str(root), "--keep", str(tmp)]
    if j["relax"]:
        cmd.append("--relax-environment")
    if j["lock"]:
        cmd.append("--hash-only-lock")
    cmd += [str(script)] + args
    proc = subprocess.run(cmd, cwd=cwd, env=CHILD_ENV, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    error = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "exit %d" % proc.returncode
    if proc.returncode != 0 and not targets:
        return "ERROR", [error]
    notes = []
    if j["stdout_vs"]:
        archived = REPO / j["package"] / j["stdout_vs"]
        regenerated = tmp / (j["name"] + "_stdout" + archived.suffix)
        regenerated.write_text(proc.stdout, encoding="utf-8")
        notes += compare_files(archived, regenerated)
    for archived, regenerated in targets:
        if not regenerated.exists():
            notes.append("not regenerated: " + archived.name)
            continue
        notes += ["%s: %s" % (archived.name, d) for d in compare_files(archived, regenerated)]
    if proc.returncode != 0:
        notes.insert(0, "exit status %d: %s" % (proc.returncode, error))
    for archived, regenerated in targets:  # later analyses check the archived bytes of earlier outputs
        if archived.exists() and tmp not in regenerated.parents:
            shutil.copy2(archived, regenerated)
    return ("MATCH" if not notes else "DIFFERENT"), notes


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ogc-utils")
    ap.add_argument("--ogc-train")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--skip-heavy", action="store_true", help="skip analyses that take more than a few minutes")
    ap.add_argument("--regenerate", action="store_true", help="also regenerate the synthetic instances (about 30 s)")
    ap.add_argument("--workers", type=int, default=max(1, min(6, (os.cpu_count() or 2) - 1)))
    ap.add_argument("--workdir", help="keep the mirror in this folder instead of a temporary one")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        for j in JOBS:
            print("%-10s %-58s %s" % (j["name"], j["package"], j["where"]))
        return 0
    unknown = sorted(set(a.only or ()) - {j["name"] for j in JOBS})
    if unknown:
        ap.error("unknown check(s): %s (see --list)" % ", ".join(unknown))
    # Child checks run with cwd=REPO.  Resolve user-supplied paths here so a
    # relative organizer path keeps the meaning it had at invocation time.
    ogc = {"utils": str(Path(a.ogc_utils).resolve()) if a.ogc_utils else None,
           "train": str(Path(a.ogc_train).resolve()) if a.ogc_train else None}
    if a.workdir:
        work = Path(a.workdir).resolve()
        try:
            work.relative_to(REPO.resolve())
        except ValueError:
            pass
        else:
            ap.error("--workdir must be outside the repository")
        if work.exists():
            if not work.is_dir():
                ap.error("--workdir must name a directory")
            if any(work.iterdir()):
                ap.error("--workdir must be new or empty; existing contents are never removed")
        work.mkdir(parents=True, exist_ok=True)
    else:
        work = Path(tempfile.mkdtemp(prefix="storm_verify_")).resolve()
    root, tmp = work / "project", work / "outputs"
    tmp.mkdir(parents=True)
    print("building the original folder layout in", root)
    build_mirror(root, ogc)
    ok = True
    for j in JOBS:
        if a.only and j["name"] not in a.only:
            continue
        if j["optional"] and not (a.regenerate or (a.only and j["name"] in a.only)):
            continue
        if a.skip_heavy and j["heavy"]:
            print("%-10s SKIPPED (--skip-heavy)" % j["name"])
            continue
        t = time.time()
        status, notes = run_job(j, root, ogc, a.workers, tmp)
        ok &= status in ("MATCH", "SKIPPED")
        print("%-10s %-9s %6.1fs  %s" % (j["name"], status, time.time() - t, j["where"]))
        for n in notes[:12]:
            print("           -", n)
    if not a.workdir:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
