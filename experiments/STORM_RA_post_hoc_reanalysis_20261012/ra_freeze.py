"""Write ra_manifest.json: SHA-256 of the protocol and of every input (read only). Run once, before any analysis."""
import hashlib, json, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
PAPER = HERE.parent
ROOT = PAPER.parent
def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()
def sha_dir(d, pattern):
    h = hashlib.sha256()
    files = sorted(Path(d).glob(pattern))
    for p in files:
        h.update(p.name.encode()); h.update(sha(p).encode())
    return {"files": len(files), "sha256_of_names_and_hashes": h.hexdigest()}
RT = ROOT / "scratch" / "fairness_D_v43_smoke_runtime"
inputs = {
    "EB_runs": PAPER / "STORM_EB_broad_complete_config_20261007/results/eb_broad_complete_strict180.jsonl",
    "E9_main_runs": PAPER / "STORM_E9_unified_depth_checking_20261001/results/e9_main_depth_x_scan_strict180.jsonl",
    "E9_aux_runs": PAPER / "STORM_E9_unified_depth_checking_20261001/results/e9_aux_deep9_packed_strict180.jsonl",
    "E2_fixed_work": PAPER / "STORM_E2_E4_experiment_package_v1_20260904/results/e2_fixed_work.jsonl",
    "matched_kernel": PAPER / "STORM_matched_cellwise_kernel_20260909/matched_kernel.jsonl",
    "E4_diag_script": PAPER / "_work/rev31_20261011/e4_crane_diag/diag_e4_crane.py",
    "EA_analyze": PAPER / "STORM_EA_full_only_mechanism_20261007/analyze_ea.py",
    "EA_common": PAPER / "STORM_EA_full_only_mechanism_20261007/ea_common.py",
}
man = {"protocol": "RA-1.0", "frozen_at_local": time.strftime("%Y-%m-%d %H:%M:%S %z"),
       "protocol_sha256": sha(HERE / "protocol_RA.md"), "inputs": {}}
for k, p in inputs.items():
    man["inputs"][k] = {"path": str(p.relative_to(ROOT)), "sha256": sha(p)}
man["inputs"]["EA_blocks"] = sha_dir(PAPER / "STORM_EA_full_only_mechanism_20261007/results/ea_main_k2_full_strict180_blocks", "*.json")
man["inputs"]["EB_instances"] = {s: sha_dir(PAPER / "STORM_EB_broad_complete_config_20261007/instances" / s, "*.json") for s in ("OGC", "calib", "scale", "esicup")}
man["inputs"]["extension_instances"] = sha_dir(RT / "instance_generator/benchmark/klevel_ext", "X_*.json")
man["inputs"]["auxiliary_instances"] = sha_dir(ROOT / "결선 연습문제", "prob_*.json")
eng = list(RT.rglob("YR_16/solver.py"))
man["inputs"]["engine_candidates"] = [{"path": str(p.relative_to(ROOT)), "md5": hashlib.md5(p.read_bytes()).hexdigest()} for p in eng]
tr = RT / "instance_generator/bitpack_ablation_20260904/transforms.py"
man["inputs"]["transforms_runtime"] = {"path": str(tr.relative_to(ROOT)), "sha256": sha(tr)}
(HERE / "ra_manifest.json").write_text(json.dumps(man, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps(man, indent=1, ensure_ascii=False))
