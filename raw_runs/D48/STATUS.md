# D48 follow-on status

- State: `D48_PASS`
- Detail: 48/48 independently verified; supplementary tables and figures created
- D48 completed: 48/48
- Updated UTC: 2026-11-27T23:35:06.292898+00:00
- Repaired CORE240: completion, verification and analysis are required first.
- Main nominal budget: 19 h 36 min; technical pilots: 24 min; verification/analysis additional.
- Comparison: supplementary A versus D at 4T; protocol fixed after legacy interim results.

## Resume

Run from the experiment folder, using the frozen interpreter:

```powershell
python -B d80_followon.py launch
```

`status` is read-only. `launch` refuses to start before CORE240 finishes or while
another relevant process is running. Completed, hash-verified attempts are
reused. Failed/incomplete attempts require an explicit incident decision; they
are never silently replaced. See AMENDMENT.md and freeze_manifest.json.
