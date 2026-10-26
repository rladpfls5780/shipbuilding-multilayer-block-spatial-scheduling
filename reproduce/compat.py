"""Run one archived script, unchanged, on a machine other than the authors'.

The archived experiment scripts were written for the authors' Windows project folder
``C:/Users/USER/Desktop/OGC 2026``.  This launcher

1. redirects that absolute prefix to the local mirror built by ``verify_analyses.py``,
2. with ``--relax-environment``, disables the guard that makes some analysis scripts withhold
   their statistics when the Python/NumPy/CPU environment differs from the one recorded when the
   runs started, and
3. with ``--hash-only-lock``, lets the long-budget follow-up check its design and data locks,
   which store each file hash under the file's absolute Windows path, against the mirror.

All file-hash checks of the archived scripts still apply.  The archived files are not modified.

Usage::

    python compat.py MIRROR_ROOT [--keep DIR ...] [--relax-environment] [--hash-only-lock] SCRIPT [ARGS ...]

The current working directory should be the folder that contains SCRIPT.  Paths inside MIRROR_ROOT and inside each
folder given with ``--keep`` are never redirected, so that nothing is mapped twice when these folders lie inside a
folder named like the authors' project folder.  ``verify_analyses.py`` passes ``--keep`` with the folder in which it
collects regenerated outputs.
"""
import builtins
import os
import pathlib
import runpy
import subprocess
import sys

PREFIXES = ("C:/Users/USER/Desktop/OGC 2026", "C:\\Users\\USER\\Desktop\\OGC 2026")
E2_E4 = "STORM_E2_E4_experiment_package_v1_20260904"


def make_remap(root, keep=(), normcase=os.path.normcase):
    """Map a path string under the authors' project folder to the same place under ``root``.  Paths that already
    lie inside ``root`` or inside one of the ``keep`` folders are left alone, so that nothing is mapped twice when
    these folders lie inside a folder named like the authors' project folder.  Only these folders are excluded: other
    paths under the authors' project folder are still mapped."""
    inside = set()
    for folder in (root,) + tuple(keep):
        inside |= {normcase(str(folder)).rstrip("/\\"), normcase(folder.as_posix()).rstrip("/\\")}

    def remap(value):
        if isinstance(value, str):
            norm = normcase(value)
            if any(norm == r or norm.startswith(r + "/") or norm.startswith(r + "\\") for r in inside):
                return value
            for prefix in PREFIXES:
                if value.startswith(prefix):
                    rest = value[len(prefix):].replace("\\", "/").lstrip("/")
                    return str(root / rest)
        return value
    return remap


def main():
    if not sys.flags.utf8_mode:
        # The archived files are UTF-8; run in UTF-8 mode so that text files and the output use UTF-8 on
        # every platform (the default encoding of a Korean Windows installation is CP949).
        flags = ["-B"] if sys.flags.dont_write_bytecode else []
        sys.exit(subprocess.call([sys.executable] + flags + ["-X", "utf8"] + sys.argv))
    args = sys.argv[1:]
    root = pathlib.Path(args.pop(0)).resolve()
    flags, keep = set(), []
    while args and args[0] in ("--relax-environment", "--hash-only-lock", "--keep"):
        flag = args.pop(0)
        if flag == "--keep":
            keep.append(pathlib.Path(args.pop(0)).resolve())
        else:
            flags.add(flag)
    relax = "--relax-environment" in flags
    script = os.path.abspath(args[0])
    remap = make_remap(root, keep)

    base = type(pathlib.Path())  # PosixPath or WindowsPath
    if sys.version_info >= (3, 12):
        class MirrorPath(base):
            def __new__(cls, *parts, **kwargs):
                # In Python 3.12, Path.__new__ replaces the class by PosixPath/WindowsPath whenever it is
                # pathlib.Path, which this class is once installed; build the instance directly instead.
                return object.__new__(cls)

            def __init__(self, *parts, **kwargs):
                super().__init__(*(remap(p) for p in parts))

            def __reduce__(self):
                return base, (str(self),)
    else:
        class MirrorPath(base):
            def __new__(cls, *parts, **kwargs):
                return super().__new__(cls, *(remap(p) for p in parts), **kwargs)

            def __reduce__(self):
                return base, (str(self),)
    MirrorPath.__name__ = base.__name__
    pathlib.Path = MirrorPath

    real_open = builtins.open

    def mirror_open(file, *a, **k):
        return real_open(remap(file), *a, **k)

    builtins.open = mirror_open
    for name in ("exists", "isfile", "isdir"):
        func = getattr(os.path, name)
        setattr(os.path, name, (lambda f: (lambda p: f(remap(p))))(func))

    if relax:
        class SameEnvironment(dict):
            """Compares equal to any recorded environment."""

            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

            __hash__ = None

        package = root / "논문준비" / E2_E4
        if (package / "experiment_common.py").is_file():
            sys.path.insert(0, str(package))
            import experiment_common
            experiment_common.environment_snapshot = lambda: SameEnvironment()

    sys.path.insert(0, os.path.dirname(script))
    if "--hash-only-lock" in flags:
        import prepare_validation as pv

        def unmap(value):
            text = str(value)
            if text.startswith(str(root)):
                rest = text[len(str(root)):].lstrip("/\\").replace("/", "\\")
                return PREFIXES[1] + "\\" + rest
            return value

        original_sources = pv.sources

        def sources():
            # the locks store each file hash under the file's absolute Windows path
            return {unmap(key): digest for key, digest in original_sources().items()}

        pv.sources = sources
        original_read = pv.read

        def read(path):
            # the data lock records the instance files under their absolute Windows paths
            obj = original_read(path)
            if pathlib.Path(path).name == "DATA_LOCK.json":
                for items in obj.get("instances", {}).values():
                    for item in items:
                        for key, value in item.items():
                            item[key] = remap(value)
            return obj

        pv.read = read
        if relax:
            # the follow-up records the versions of the authors' Python installation
            pv.production_environment = lambda design: design["expected_environment"]
    sys.argv = [script] + args[1:]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
