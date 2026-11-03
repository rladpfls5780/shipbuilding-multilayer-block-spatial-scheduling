"""Effect of the rounding of the implemented K2 on the reported Full-K2 comparisons (Appendix C).

    python reproduce/k2_rounding_effects.py [--schedules]

The instances whose K2 masks the rounding changed, and the blocks with missing cells, are read from
reproduce/k2_rounding_check/k2_mask_inclusion.json (reproduce/k2_mask_inclusion.py).
  (1) Sensitivity: the Full-K2 contrasts of Tables 5 and 6 are recomputed from the archived run-level records on all
      instances and without the changed instances: instance medians over seeds, median over instances, stratified
      bootstrap 95% CI (except for LB600, whose original bootstrap settings differ), better/equal/worse counts, and
      the exact Wilcoxon signed-rank test, as in analyze_e9.py and analyze_eb.py (same strata and bootstrap seeds).
      The medians and better/equal/worse counts on all instances must equal the published ones; all recomputed fields
      must equal the archived output.
  (2) With --schedules: every stored final K2 schedule of the instances with missing cells is re-checked (broad
      benchmark, 600-s follow-up, and the post hoc reruns of experiments/STORM_EA_full_only_mechanism_20261007; the
      main extension-set runs did not store schedules).  Where the block with missing cells is placed in an
      orientation with missing cells, it is removed and its scheduled position is tested against the fields of all
      other blocks (State.feasible_positions, Boolean-array path, as in ra4_opportunity.py) under unrounded K2 and under
      Full.  The collision relation is symmetric, so this covers every pair of blocks that the rounding can affect.
The check passes when the recomputed values equal the archived ones (k2_rounding_sensitivity.json and, with
--schedules, k2_stored_schedules.json) and the values on all instances equal the published ones.
"""
import argparse
import glob
import json
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
E = REPO / "experiments"
OUT = REPO / "reproduce/k2_rounding_check"
sys.path.insert(0, str(E / "STORM_E9_unified_depth_checking_20261001"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_e9 as A  # noqa: E402  (statistics helpers and the experiment_common package)

E9 = E / "STORM_E9_unified_depth_checking_20261001/results/e9_main_depth_x_scan_strict180.jsonl"
EB = E / "STORM_EB_broad_complete_config_20261007"
LB = E / "STORM_long_budget_followup_20261013/runs/long_600/results"
EA = E / "STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180_blocks"
REPS = 100000
# published values (Table 5 and Table 6): median gain (two decimals) and better / equal / worse
PUBLISHED = {"E9_P1_packed": (3.62, [40, 0, 0]), "E9_S2a_sparse": (3.68, [38, 0, 2]),
             "E9_S2b_boolean": (1.85, [25, 0, 15]), "E9_P2_interaction_boolean": (1.48, [28, 0, 12]),
             "E9_S1_interaction_sparse": (0.18, [24, 0, 16]), "EB_changed": (2.71, [46, 1, 8]),
             "EB_changed_OGC": (1.02, [4, 1, 2]), "LB600": (3.92, [23, 0, 1])}
EXPECTED_SCHEDULES = {"broad benchmark": 40, "600-s follow-up": 15, "post hoc reruns (EA)": 20}
EXPECTED_MASK_SETS = {"extension": 40, "OGC": 40, "calib": 20, "scale": 20, "esicup": 24}


def load(path):
    by = {}
    for line in open(path, encoding="utf-8"):
        if line.strip():
            r = json.loads(line)
            by[(r.get("label") or r["instance"].rsplit(".", 1)[0], r["arm"], int(r["seed"]))] = r
    return by


def obj(by, lab, arm, seed):
    r = by.get((lab, arm, seed))
    return float(r["objective"]) if r and r.get("ok") is True and r.get("feasible") is True else None


def gain(by, ref, comp="Full_packed"):
    def fn(lab, seed):  # 100 (Z_ref - Z_comp) / Z_ref; 0 if both are 0, undefined if only Z_ref is 0 (analyze_eb.py)
        zr, zc = obj(by, lab, ref, seed), obj(by, lab, comp, seed)
        if zr is None or zc is None or (zr == 0 and zc != 0):
            return None
        return 0.0 if zr == 0 else A.relative(zr, zc, "percent")
    return fn


def interaction(by, ref):
    def fn(lab, seed):
        v = {}
        for rep in ("K2", "Full"):
            zr, zp = obj(by, lab, "%s_%s" % (rep, ref), seed), obj(by, lab, "%s_packed" % rep, seed)
            if zr is None or zp is None:
                return None
            v[rep] = A.relative(zr, zp, "percent")
        return v["Full"] - v["K2"]
    return fn


def contrast(labels, seeds, fn, strata, boot_seed, min_seeds):
    per = {}
    for lab in labels:
        vals = [v for v in (fn(lab, s) for s in seeds) if v is not None]
        if len(vals) >= min_seeds:
            per[lab] = statistics.median(vals)
    keys = [l for l in labels if l in per]
    s = A.summarize([per[l] for l in keys], [strata(l) for l in keys], REPS, boot_seed)
    return {"n": s["n_instances"], "median": s["median"], "ci": s["bootstrap_95_ci"], "wtl": s["wins_ties_losses"],
            "p": s["exact_wilcoxon_two_sided_p"]}


def sensitivity(changed):
    res = {}
    by = load(E9)
    labels = sorted({k[0] for k in by})
    seeds = list(range(1, 21))
    s0 = 20261001  # e9_manifest.json: bootstrap_seed; offsets of analyze_e9.analyze
    specs = {"E9_P1_packed": (gain(by, "K2_packed"), 0), "E9_P2_interaction_boolean": (interaction(by, "boolean"), 10),
             "E9_S1_interaction_sparse": (interaction(by, "sparse"), 20),
             "E9_S2a_sparse": (gain(by, "K2_sparse", "Full_sparse"), 30),
             "E9_S2b_boolean": (gain(by, "K2_boolean", "Full_boolean"), 40)}
    for name, (fn, off) in specs.items():
        for tag, labs in (("all", labels), ("without_changed", [l for l in labels if l not in changed])):
            res.setdefault(name, {})[tag] = contrast(labs, seeds, fn, A.main_stratum, s0 + off, 10)
    man = json.loads((EB / "eb_manifest.json").read_text(encoding="utf-8"))
    inst = {i["label"]: i for i in man["instances"]}
    by = load(EB / "results/eb_broad_complete_strict180.jsonl")
    s0, ms = man["analysis"]["bootstrap_seed"], man["analysis"]["min_valid_seeds_per_instance"]
    pop = [i["label"] for i in man["instances"] if i["geometry"] == "changed"]
    seeds = list(range(1, 11))
    for tag, labs in (("all", pop), ("without_changed", [l for l in pop if l not in changed])):
        res.setdefault("EB_changed", {})[tag] = contrast(labs, seeds, gain(by, "K2_packed"),
                                                         lambda l: inst[l]["set"], s0, ms)
        res.setdefault("EB_changed_OGC", {})[tag] = contrast([l for l in labs if inst[l]["set"] == "OGC"], seeds,
                                                             gain(by, "K2_packed"), lambda l: "OGC", s0 + 10, ms)
    by = load(LB / "v45_long_600.jsonl")
    labels = sorted({k[0] for k in by})
    seeds = sorted({k[2] for k in by})
    for tag, labs in (("all", labels), ("without_changed", [l for l in labels if l not in changed])):
        res.setdefault("LB600", {})[tag] = contrast(labs, seeds, gain(by, "K2_packed"), A.main_stratum, 0, 3)
        res["LB600"][tag].pop("ci")  # the follow-up's own bootstrap settings differ; the CI is not used here
    return res


def stored_schedules(missing):
    import k2_mask_inclusion as M
    solver = M.solver

    def parse(solution):  # as analyze_ea.parse_solution
        rec = {}
        for t, ops in solution["operations"].items():
            for op in ops:
                item = rec.setdefault(op["block_id"], [None] * 6)
                if op["type"] == "ENTRY":
                    item[:5] = [op["bay_id"], int(round(op.get("x", 0))), int(round(op.get("y", 0))),
                                op.get("orient_idx", 0), int(t)]
                elif op["type"] == "EXIT":
                    item[5] = int(t)
        return {b: tuple(v) for b, v in rec.items()}

    class Geometry:  # as analyze_ea.Geometry
        def __init__(self, prob):
            for k, v in M.SETTINGS.items():
                setattr(solver, k, v)
            self.prob, self.multi, self.single = prob, solver.preprocess(prob), {}

        def record(self, bid, oi):
            info = self.multi[bid]
            if oi in info.orient_ids:
                return info, info.orient_ids.index(oi), False
            if (bid, oi) not in self.single:
                blk = {k: v for k, v in self.prob["blocks"][bid].items() if k != "shape"}
                blk["shape"] = [self.prob["blocks"][bid]["shape"][oi]]
                one = {"bays": self.prob["bays"], "weights": self.prob.get("weights", {}), "blocks": [blk]}
                self.single[(bid, oi)] = solver.preprocess(one)[0]
            return self.single[(bid, oi)], 0, True

    def accepted(geom, sched, bid):
        blocks, opos = list(geom.multi), {}
        st = solver.State(geom.prob, blocks)
        for b in sorted(sched, key=lambda b: (sched[b][4], b)):
            bay, x, y, oi, entry, ex = sched[b]
            info, k, single = geom.record(b, oi)
            if single:
                blocks[b] = info
            opos[b] = k
            st.add(b, bay, x, y, k, entry, ex)
        bay, x, y, oi, entry, ex = sched[bid]
        st.remove(bid)
        st.ensure_T(ex)
        o = blocks[bid].orients[opos[bid]]
        solver._ensure_packed(o)
        solver._USE_NUMBA = False
        pos = st.feasible_positions(bay, o, entry, ex, limit=0)
        return pos is not None and any(int(a) == x and int(c) == y for a, c in zip(*pos))

    files = {p.stem: p for p in (REPO / "runtime/instance_generator/benchmark/klevel_ext").glob("X_*.json")}
    for s in ("calib", "scale", "esicup"):
        files.update({p.stem: p for p in (EB / "instances" / s).glob("*.json")})
    sources = (("broad benchmark", EB / "results/eb_broad_complete_strict180_blocks",
                EB / "results/eb_broad_complete_strict180.jsonl"),
               ("600-s follow-up", LB / "v45_long_600_blocks", LB / "v45_long_600.jsonl"),
               ("post hoc reruns (EA)", EA,
                E / "STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180.jsonl"))
    expected, seen = {}, {src: set() for src, _, _ in sources}
    for src, _, records in sources:
        ids = []
        for line in records.open(encoding="utf-8"):
            if not line.strip():
                continue
            row = json.loads(line)
            lab = row.get("label") or row["instance"].rsplit(".", 1)[0]
            if (lab in missing and row.get("arm") == "K2_packed" and row.get("ok") is True and
                    row.get("feasible") is True and row.get("schedule_kept") is True):
                ids.append("%s|seed%02d" % (lab, int(row["seed"])))
        if len(ids) != len(set(ids)):
            raise RuntimeError("duplicate K2 run record in %s" % records)
        expected[src] = set(ids)
    out = {src: {"schedules": 0, "with_affected_orientation": 0, "rejected_exact_K2": 0,
                 "rejected_Full": 0, "runs": []} for src, _, _ in sources}
    for name in sorted(missing):
        if name not in files:
            continue  # OGC instances need --ogc-train; none has missing cells in the archived output
        prob = json.loads(files[name].read_text(encoding="utf-8"))
        geoms = {"unrounded_K2": Geometry(M.k2_exact(prob)), "Full": Geometry(prob)}
        affected = {}
        for m in missing[name]:
            affected.setdefault(m["block"], set()).add(m["orientation"])
        for src, folder, _ in sources:
            for path in sorted(glob.glob(str(folder / ("%s__seed*.json" % name)))):
                for e in json.load(open(path, encoding="utf-8")):
                    if e.get("row", {}).get("arm") != "K2_packed":
                        continue
                    row = e["row"]
                    run_id = "%s|seed%02d" % (row.get("label") or name, int(row["seed"]))
                    if run_id in seen[src]:
                        raise RuntimeError("duplicate stored K2 schedule: %s / %s" % (src, run_id))
                    if Path(path).stem != run_id.replace("|", "__"):
                        raise RuntimeError("stored schedule filename disagrees with its record: %s" % path)
                    seen[src].add(run_id)
                    sol = e.get("solution") or (e.get("sidecar") or {}).get("solution")
                    sched = parse(sol)
                    rec = out[src]
                    rec["schedules"] += 1
                    hits = [b for b, oris in affected.items() if b in sched and sched[b][3] in oris]
                    rec["with_affected_orientation"] += bool(hits)
                    rejected_unrounded, rejected_full = 0, 0
                    for b in hits:
                        rejected_unrounded += not accepted(geoms["unrounded_K2"], sched, b)
                        rejected_full += not accepted(geoms["Full"], sched, b)
                    rec["rejected_exact_K2"] += rejected_unrounded
                    rec["rejected_Full"] += rejected_full
                    rec["runs"].append({"id": run_id, "solution_sha256": row.get("solution_sha256"),
                                        "affected_orientation": bool(hits),
                                        "rejected_unrounded_K2": rejected_unrounded,
                                        "rejected_Full": rejected_full})
    for src in expected:
        if seen[src] != expected[src]:
            missing_ids, extra_ids = sorted(expected[src] - seen[src]), sorted(seen[src] - expected[src])
            raise RuntimeError("stored K2 schedule ledger differs for %s; missing=%s extra=%s" %
                               (src, missing_ids, extra_ids))
        out[src]["runs"].sort(key=lambda r: r["id"])
    return out


def same(a, b):
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) or isinstance(b, float):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return a == b


def atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, indent=1) + "\n")
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--schedules", action="store_true", help="also re-check the stored K2 schedules (several minutes)")
    ap.add_argument("--write", action="store_true", help="write the archived output (maintainers only)")
    a = ap.parse_args()
    inc_path = OUT / "k2_mask_inclusion.json"
    if not inc_path.is_file():
        print("FAIL   mask-inclusion archive is missing:", inc_path.relative_to(REPO).as_posix())
        return 1
    inc = json.loads(inc_path.read_text(encoding="utf-8")).get("sets", {})
    if set(inc) != set(EXPECTED_MASK_SETS) or any(
            inc[s].get("instances") != n for s, n in EXPECTED_MASK_SETS.items()):
        print("FAIL   mask-inclusion archive has incomplete sets or invalid instance counts")
        return 1
    changed = sorted(n for s in inc.values() for n in s["changed_instances"])
    missing = {n: v for s in inc.values() for n, v in s["missing_by_instance"].items()}
    totals = (len(set(changed)), len(missing), sum(s.get("missing_cells_k2", -1) for s in inc.values()),
              sum(s.get("missing_cells_exact_k2", -1) for s in inc.values()),
              sum(s.get("frame_differences", -1) for s in inc.values()))
    if totals != (14, 8, 48, 0, 0):
        print("FAIL   mask-inclusion archive does not contain the expected v1.0.2 totals:", totals)
        return 1
    ok = True
    sens = sensitivity(set(changed))
    for name, (med, wtl) in PUBLISHED.items():
        got = sens[name]["all"]
        if round(got["median"], 2) != med or got["wtl"] != wtl:
            ok = False
            print("%s on all instances differs from the published value: %.2f %s" % (name, got["median"], got["wtl"]))
    for name, v in sens.items():
        w = v["without_changed"]
        print("%-26s all %.2f%% %s p=%.2g | changed instances left out: %d | %.2f%% %s p=%.2g"
              % (name, v["all"]["median"], v["all"]["wtl"], v["all"]["p"], v["all"]["n"] - w["n"], w["median"],
                 w["wtl"], w["p"]))
    results = {"sensitivity": (OUT / "k2_rounding_sensitivity.json", {"changed_instances": changed, "contrasts": sens})}
    if a.schedules:
        sched = stored_schedules(missing)
        if set(sched) != set(EXPECTED_SCHEDULES):
            ok = False
            print("stored-schedule sources are incomplete; expected:", ", ".join(EXPECTED_SCHEDULES))
        for src, v in sched.items():
            print("%-21s %d stored K2 schedules, %d with the block in an orientation with missing cells; rejected "
                  "under unrounded K2 %d, under Full %d" % (src, v["schedules"], v["with_affected_orientation"],
                                                         v["rejected_exact_K2"], v["rejected_Full"]))
            ok &= v["rejected_exact_K2"] == 0 and v["rejected_Full"] == 0
            if src in EXPECTED_SCHEDULES and v["schedules"] != EXPECTED_SCHEDULES[src]:
                ok = False
                print("%s has %d schedules; expected %d" % (src, v["schedules"], EXPECTED_SCHEDULES[src]))
        results["schedules"] = (OUT / "k2_stored_schedules.json", {"instances": sorted(missing), "sources": sched})
    for key, (path, value) in results.items():
        if not a.write and not same(json.loads(path.read_text(encoding="utf-8")), json.loads(json.dumps(value))):
            ok = False
            print("%s DIFFERENT from %s" % (key, path.name))
    if a.write and ok:
        OUT.mkdir(parents=True, exist_ok=True)
        for path, value in results.values():
            atomic_json(path, value)
            print("wrote", path.relative_to(REPO).as_posix())
    elif a.write:
        print("FAIL   refusing to replace archived outputs because a check failed or inputs are incomplete")
    print("%s  K2 rounding: published contrasts reproduced; conclusions without the changed instances as archived%s"
          % ("MATCH" if ok else "FAIL ", "; stored K2 schedules feasible under unrounded K2 and Full"
             if a.schedules else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
