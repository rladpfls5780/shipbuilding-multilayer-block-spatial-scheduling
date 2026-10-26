#!/usr/bin/env python3
"""Shared immutable definitions and statistics for STORM E2/E4."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import platform
import re
import statistics
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "experiment_manifest.json"
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
INSTANCES = tuple(MANIFEST["instances"])

WILLIAMS = (
    ("K2_packed", "K2_boolean", "Full_boolean", "Full_packed"),
    ("K2_boolean", "Full_packed", "K2_packed", "Full_boolean"),
    ("Full_packed", "Full_boolean", "K2_boolean", "K2_packed"),
    ("Full_boolean", "K2_packed", "Full_packed", "K2_boolean"),
)


def sha256(path: os.PathLike[str] | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_sha(value) -> str:
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def verify_package_integrity():
    path = HERE / "PACKAGE_SHA256.json"
    if not path.is_file():
        raise SystemExit("PACKAGE_SHA256.json is missing")
    expected = json.loads(path.read_text(encoding="utf-8"))
    violations = []
    for name, digest in expected.get("files", {}).items():
        target = HERE / name
        if not target.is_file() or sha256(target) != digest:
            violations.append(name)
    if violations:
        raise SystemExit("package integrity mismatch: " + ", ".join(violations))
    return True


def environment_snapshot():
    try:
        import numba
        numba_version = numba.__version__
    except Exception:
        numba_version = None
    return {
        "python_executable": sys.executable,
        "python": sys.version,
        "platform": platform.platform(),
        "processor": platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER"),
        "logical_cpu_count": os.cpu_count(),
        "numpy": np.__version__,
        "numba": numba_version,
        "thread_environment": {name: os.environ.get(name) for name in
                               ("OMP_NUM_THREADS", "MKL_NUM_THREADS",
                                "OPENBLAS_NUM_THREADS", "NUMBA_NUM_THREADS")},
    }


def median(values):
    return statistics.median(values) if values else float("nan")


def finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def exact_wilcoxon(values):
    """Two-sided exact signed-rank test with midranks and zero removal."""
    vals = [float(x) for x in values if abs(float(x)) > 1e-12]
    if not vals:
        return 1.0, 0
    order = sorted(range(len(vals)), key=lambda idx: abs(vals[idx]))
    ranks = [0.0] * len(vals)
    pos = 0
    while pos < len(vals):
        end = pos + 1
        while end < len(vals) and abs(vals[order[end]]) == abs(vals[order[pos]]):
            end += 1
        rank = (pos + 1 + end) / 2.0
        for j in range(pos, end):
            ranks[order[j]] = rank
        pos = end
    scaled = [int(round(2 * rank)) for rank in ranks]
    total = sum(scaled)
    observed_plus = sum(rank for rank, value in zip(scaled, vals) if value > 0)
    observed = min(observed_plus, total - observed_plus)
    counts = {0: 1}
    for rank in scaled:
        nxt = dict(counts)
        for subtotal, count in counts.items():
            nxt[subtotal + rank] = nxt.get(subtotal + rank, 0) + count
        counts = nxt
    extreme = sum(count for subtotal, count in counts.items()
                  if min(subtotal, total - subtotal) <= observed)
    return min(1.0, extreme / (2 ** len(vals))), len(vals)


def bootstrap_median_ci(values, reps, seed):
    arr = np.asarray(values, dtype=float)
    if arr.size == 0:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    samples = np.empty(reps, dtype=float)
    for start in range(0, reps, 5000):
        count = min(5000, reps - start)
        draw = arr[rng.integers(0, len(arr), size=(count, len(arr)))]
        samples[start:start + count] = np.median(draw, axis=1)
    return [float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))]


def instance_stratum(label):
    match = re.search(r"_o([HM])_r(35|50)_", label)
    if not match:
        raise ValueError("cannot identify design stratum: " + label)
    return "o%s_r%s" % match.groups()


def stratified_bootstrap_median_ci(values, labels, reps, seed):
    if len(values) != len(labels) or not values:
        return [float("nan"), float("nan")]
    groups = {}
    for value, label in zip(values, labels):
        groups.setdefault(instance_stratum(label), []).append(float(value))
    rng = np.random.default_rng(seed)
    samples = np.empty(reps, dtype=float)
    keys = sorted(groups)
    arrays = [np.asarray(groups[key], dtype=float) for key in keys]
    for start in range(0, reps, 5000):
        count = min(5000, reps - start)
        chunks = [arr[rng.integers(0, len(arr), size=(count, len(arr)))]
                  for arr in arrays]
        samples[start:start + count] = np.median(np.concatenate(chunks, axis=1), axis=1)
    return [float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))]


def exact_sign_test(values):
    positives = sum(float(value) > 1e-12 for value in values)
    negatives = sum(float(value) < -1e-12 for value in values)
    n = positives + negatives
    if n == 0:
        return 1.0, 0
    tail = sum(math.comb(n, k) for k in range(0, min(positives, negatives) + 1))
    return min(1.0, 2.0 * tail / (2 ** n)), n


def runtime_paths(runtime_dir):
    runtime = Path(runtime_dir).resolve()
    root = runtime.parent.parent
    paths = {
        "runtime": runtime,
        "root": root,
        "engine": root / "YR_16",
        "checker": root / "BEST",
        "benchmark": runtime.parent / "benchmark" / "klevel_ext",
    }
    missing = [str(path) for key, path in paths.items() if key != "runtime" and not path.exists()]
    if not runtime.is_dir() or missing:
        raise SystemExit("runtime layout missing: " + ", ".join(missing or [str(runtime)]))
    return paths


def validate_runtime_files(runtime_dir):
    paths = runtime_paths(runtime_dir)
    violations = []
    for name, expected in MANIFEST["runtime_harness_sha256"].items():
        path = paths["runtime"] / name
        if not path.is_file() or sha256(path) != expected:
            violations.append("runtime harness SHA mismatch: " + name)
    for label, expected in MANIFEST["instances"].items():
        path = paths["benchmark"] / (label + ".json")
        if not path.is_file() or sha256(path) != expected:
            violations.append("instance SHA mismatch: " + label)
    return paths, violations


def load_fairness_runtime(runtime_dir):
    paths, violations = validate_runtime_files(runtime_dir)
    if violations:
        raise SystemExit("\n".join(violations))
    name = "storm_fairness_runtime"
    spec = importlib.util.spec_from_file_location(name, paths["runtime"] / "fairness_local.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(paths["runtime"]))
    try:
        spec.loader.exec_module(module)
    finally:
        if sys.path[0] == str(paths["runtime"]):
            sys.path.pop(0)
    expected = MANIFEST["expected_build"]
    checks = {
        "engine_sha": module._build_sha(module.YR16),
        "checker_sha": module._build_sha(module.REFEREE),
        "solver_md5": module._md5(module.YR16),
        "checker_md5": module._md5(module.REFEREE, "utils.py"),
    }
    bad = [key for key, value in checks.items() if value != expected[key]]
    if bad:
        raise SystemExit("runtime build mismatch: " + ", ".join(bad))
    return module, paths


def load_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except Exception as exc:
                raise SystemExit("invalid JSONL line %d: %s" % (line_no, exc))
    return rows


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def williams_order(instance_index, seed):
    return WILLIAMS[(instance_index + seed - 1) % len(WILLIAMS)]


def expected_e4_keys(smoke=False):
    labels = INSTANCES[:1] if smoke else INSTANCES
    seeds = (1,) if smoke else tuple(range(1, MANIFEST["e4"]["seeds"] + 1))
    return {(label, arm, seed) for label in labels for seed in seeds
            for arm in MANIFEST["e4"]["arms"]}
