"""Proof-driven raster feasibility core for the new CIE experiments."""

from .contract import (
    ContractViolation,
    EventOrder,
    LogicalAssignment,
    LogicalState,
    Proposal,
    RasterEvalResult,
)
from .same_day import GroupOrderResult, SameDayOrderResult, derive_group_order, derive_same_day_order
from .masks import LocalMasks, MaskFactory, same_level_overlap, vertical_move_blocked
from .reference import ReferenceEvaluator
from .solution import to_solution
from .accelerated import AcceleratedEvaluator, M2Checkpoint
from .audit import order_digest, proposal_digest, reference_field_digest, result_record, versions_digest

__all__ = [
    "AcceleratedEvaluator",
    "ContractViolation",
    "EventOrder",
    "GroupOrderResult",
    "LogicalAssignment",
    "LogicalState",
    "LocalMasks",
    "MaskFactory",
    "M2Checkpoint",
    "Proposal",
    "ReferenceEvaluator",
    "RasterEvalResult",
    "SameDayOrderResult",
    "derive_group_order",
    "derive_same_day_order",
    "same_level_overlap",
    "vertical_move_blocked",
    "to_solution",
    "order_digest",
    "proposal_digest",
    "reference_field_digest",
    "result_record",
    "versions_digest",
]
