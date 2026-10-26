"""Check that the instance files in this repository are the inputs used in the reported runs.

    python reproduce/check_inputs.py [--ogc-train DIR] [--ogc-utils PATH]

For each instance collection, the files that the experiment records list (the manifests of E5, E8, E9 and EB, the
data lock of the long-budget follow-up, the run records and manifest of the exact MILP comparison, and the smoke mode
of the run harness) must all be present, and every file is compared with the SHA-256 values that these records and
the run harness (fair_manifest.py) store for it.  The runners refuse instance files with other hashes, so these files,
not regenerated copies, are the reference for reproducing the results.  With --ogc-train, the OGC 2026 training
instances are checked against eb_manifest.json; with --ogc-utils, the organizers' utils.py is checked against the
checker hash of the frozen build.

Exit status: 0 if every expected file is present and matches all of its recorded hashes, 1 otherwise.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import sys
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True  # the repository is read only
REPO = Path(__file__).resolve().parents[1]
E = REPO / "experiments"
RUNTIME = REPO / "runtime/instance_generator"
MILP = E / "STORM_exact_MILP_comparison_20260828"
EB = E / "STORM_EB_broad_complete_config_20261007"
LB = E / "STORM_long_budget_followup_20261013"
UTILS_MD5 = "d38be094b28a1014ed5e6999d6a7f01a"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def records():
    """label -> list of (sha256, record name)"""
    rec = {}

    def add(label, digest, source):
        rec.setdefault(label, []).append((digest, source))

    for path in (E / "STORM_E9_unified_depth_checking_20261001/e9_manifest.json",
                 E / "STORM_E5_sparse_endtoend_20260909/e5_manifest.json",
                 E / "STORM_E8_compiled_reconstruction_20260911/e8_manifest.json",
                 E / "STORM_E2_E4_experiment_package_v1_20260904/experiment_manifest.json"):
        for label, digest in load_json(path)["instances"].items():
            add(label, digest, path.name)
    for item in load_json(EB / "eb_manifest.json")["instances"]:
        add(item["label"], item["sha256"], "eb_manifest.json")
    for item in load_json(LB / "DATA_LOCK.json")["instances"]["long"]:
        add(item["label"], item["sha256"], "DATA_LOCK.json")
    spec = importlib.util.spec_from_file_location(
        "fair_manifest", RUNTIME / "bitpack_ablation_20260904/fair_manifest.py")
    fair = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fair)
    for label, digest in fair.INSTANCE_SHA.items():
        add(label, digest, "fair_manifest.py")
    seen = set()
    for line in (MILP / "runs.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = (row.get("instance"), row.get("instance_sha256"))
        if key[1] and key not in seen:
            seen.add(key)
            add(key[0], key[1], "runs.jsonl")
    with open(MILP / "instances_tiny/manifest_tiny.csv", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            add(row["name"], row["sha256"], "manifest_tiny.csv")
    return rec


def expected():
    """collection -> labels that the experiment records require"""
    ext = set()
    for path in (E / "STORM_E9_unified_depth_checking_20261001/e9_manifest.json",
                 E / "STORM_E5_sparse_endtoend_20260909/e5_manifest.json",
                 E / "STORM_E8_compiled_reconstruction_20260911/e8_manifest.json",
                 E / "STORM_E2_E4_experiment_package_v1_20260904/experiment_manifest.json"):
        ext |= set(load_json(path)["instances"])
    eb = load_json(EB / "eb_manifest.json")["instances"]
    with open(MILP / "instances_tiny/manifest_tiny.csv", encoding="utf-8", newline="") as f:
        tiny = {row["name"] for row in csv.DictReader(f)}
    milp = {json.loads(line).get("instance") for line in (MILP / "runs.jsonl").read_text(encoding="utf-8").splitlines()}
    return {
        "klevel_ext": ext,
        "smoke": {"C_L_n100_s1"},  # the smoke mode of fairness_local.py reads benchmark/calib/C_L_n100_s1.json
        "calib": {i["label"] for i in eb if i["set"] == "calib"},
        "scale": {i["label"] for i in eb if i["set"] == "scale"},
        "esicup": {i["label"] for i in eb if i["set"] == "esicup"},
        "OGC": {i["label"] for i in eb if i["set"] == "OGC"},
        "long": {i["label"] for i in load_json(LB / "DATA_LOCK.json")["instances"]["long"]},
        "tiny": tiny,
        "milp_zip": milp - tiny - {None},
    }


def folder(path):
    return [(p.stem, p.read_bytes()) for p in sorted(path.glob("*.json"))]


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ogc-train")
    ap.add_argument("--ogc-utils")
    a = ap.parse_args()
    rec = records()
    exp = expected()
    with zipfile.ZipFile(REPO / "instance_generator/benchmark_milp.zip") as z:
        milp_zip = [(Path(n).stem, z.read(n)) for n in sorted(z.namelist()) if n.endswith(".json")]
    sets = [
        ("extension set (runtime/instance_generator/benchmark/klevel_ext)", folder(RUNTIME / "benchmark/klevel_ext"),
         exp["klevel_ext"]),
        ("smoke-test instance (runtime/instance_generator/benchmark/calib)", folder(RUNTIME / "benchmark/calib"),
         exp["smoke"]),
        ("broad benchmark, calib", folder(EB / "instances/calib"), exp["calib"]),
        ("broad benchmark, scale", folder(EB / "instances/scale"), exp["scale"]),
        ("broad benchmark, esicup", folder(EB / "instances/esicup"), exp["esicup"]),
        ("long-budget follow-up (instances/long)", folder(LB / "instances/long"), exp["long"]),
        ("exact MILP comparison, instances_tiny", folder(MILP / "instances_tiny"), exp["tiny"]),
        ("instance_generator/benchmark_milp.zip", milp_zip, exp["milp_zip"]),
    ]
    if a.ogc_train:
        sets.append(("OGC 2026 training instances (--ogc-train)",
                     [(p.stem, p.read_bytes()) for p in sorted(Path(a.ogc_train).glob("prob_*.json"))], exp["OGC"]))
    ok = True
    for name, files, required in sets:
        present = {label for label, _ in files}
        missing = sorted(required - present)
        bad, unrecorded, sources = [], [], set()
        for label, data in files:
            digest = sha256(data)
            entries = rec.get(label, [])
            if not entries:
                unrecorded.append(label)
                continue
            sources.update(s for _, s in entries)
            if any(d != digest for d, _ in entries):
                bad.append(label)
        if missing:
            ok = False
            print("DIFF   %s: %d of the %d files listed in the experiment records are missing: %s"
                  % (name, len(missing), len(required), ", ".join(missing[:8])))
        if bad:
            ok = False
            print("DIFF   %s: %d files differ from their recorded SHA-256: %s" % (name, len(bad), ", ".join(bad[:8])))
        if not missing and not bad:
            print("MATCH  %s: %d/%d listed files present, each equal to its recorded SHA-256 (%s)"
                  % (name, len(required), len(required), ", ".join(sorted(sources))))
        if unrecorded:
            print("       %s: %d files are not used in the reported runs and have no recorded hash: %s"
                  % (name, len(unrecorded), ", ".join(unrecorded)))
    if a.ogc_utils:
        digest = hashlib.md5(Path(a.ogc_utils).read_bytes()).hexdigest()
        if digest == UTILS_MD5:
            print("MATCH  utils.py (--ogc-utils): MD5 equal to the checker of the frozen build")
        else:
            ok = False
            print("DIFF   utils.py (--ogc-utils): MD5 %s, expected %s" % (digest, UTILS_MD5))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
