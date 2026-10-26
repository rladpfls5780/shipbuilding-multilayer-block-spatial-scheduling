"""
OGC 2026 submission entry point.
The evaluation server calls algorithm(prob_info, timelimit).
The actual solver lives in solver.py (solver.optimize).
"""

import solver


def algorithm(prob_info, timelimit=60):
    return solver.optimize(prob_info, timelimit)
