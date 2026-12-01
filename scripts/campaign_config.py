"""Fixed, post-observation revision of the quality campaign; not preregistration.

Understood as: restart all five CORE conditions on the same 16 instances with
three paired seeds, keep pilot/speed repetitions unchanged, and run D separately.
Historical results remain evidence from the original version, never new rows.
"""

CAMPAIGN_ID = "ROLLBACK_REPAIR_20261122"
CAMPAIGN_LABEL = "CORE240"
PROVENANCE = "post-observation rollback-repair revision; fresh quality results"
MAIN_INITIAL_SEEDS = (1109, 1110, 1111)
MAIN_SEARCH_SEEDS = (52001, 52002, 52003)
CORE_CONDITIONS = (("A", "T"), ("B", "T"), ("A", "4T"), ("B", "4T"), ("C", "4T"))
INSTANCE_COUNT = 16
PAIRED_CASES = INSTANCE_COUNT * len(MAIN_SEARCH_SEEDS)
CORE_ROWS = PAIRED_CASES * len(CORE_CONDITIONS)
D_ROWS = PAIRED_CASES
CORE_NOMINAL_SECONDS = 246_960
D_NOMINAL_SECONDS = 70_560
TOTAL_NOMINAL_SECONDS = CORE_NOMINAL_SECONDS + D_NOMINAL_SECONDS
APPROVED_WORKERS = 1


def duration_label(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours} h {minutes:02d} min" + (f" {seconds} s" if seconds else "")
