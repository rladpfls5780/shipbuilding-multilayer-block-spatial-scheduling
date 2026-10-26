"""Regenerate the synthetic instances with the instance generator and compare them byte for byte with the
instance files in this repository.

    python reproduce/regenerate_instances.py [--summation original|native]

``instance_generator/make_benchmark.py`` writes every synthetic set (calib, scale, esicup, milp, klevel_ext, and three
sets that the article does not use); ``make_milp_tiny.py`` of the exact MILP comparison writes the twelve smallest
MILP instances.  Both run in a temporary copy, so the repository is not modified.

The generator is plain Python and rounds every vertex coordinate to four decimals.  Its only dependence on the Python
version is the built-in ``sum()`` in ``generator._centroid``: Python 3.12 changed the summation of floats to
compensated (Neumaier) summation, which changes the last bits of some centroids, and a coordinate that lies on a
rounding boundary can then round the other way.  The sets of make_benchmark.py were generated with the summation of
Python 3.11 and earlier (plain left-to-right addition), the twelve smallest MILP instances with that of Python 3.12.
With ``--summation original`` (the default) each set is generated with the summation of its original environment, on
any Python version; with ``--summation native`` the running Python's own ``sum()`` is used, which shows the effect of
the version.  Files are compared byte for byte; there is no numerical tolerance.  The archived files remain the
reference for the reported runs (see ``check_inputs.py``).

Exit status: 0 if every file was regenerated identically, 1 otherwise.
"""
import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MILP = REPO / "experiments/STORM_exact_MILP_comparison_20260828"
EB = REPO / "experiments/STORM_EB_broad_complete_config_20261007/instances"

DRIVER = r'''
import math, os, runpy, sys
gen_dir, what, mode = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, gen_dir)
os.chdir(gen_dir)
import generator


def sequential_sum(iterable, start=0):
    """sum() of Python 3.11 and earlier: plain left-to-right addition."""
    total = start
    for x in iterable:
        total = total + x
    return total


def compensated_sum(iterable, start=0):
    """sum() of Python 3.12 and later for float items (Neumaier compensation, as in CPython's builtin sum)."""
    it = iter(iterable)
    total = start
    for x in it:
        if type(total) is int and type(x) is int:
            total += x
            continue
        total = total + x
        break
    else:
        return total
    if type(total) is not float:
        for x in it:
            total = total + x
        return total
    f, c = total, 0.0
    for x in it:
        if type(x) is not float:
            raise TypeError("compensated_sum expects floats, got %r" % (x,))
        t = f + x
        if abs(f) >= abs(x):
            c += (f - t) + x
        else:
            c += (x - t) + f
        f = t
    if c and math.isfinite(c):
        f += c
    return f


if mode == "sequential":
    generator.sum = sequential_sum
elif mode == "compensated":
    generator.sum = compensated_sum
if what == "benchmark":
    import make_benchmark
    make_benchmark.build(sys.argv[4])
else:
    sys.argv = ["make_milp_tiny.py"]
    runpy.run_path(os.path.join(gen_dir, "milp", "make_milp_tiny.py"), run_name="__main__")
'''


def numbers_differing(a, b, out):
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        for k in a:
            numbers_differing(a[k], b[k], out)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for x, y in zip(a, b):
            numbers_differing(x, y, out)
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        if a != b or str(a) != str(b):
            out.append(abs(a - b))
    elif a != b:
        out.append(float("inf"))
    return out


def compare(label, included, regenerated_dir):
    """included: list of (file name, bytes)."""
    same, differ = 0, []
    for name, data in included:
        path = regenerated_dir / name
        if not path.exists():
            differ.append("%s (not regenerated)" % name)
            continue
        new = path.read_bytes()
        if new == data:
            same += 1
            continue
        diffs = numbers_differing(json.loads(data), json.loads(new), [])
        moved = [d for d in diffs if d > 0]
        detail = []
        if moved:
            detail.append("%d value%s, max |difference| %.4g" % (len(moved), "" if len(moved) == 1 else "s", max(moved)))
        if len(diffs) > len(moved):
            n = len(diffs) - len(moved)
            detail.append("%d zero%s with the other sign" % (n, "" if n == 1 else "s"))
        differ.append("%s (%s)" % (name, "; ".join(detail) or "formatting"))
    if differ:
        print("DIFF   %s: %d of %d files identical; differing: %s" % (label, same, len(included), "; ".join(differ)))
    else:
        print("MATCH  %s: %d of %d files identical" % (label, same, len(included)))
    return not differ


def folder(path):
    return [(p.name, p.read_bytes()) for p in sorted(path.glob("*.json"))]


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        sys.exit("generator failed: %s" % (proc.stderr.strip().splitlines() or ["exit %d" % proc.returncode])[-1])


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--summation", choices=("original", "native"), default="original")
    a = ap.parse_args()
    bench_mode, tiny_mode = ("sequential", "compensated") if a.summation == "original" else ("native", "native")
    print("       Python %s (%s); summation: make_benchmark.py %s, make_milp_tiny.py %s"
          % (platform.python_version(), platform.platform(terse=True), bench_mode, tiny_mode))
    work = Path(tempfile.mkdtemp(prefix="storm_instances_"))
    try:
        gen = work / "instance_generator"
        shutil.copytree(REPO / "instance_generator", gen,
                        ignore=shutil.ignore_patterns("__pycache__", "*.zip"))
        (gen / "milp").mkdir()
        shutil.copy2(MILP / "scripts/make_milp_tiny.py", gen / "milp/make_milp_tiny.py")
        driver = work / "driver.py"
        driver.write_text(DRIVER, encoding="utf-8")
        run([sys.executable, "-X", "utf8", "-B", str(driver), str(gen), "benchmark", bench_mode, str(work / "out")])
        run([sys.executable, "-X", "utf8", "-B", str(driver), str(gen), "tiny", tiny_mode])
        out, tiny = work / "out", gen / "benchmark/milp_tiny"

        ok = True
        ext = REPO / "runtime/instance_generator/benchmark"
        ok &= compare("extension set (runtime/.../klevel_ext)", folder(ext / "klevel_ext"), out / "klevel_ext")
        ok &= compare("smoke-test instance (runtime/.../calib)", folder(ext / "calib"), out / "calib")
        for name in ("calib", "scale", "esicup"):
            ok &= compare("broad benchmark, %s" % name, folder(EB / name), out / name)
        ok &= compare("long-budget follow-up instances",
                      folder(REPO / "experiments/STORM_long_budget_followup_20261013/instances/long"),
                      out / "klevel_ext")
        with zipfile.ZipFile(REPO / "instance_generator/benchmark_milp.zip") as z:
            members = [(Path(n).name, z.read(n)) for n in z.namelist() if n.endswith(".json")]
        ok &= compare("milp set (benchmark_milp.zip)", members, out / "milp")
        ok &= compare("tiny MILP set (STORM_exact_MILP_comparison_20260828/instances_tiny)",
                      folder(MILP / "instances_tiny"), tiny)
        for label, a_path, b_path in (
                ("instance_generator/manifest.csv", REPO / "instance_generator/manifest.csv", out / "manifest.csv"),
                ("instances_tiny/manifest_tiny.csv", MILP / "instances_tiny/manifest_tiny.csv",
                 tiny / "manifest_tiny.csv")):
            if a_path.read_bytes() == b_path.read_bytes():
                print("MATCH  %s identical" % label)
            else:
                print("DIFF   %s differs" % label)
                ok = False
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
