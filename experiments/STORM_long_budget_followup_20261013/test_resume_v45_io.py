"""Read/write tests for the v45 recovery adapter; never touches experiment outputs."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

import resume_v45 as R


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="storm-v45-recovery-test-") as raw:
        root = Path(raw)

        source = root / "source.tmp"
        target = root / "target.json"
        source.write_text("new", encoding="utf-8")
        target.write_text("old", encoding="utf-8")
        real_replace = R.os.replace
        calls = {"n": 0}

        def transient_replace(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError(5, "simulated sharing violation")
            return real_replace(src, dst)

        R.os.replace = transient_replace
        try:
            R.replace_with_retry(source, target, 2.0, "transient-test")
        finally:
            R.os.replace = real_replace
        assert calls["n"] == 3
        assert target.read_text(encoding="utf-8") == "new"

        incomplete_target = root / "incomplete.jsonl"
        incomplete_target.write_text("published\n", encoding="utf-8")
        original_retry = R.replace_with_retry

        def always_locked(*args, **kwargs):
            raise PermissionError(5, "simulated persistent lock")

        R.replace_with_retry = always_locked
        try:
            R.materialize_jsonl_retry(
                {("a", 1): [{"row": {"label": "a"}}]},
                incomplete_target,
                ("a", "b"),
                (1,),
            )
            assert incomplete_target.read_text(encoding="utf-8") == "published\n"
            try:
                R.materialize_jsonl_retry(
                    {
                        ("a", 1): [{"row": {"label": "a"}}],
                        ("b", 1): [{"row": {"label": "b"}}],
                    },
                    incomplete_target,
                    ("a", "b"),
                    (1,),
                )
            except PermissionError:
                pass
            else:
                raise AssertionError("a locked final ledger must fail closed")
        finally:
            R.replace_with_retry = original_retry

        complete_target = root / "complete.jsonl"
        R.materialize_jsonl_retry(
            {
                ("a", 1): [{"row": {"label": "a"}}],
                ("b", 1): [{"row": {"label": "b"}}],
            },
            complete_target,
            ("a", "b"),
            (1,),
        )
        rows = [json.loads(line) for line in complete_target.read_text(encoding="utf-8").splitlines()]
        assert rows == [{"label": "a"}, {"label": "b"}]

    print("PASS_RECOVERY_IO_TESTS")


if __name__ == "__main__":
    main()
