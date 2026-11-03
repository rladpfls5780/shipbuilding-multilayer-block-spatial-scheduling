"""Check the mask inclusion on which the proof of Proposition 1 rests, for unrounded and implemented K2.

    python reproduce/k2_mask_inclusion.py [--ogc-train DIR] [--jobs N]

Proposition 1 concerns the unrounded K2 transformation: the lowest layer is kept and the upper layers are merged into
their union (its convex hull where the union is not a simple polygon).  The implemented transform (k2 in
transforms.py) also rounds the vertex coordinates of the merged layer to four decimal places, which can move its
boundary slightly inward or outward.  For every block and orientation of every instance used in the search
experiments (the 40 extension instances and the 104 broad-benchmark instances), this script builds the layer masks
with the solver's own preprocessing at the settings of the search experiments (runtime/YR_16/solver.py, preprocess;
R = 2, K-level masks with _KLVL = 1 and _KMAX = 6, as in e9_manifest.json) for
    Full         the original instance,
    K2           the instance transformed by transforms.apply_transform(prob, "k2") (rounded, as in the runs), and
    unrounded K2 the same numerical transform without the four-decimal rounding,
and counts
  (1) missing cells: 1-cells of the Full mask of level h that are 0 in the K2 mask of level min(h, 1) at the same
      block-local cell (the inclusion used in the proofs of Proposition 1 and Lemma 1),
  (2) cells in which the masks of K2 and unrounded K2 differ, and the instances in which they differ (changed), and
  (3) differences of bounding box or raster frame, which would change the admissible position ranges.
It also reports the largest area of an original upper layer outside the stored merged layer and outside the exact
merged layer (polygon differences with a 1e-9 m snapping grid), and the largest area that an original layer covers
inside a missing cell.  The extension, calibration (OGC-like), scale, and ESICUP-derived sets are in this repository;
the OGC row needs the 40 OGC 2026 training instances (--ogc-train) and is otherwise taken from the archived output
reproduce/k2_rounding_check/k2_mask_inclusion.json.  The check passes when unrounded K2 has no missing
cell, no frame differs, and the recomputed counts and instance lists equal the archived ones.
"""
import argparse
import concurrent.futures
import copy
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import shapely

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime/YR_16"))
sys.path.insert(0, str(REPO / "runtime/instance_generator/bitpack_ablation_20260904"))
import solver  # noqa: E402
import transforms  # noqa: E402

OUT = REPO / "reproduce/k2_rounding_check"
ARCHIVE = OUT / "k2_mask_inclusion.json"
EB = REPO / "experiments/STORM_EB_broad_complete_config_20261007/instances"
EXT = REPO / "runtime/instance_generator/benchmark/klevel_ext"
SETTINGS = {"_RES": 2, "_NEST": True, "_KLVL": 1, "_KMAX": 6}  # execution settings of e9_manifest.json
ORDER = ("extension", "OGC", "calib", "scale", "esicup")
EXPECTED_INSTANCES = {"extension": 40, "OGC": 40, "calib": 20, "scale": 20, "esicup": 24}
GRID = 1e-9  # m; snapping grid of the polygon differences (robust overlay)
COUNTS = ("instances", "instances_3plus_layers", "orientations", "full_cells", "missing_cells_k2",
          "missing_cells_exact_k2", "cells_removed_by_rounding", "cells_added_by_rounding", "frame_differences")
AREAS = ("max_area_outside_stored_m2", "max_area_outside_exact_m2", "max_layer_area_in_missing_cell_m2")


def k2_exact(prob):
    """transforms.apply_transform(prob, "k2") without rounding (round(x, 17) returns x)."""
    out = copy.deepcopy(prob)
    for blk in out["blocks"]:
        for shp in blk["shape"]:
            layers = shp["layers"]
            if len(layers) > 2:
                shp["layers"] = [list(layers[0]), transforms._hull_union(layers[1:], dp=17)]
    return out


def masks(prob):
    """{(block, orientation): OrientInfo}; one pseudo-block per orientation, so that none is de-duplicated."""
    for k, v in SETTINGS.items():
        setattr(solver, k, v)
    flat, keys = {"blocks": [], "bays": prob["bays"]}, []
    for b, blk in enumerate(prob["blocks"]):
        for o, shp in enumerate(blk["shape"]):
            nb = {k: v for k, v in blk.items() if k != "shape"}
            nb["shape"] = [shp]
            flat["blocks"].append(nb)
            keys.append((b, o))
    return {key: (bi.orients[0] if bi.orients else None) for key, bi in zip(keys, solver.preprocess(flat))}


def cells(o, h):
    r, c = np.nonzero(o.mlv[h])
    return set(zip((c + o.ox).tolist(), (r + o.oy).tolist()))  # (u, v)


def frame(o):
    return None if o is None else (o.ox, o.oy, o.mask.shape, tuple(o.bbox))


def check_instance(path):
    path = Path(path)
    prob = json.loads(path.read_text(encoding="utf-8"))
    st = dict.fromkeys(COUNTS, 0)
    st.update(dict.fromkeys(AREAS, 0.0))
    st["instances"] = 1
    st["orientations"] = sum(len(b["shape"]) for b in prob["blocks"])
    detail = {"missing": [], "changed_orientations": 0}
    if not any(len(s["layers"]) > 2 for b in prob["blocks"] for s in b["shape"]):
        st["full_cells"] = sum(int(o.mlv[h].sum()) for o in masks(prob).values() if o is not None
                               for h in range(len(o.mlv)))
        return path.stem, st, detail  # K2 and unrounded K2 equal Full
    st["instances_3plus_layers"] = 1
    tprob, eprob = transforms.apply_transform(prob, "k2"), k2_exact(prob)
    full, k2, ek2 = masks(prob), masks(tprob), masks(eprob)
    for (b, o), fo in full.items():
        ko, eo = k2[(b, o)], ek2[(b, o)]
        if not frame(fo) == frame(ko) == frame(eo):
            st["frame_differences"] += 1
        if fo is None:
            continue
        for h in range(len(fo.mlv)):
            fc = cells(fo, h)
            st["full_cells"] += len(fc)
            miss = sorted(fc - cells(ko, min(h, 1)))
            st["missing_cells_k2"] += len(miss)
            st["missing_cells_exact_k2"] += len(fc - cells(eo, min(h, 1)))
            if miss:
                detail["missing"].append({"block": b, "orientation": o, "level": h, "cells": [list(c) for c in miss]})
        changed = False
        for h in range(len(ko.mlv)):
            a, e = cells(ko, h), cells(eo, h)
            st["cells_added_by_rounding"] += len(a - e)
            st["cells_removed_by_rounding"] += len(e - a)
            changed |= a != e
        detail["changed_orientations"] += changed
        layers = prob["blocks"][b]["shape"][o]["layers"]
        if len(layers) > 2:
            polys = [solver._layer_poly(l) for l in layers]
            stored = solver._layer_poly(tprob["blocks"][b]["shape"][o]["layers"][1])
            exact = solver._layer_poly(eprob["blocks"][b]["shape"][o]["layers"][1])
            for p in polys[1:]:
                if p is None:
                    continue
                st["max_area_outside_stored_m2"] = max(st["max_area_outside_stored_m2"],
                                                       float(shapely.difference(p, stored, grid_size=GRID).area))
                st["max_area_outside_exact_m2"] = max(st["max_area_outside_exact_m2"],
                                                      float(shapely.difference(p, exact, grid_size=GRID).area))
    R = float(SETTINGS["_RES"])
    for m in detail["missing"]:
        polys = [solver._layer_poly(l) for l in prob["blocks"][m["block"]]["shape"][m["orientation"]]["layers"]]
        for u, v in m["cells"]:
            box = shapely.box(u / R, v / R, (u + 1) / R, (v + 1) / R)
            st["max_layer_area_in_missing_cell_m2"] = max(
                [st["max_layer_area_in_missing_cell_m2"]] + [float(p.intersection(box).area) for p in polys[1:]])
    return path.stem, st, detail


def check_set(files, jobs):
    if jobs > 1:
        with concurrent.futures.ProcessPoolExecutor(jobs) as ex:
            results = list(ex.map(check_instance, files))
    else:
        results = [check_instance(p) for p in files]
    tot = dict.fromkeys(COUNTS, 0)
    tot.update(dict.fromkeys(AREAS, 0.0))
    changed, missing = [], {}
    for name, st, detail in results:
        for k in COUNTS:
            tot[k] += st[k]
        for k in AREAS:
            tot[k] = max(tot[k], st[k])
        if detail["changed_orientations"]:
            changed.append(name)
        if detail["missing"]:
            missing[name] = detail["missing"]
    tot["changed_instances"] = sorted(changed)
    tot["missing_by_instance"] = missing
    return tot


def same(a, b):
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) or isinstance(b, float):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b)) + 1e-15
    return a == b


def atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, indent=1) + "\n")
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ogc-train", help="folder with the OGC 2026 training instances prob_1.json ... prob_40.json")
    ap.add_argument("--jobs", type=int, default=1, help="worker processes (default 1)")
    ap.add_argument("--write", action="store_true", help="write the archived output (maintainers only)")
    a = ap.parse_args()
    sets = {"extension": sorted(EXT.glob("X_*.json"))}
    for s in ("calib", "scale", "esicup"):
        sets[s] = sorted((EB / s).glob("*.json"))
    if a.ogc_train:
        sets["OGC"] = sorted(Path(a.ogc_train).glob("prob_*.json"), key=lambda p: int(p.stem.split("_")[1]))
    if a.write and not a.ogc_train:
        print("FAIL   --write requires --ogc-train so the archive cannot be replaced with an incomplete result")
        return 1
    if not a.write:
        if not ARCHIVE.is_file():
            print("FAIL   archived result is missing:", ARCHIVE.relative_to(REPO).as_posix())
            return 1
        archived = json.loads(ARCHIVE.read_text(encoding="utf-8")).get("sets", {})
        if set(archived) != set(ORDER):
            print("FAIL   archived result must contain exactly these sets:", ", ".join(ORDER))
            return 1
        bad = [lab for lab in ORDER if archived[lab].get("instances") != EXPECTED_INSTANCES[lab]]
        if bad:
            print("FAIL   archived instance counts are invalid for:", ", ".join(bad))
            return 1
    else:
        archived = {}
    ok, used = True, {}
    for lab in ORDER:
        if lab not in sets:
            if lab in archived and not a.write:
                print("%-9s from the archived output (needs --ogc-train)" % lab)
                used[lab] = archived[lab]
            else:
                print("%-9s not available (needs --ogc-train)" % lab)
                ok = False
            continue
        if len(sets[lab]) != EXPECTED_INSTANCES[lab]:
            print("%-9s expected %d instance files, found %d" %
                  (lab, EXPECTED_INSTANCES[lab], len(sets[lab])))
            ok = False
        st = check_set(sets[lab], a.jobs)
        used[lab] = st
        if not a.write:
            if not same(st, archived[lab]):
                ok = False
                print("%-9s DIFFERENT from the archived output" % lab)
        print("%-9s %3d instances: missing cells %d (K2) and %d (unrounded K2) among %d Full cells; rounding removed %d and "
              "added %d cells in %d instances; %d frame differences"
              % (lab, st["instances"], st["missing_cells_k2"], st["missing_cells_exact_k2"], st["full_cells"],
                 st["cells_removed_by_rounding"], st["cells_added_by_rounding"], len(st["changed_instances"]),
                 st["frame_differences"]))
    if len(used) == len(ORDER):
        tot = {k: sum(v[k] for v in used.values()) for k in COUNTS}
        tot.update({k: max(v[k] for v in used.values()) for k in AREAS})
        print("all       %d instances: missing cells %d (K2, in %d instances) and %d (unrounded K2); rounding changed the K2 "
              "masks of %d instances; %d frame differences; upper-layer area outside the stored merged layer at most "
              "%.2e m2 (exact merged layer %.1e m2); original-layer area inside a missing cell at most %.2e m2"
              % (tot["instances"], tot["missing_cells_k2"], sum(len(v["missing_by_instance"]) for v in used.values()),
                 tot["missing_cells_exact_k2"], sum(len(v["changed_instances"]) for v in used.values()),
                 tot["frame_differences"], tot["max_area_outside_stored_m2"], tot["max_area_outside_exact_m2"],
                 tot["max_layer_area_in_missing_cell_m2"]))
        ok &= tot["missing_cells_exact_k2"] == 0 and tot["frame_differences"] == 0
    if a.write and ok and len(used) == len(ORDER):
        OUT.mkdir(parents=True, exist_ok=True)
        meta = {"script": "reproduce/k2_mask_inclusion.py", "settings": SETTINGS, "snap_grid_m": GRID,
                "solver_md5": hashlib.md5((REPO / "runtime/YR_16/solver.py").read_bytes()).hexdigest(),
                "transforms_md5": hashlib.md5(Path(transforms.__file__).read_bytes()).hexdigest(),
                "shapely": shapely.__version__, "numpy": np.__version__}
        atomic_json(ARCHIVE, {"meta": meta, "sets": used})
        print("wrote", ARCHIVE.relative_to(REPO).as_posix())
    elif a.write:
        print("FAIL   refusing to replace the archive because the recomputation is incomplete or differs")
    print("%s  K2 mask inclusion: unrounded K2 has no missing cell; the implemented K2 as archived" %
          ("MATCH" if ok else "FAIL "))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
