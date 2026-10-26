"""Recompute the admission-rule diagnostic of Section 6.2 and compare it with the archived output.

    python reproduce/admission_rule_slack.py [--ogc-train DIR]

In the frozen solver, the admission rule of the initial construction can defer only a block whose
slack at release, d_i - p_i - r_i, exceeds 2*lambda.  ``diag_slack_fast.py`` (in
``experiments/STORM_E10_admission_rule_sensitivity_20261024/``) counts these blocks per instance.
This script runs it on the synthetic instances in this repository, and on the OGC instances when
``--ogc-train`` is given, and compares the rows with the archived
``diag_slack_at_release_all_sets.json``.  The archived file also has rows for 40 practice instances
of the OGC 2026 final round, which the article does not use; they are not checked.
"""
import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
E10 = REPO / "experiments/STORM_E10_admission_rule_sensitivity_20261024"
EB = REPO / "experiments/STORM_EB_broad_complete_config_20261007"
SETS = {"klevel_ext": REPO / "runtime/instance_generator/benchmark/klevel_ext",
        "calib": EB / "instances/calib", "scale": EB / "instances/scale", "esicup": EB / "instances/esicup"}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ogc-train", help="folder with the 40 OGC 2026 training instances")
    a = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="storm_admission_"))
    try:
        patterns = [str(folder / "*.json") for folder in SETS.values()]
        if a.ogc_train:  # diag_slack_fast.py names each row after the folder of the instance
            (work / "OGC").mkdir()
            for f in Path(a.ogc_train).glob("prob_*.json"):
                shutil.copy2(f, work / "OGC" / f.name)
            patterns.append(str(work / "OGC" / "prob_*.json"))
        proc = subprocess.run([sys.executable, "-B", str(E10 / "diag_slack_fast.py")] + patterns,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            print("DIFF   diag_slack_fast.py failed: " + (proc.stderr.strip().splitlines() or ["?"])[-1])
            return 1
        new = {r["instance"]: r for r in json.loads(proc.stdout)}
    finally:
        shutil.rmtree(work, ignore_errors=True)

    archived = {r["instance"]: r for r in json.loads((E10 / "diag_slack_at_release_all_sets.json").read_text(encoding="utf-8"))}
    expected = {k for k in archived if k.split("/")[0] in SETS or (a.ogc_train and k.startswith("OGC/"))}
    differ = sorted(k for k in expected if new.get(k) != archived[k])
    if differ or set(new) != expected:
        print("DIFF   %d rows differ from the archived output: %s" % (len(differ), ", ".join(differ[:5])))
        return 1
    print("MATCH  %d rows identical to diag_slack_at_release_all_sets.json" % len(expected))

    acts = {}
    for k, r in archived.items():
        s = k.split("/")[0]
        acts.setdefault(s, [0, 0])
        acts[s][0] += r["can_be_non_urgent"] > 0
        acts[s][1] += 1
    none = [s for s in ("klevel_ext", "scale", "esicup") if acts[s][0] == 0]
    some = ["%s %d of %d" % (s, acts[s][0], acts[s][1]) for s in ("calib", "OGC") if acts[s][0] > 0]
    with open(EB / "results/eb_broad_complete_strict180_instances.csv", encoding="utf-8") as f:
        changed = [r["set"] + "/" + r["label"] for r in csv.DictReader(f) if r["geometry"] == "changed"]
    on_changed = [k for k in changed if archived[k]["can_be_non_urgent"] > 0]
    print("       the rule can act on no instance of %s; on %s; on %d of the %d changed-geometry instances%s"
          % (", ".join(none), " and ".join(some), len(on_changed), len(changed),
             "" if a.ogc_train else " (OGC rows from the archived file; add --ogc-train to recompute them)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
