"""
Extract the calibration statistics used by generator.py from the 40
competition training instances (prob_1..prob_40).

The constants baked into generator.py (NVERT_DIST, WORKLOAD_LOGN, PROC_RANGE,
PRISM_FRAC_DEFAULT, overhang ratio quantiles, WEIGHTS_POOL, bay dimension
ranges) were produced by this script, so the calibration is fully
reproducible from the raw data.

Usage:  python extract_calibration.py <train_dir> [out_json]
"""

import glob
import json
import math
import os
import statistics
import sys
from collections import Counter


def signed_area(poly):
    s = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def quantile(v, p):
    s = sorted(v)
    return s[min(int(p * len(s)), len(s) - 1)]


def main(train_dir, out_json="calibration_stats.json"):
    files = sorted(glob.glob(os.path.join(train_dir, "prob_*.json")),
                   key=lambda s: int(s.split("_")[-1].split(".")[0]))
    pooled = dict(workload=[], proc_S=[], proc_L=[], slack_frac=[], nvert=[],
                  ratio=[], prism=0, trans=0, aspect=[])
    per_inst = []
    for f in files:
        d = json.load(open(f))
        idx = int(d["name"].split("_")[1])
        regime = "S" if idx <= 20 else "L"      # observed dwell regimes
        blocks = d["blocks"]
        for b in blocks:
            pooled["workload"].append(b["workload"])
            pooled["proc_" + regime].append(b["processing_time"])
            slack = b["due_date"] - b["release_time"] - b["processing_time"]
            pooled["slack_frac"].append(slack / b["processing_time"])
            base = b["shape"][0]["layers"][0]
            pooled["nvert"].append(len(base))
            xs = [p[0] for p in base]
            ys = [p[1] for p in base]
            w_, h_ = max(xs) - min(xs), max(ys) - min(ys)
            pooled["aspect"].append(max(w_, h_) / max(min(w_, h_), 1e-9))
            lays = b["shape"][0]["layers"]
            for i in range(1, len(lays)):
                pooled["trans"] += 1
                if lays[i] == lays[i - 1]:
                    pooled["prism"] += 1
                else:
                    a1 = abs(signed_area(lays[i]))
                    a0 = abs(signed_area(lays[i - 1]))
                    pooled["ratio"].append(a1 / max(a0, 1e-9))
        per_inst.append(dict(
            name=d["name"], regime=regime, nbays=len(d["bays"]),
            bays=[(bb["width"], bb["height"]) for bb in d["bays"]],
            nblocks=len(blocks),
            horizon=max(b["due_date"] for b in blocks),
            weights=[d["weights"]["w1"], d["weights"]["w2"], d["weights"]["w3"]]))

    lg = [math.log(max(w, 1)) for w in pooled["workload"]]
    r = pooled["ratio"]
    sf = pooled["slack_frac"]
    calib = dict(
        nvert_dist=dict(Counter(pooled["nvert"])),
        workload_lognormal=dict(mu=statistics.mean(lg),
                                sigma=statistics.stdev(lg), max_clip=1900),
        proc=dict(S=[min(pooled["proc_S"]), max(pooled["proc_S"])],
                  L=[min(pooled["proc_L"]), max(pooled["proc_L"])]),
        slack_frac=dict(med=statistics.median(sf), q90=quantile(sf, 0.9),
                        maxv=max(sf)),
        prism_frac=pooled["prism"] / pooled["trans"],
        ratio_quantiles={str(p): quantile(r, p)
                         for p in (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)},
        aspect=dict(med=statistics.median(pooled["aspect"]),
                    q90=quantile(pooled["aspect"], 0.9)),
        weights_pool=sorted({tuple(pi["weights"]) for pi in per_inst}),
        bay_dims=dict(w_lo=32, w_hi=179, h_lo=15, h_hi=29),
        per_instance=per_inst,
    )
    json.dump(calib, open(out_json, "w"), indent=1, ensure_ascii=False)
    print("saved", out_json)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "train",
         sys.argv[2] if len(sys.argv) > 2 else "calibration_stats.json")
