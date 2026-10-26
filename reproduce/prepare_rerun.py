"""Set up a copy of the repository in which one experiment can be run again from empty output folders.

    python reproduce/prepare_rerun.py EXPERIMENT --workdir DIR --ogc-utils PATH/utils.py --ogc-train DIR

EXPERIMENT is one of E5, E8, E9, EA, EB (the time-limited search experiments).  The script builds DIR/project with the
folder layout of the original project and the organizer files in place (as ``verify_analyses.py --workdir`` does),
moves the archived outputs of the chosen experiment inside that copy to ``<experiment folder>/archived_outputs/``, and
prints the commands that run the experiment and its analysis.  The runners resume from the records they find in their
output folders; with the archived outputs moved aside they start a new run.  The repository itself is not modified,
and the archived outputs stay available for comparison.

A new run reproduces the protocol, not the archived run-level values: the searches are time-limited, so the objective
values depend on the hardware and its load.  Each run takes up to 180 s and six runs execute concurrently, so the
full runs take about 40 hours (E9, 4,800 runs), 35 hours (EB, 4,160), 6 hours (E5, 720), 4 hours (E8, 480), and
3.5 hours (EA, 400).  The runners of E9, EA, and EB also have a short ``dryrun`` mode that checks the set-up
without creating gates or records in ``results/``.
"""
import argparse
import os
import shlex
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # the repository is read only
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_analyses as V  # noqa: E402

RT = "scratch/fairness_D_v43_smoke_runtime/instance_generator/bitpack_ablation_20260904"
EXPERIMENTS = {
    "E9": ("STORM_E9_unified_depth_checking_20261001", [
        "run_e9.py dryrun --suite main --budget 60 --labels X_d4_oH_r35_s1 --seeds 1 --workers 1 --runtime-dir {rt}",
        "run_e9.py smoke --suite main --runtime-dir {rt}",
        "run_e9.py full --suite main --runtime-dir {rt}",
        "analyze_e9.py main"]),
    "EB": ("STORM_EB_broad_complete_config_20261007", [
        "run_eb.py dryrun --budget 60 --labels C_L_n100_s1 --seeds 1 --workers 1 --runtime-dir {rt}",
        "run_eb.py prepare --runtime-dir {rt}",
        "run_eb.py smoke --runtime-dir {rt}",
        "run_eb.py full --runtime-dir {rt}",
        "analyze_eb.py full"]),
    "EA": ("STORM_EA_full_only_mechanism_20261007", [
        "run_ea.py dryrun --budget 60 --labels X_d4_oH_r35_s1 --seeds 1 --workers 1 --runtime-dir {rt}",
        "run_ea.py smoke --runtime-dir {rt}",
        "run_ea.py full --runtime-dir {rt}",
        "analyze_ea.py full --runtime-dir {rt}"]),
    "E5": ("STORM_E5_sparse_endtoend_20260909", [
        "run_e5_sparse_endtoend.py smoke --runtime-dir {rt}",
        "run_e5_sparse_endtoend.py full --runtime-dir {rt}",
        "analyze_e5.py full"]),
    "E8": ("STORM_E8_compiled_reconstruction_20260911", [
        "run_e8_compiled_reconstruction.py smoke --runtime-dir {rt}",
        "analyze_e8.py smoke",
        "run_e8_compiled_reconstruction.py full --runtime-dir {rt}",
        "analyze_e8.py full"]),
}
MOVE = ("results", "results_dryrun", "logs")


# characters that PowerShell interprets inside double quotes (variables, escapes, and its typographic double quotes)
POWERSHELL_SPECIAL = "$`\u201c\u201d\u201e"


def quote(value, shell):
    """Quote a path for the shell (paths may contain spaces, as in 'OGC 2026')."""
    text = str(value)
    if shell == "powershell":  # single quotes: nothing is expanded; a single quote is written twice
        for mark in "'\u2018\u2019\u201a\u201b":
            text = text.replace(mark, mark * 2)
        return "'%s'" % text
    if shell == "cmd":  # double quotes work in cmd.exe and, for most paths, in PowerShell
        return '"%s"' % text  # Windows paths cannot contain double quotes
    return shlex.quote(text)


def shell_blocks(root, windows=os.name == "nt"):
    """(title, shell) for each block of printed commands."""
    if not windows:
        return [("", "sh")]
    if any(c in str(root) for c in POWERSHELL_SPECIAL):
        # the double quotes of cmd.exe would let PowerShell change such a path; cmd.exe does not accept single quotes
        return [("in cmd.exe:", "cmd"), ("in PowerShell:", "powershell")]
    return [("", "cmd")]


def commands(root, exp, steps, shell):
    rt = quote(root / RT, shell)
    lines = []
    for step in steps:
        script, _, rest = step.partition(" ")
        lines.append("python %s %s" % (quote(exp / script, shell), rest.format(rt=rt)))
    return lines


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("experiment", choices=sorted(EXPERIMENTS))
    ap.add_argument("--workdir", required=True, help="new folder for the copy (must not contain project/)")
    ap.add_argument("--ogc-utils", required=True, help="utils.py from the OGC 2026 organizer package")
    ap.add_argument("--ogc-train", required=True, help="folder with prob_1.json ... prob_40.json")
    a = ap.parse_args()
    root = Path(a.workdir).resolve() / "project"
    if root.exists():
        ap.error("%s exists; choose a new --workdir so that no earlier run is mixed in" % root)
    folder, steps = EXPERIMENTS[a.experiment]
    print("building the copy in", root)
    V.build_mirror(root, {"utils": a.ogc_utils, "train": a.ogc_train})
    exp = root / V.mirror_path("experiments/" + folder)
    archive = exp / "archived_outputs"
    moved = []
    for name in MOVE:
        if (exp / name).exists():
            archive.mkdir(exist_ok=True)
            shutil.move(str(exp / name), str(archive / name))
            moved.append(name)
    print("archived outputs moved to", archive, "(%s)" % ", ".join(moved) if moved else "")
    print("\nRun these commands in order, from any folder, with a Python that has NumPy, Numba, and Shapely "
          "(for example %s):" % sys.executable)
    for title, shell in shell_blocks(root):
        print("\n" + title if title else "")
        for line in commands(root, exp, steps, shell):
            print("  " + line)
    if steps[0].split()[1] == "dryrun":
        print("\nThe dryrun command is a short set-up check that writes only to results_dryrun/.")
    print("The runners resume after an interruption: run the same command again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
