#!/usr/bin/env python3
"""Diagnostic (read only): count blocks with d_i - p_i - r_i > 2*lambda, the only blocks
that the admission block of event_greedy() could ever withhold.  Fields and lambda are
taken exactly as the frozen solver takes them (Block.__init__: release_time, due_date,
processing_time; State.__init__: med_proc = sorted(p)[n // 2], lambda = max(3, int(0.2 * med_proc)))."""
import glob
import json
import sys
from pathlib import Path

rows = []
for pattern in sys.argv[1:]:
    for path in sorted(glob.glob(pattern)):
        prob = json.load(open(path))
        blocks = prob["blocks"]
        rel = [int(b["release_time"]) for b in blocks]
        due = [int(b["due_date"]) for b in blocks]
        proc = [int(b["processing_time"]) for b in blocks]
        med = sorted(proc)[len(proc) // 2]
        lam2 = 2 * max(3, int(0.2 * med))
        slack = [d - p - r for d, p, r in zip(due, proc, rel)]
        rows.append({"instance": str(Path(path).parent.name) + "/" + Path(path).stem,
                     "blocks": len(blocks), "two_lambda": lam2,
                     "can_be_non_urgent": sum(s > lam2 for s in slack),
                     "max_slack_at_release": max(slack)})
print(json.dumps(rows))
