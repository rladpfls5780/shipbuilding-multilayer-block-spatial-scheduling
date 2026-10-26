"""Recompute Table 2 of the article (characteristics of the instance collections) from the
instance files and compare it with the published values.

    python reproduce/table2_instance_characteristics.py [--ogc-train DIR]

The OGC row needs the 40 OGC 2026 training instances, which are distributed by the organizers;
without --ogc-train it is skipped.  Features follow the note to Table 2: the layers of the first
listed orientation of each block, overhang when the part of an upper layer outside the layer below
has an area above 0.01 m2, and plan-view load as the union area of all layers times the processing
duration, summed over blocks, divided by the total bay area times the latest due date.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

from shapely.geometry import Polygon
from shapely.ops import unary_union

REPO = Path(__file__).resolve().parents[1]
EB = REPO / "experiments/STORM_EB_broad_complete_config_20261007/instances"
EXT = REPO / "runtime/instance_generator/benchmark/klevel_ext"

# published Table 2: instances, blocks, bays, latest due date (days), max layers,
# >=3 layers (%), overhang pairs (%), plan-view load median [min, max]
PUBLISHED = {
    "OGC source": (40, "100–300", "2–5", "53–150", 4, 11.5, 42.8, (0.30, 0.14, 0.82)),
    "calib": (20, "100–300", "3–5", "41–109", 4, 14.0, 73.4, (0.44, 0.27, 0.71)),
    "scale": (20, "100–500", "2–5", "39–46", 4, 62.8, 74.9, (0.60, 0.55, 0.63)),
    "esicup": (24, "150", "3", "38–45", 4, 63.0, 51.3, (0.72, 0.56, 1.02)),
    "Extension, four-layer (d4)": (20, "150", "3", "40–46", 4, 60.9, 73.6, (0.81, 0.56, 1.22)),
    "Extension, six-layer (d6)": (20, "150", "3", "40–46", 6, 74.5, 71.8, (0.99, 0.63, 1.58)),
}


def span(values):
    lo, hi = min(values), max(values)
    return "%d" % lo if lo == hi else "%d–%d" % (lo, hi)


def characteristics(files):
    blocks = deep = pairs = over = 0
    n_blocks, n_bays, latest, loads, lmax = [], [], [], [], 0
    for f in files:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        num = 0.0
        for blk in d["blocks"]:
            layers = [Polygon(p).buffer(0) for p in blk["shape"][0]["layers"]]
            blocks += 1
            deep += len(layers) >= 3
            lmax = max(lmax, len(layers))
            for z in range(len(layers) - 1):
                pairs += 1
                over += layers[z + 1].difference(layers[z]).area > 0.01
            num += unary_union(layers).area * blk["processing_time"]
        due = max(b["due_date"] for b in d["blocks"])
        loads.append(num / (sum(b["width"] * b["height"] for b in d["bays"]) * due))
        n_blocks.append(len(d["blocks"]))
        n_bays.append(len(d["bays"]))
        latest.append(due)
    return (len(files), span(n_blocks), span(n_bays), span(latest), lmax,
            round(100 * deep / blocks, 1), round(100 * over / pairs, 1),
            tuple(round(x, 2) for x in (statistics.median(loads), min(loads), max(loads))))


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ogc-train", help="folder with prob_1.json ... prob_40.json")
    a = ap.parse_args()
    sets = {
        "calib": sorted((EB / "calib").glob("*.json")),
        "scale": sorted((EB / "scale").glob("*.json")),
        "esicup": sorted((EB / "esicup").glob("*.json")),
        "Extension, four-layer (d4)": sorted(EXT.glob("X_d4_*.json")),
        "Extension, six-layer (d6)": sorted(EXT.glob("X_d6_*.json")),
    }
    if a.ogc_train:
        sets = dict({"OGC source": sorted(Path(a.ogc_train).glob("prob_*.json"))}, **sets)
    ok = True
    for name in PUBLISHED:
        if name not in sets:
            print("%-28s SKIPPED (needs --ogc-train)" % name)
            continue
        got = characteristics(sets[name])
        match = got == PUBLISHED[name]
        ok &= match
        print("%-28s %-5s %s" % (name, "MATCH" if match else "DIFF", got))
        if not match:
            print("%-28s       published %s" % ("", PUBLISHED[name]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
