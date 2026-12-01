"""Additive G10H exact row-bitset paired-planning vertical slice."""

from .context import (
    G10HDescriptorView,
    G10HStageContext,
    ResidentRowIndex,
    build_test_stage_context,
)
from .model import (
    G10HNTranscript,
    G10HPair,
    G10HPlan,
    G10HPlanStats,
    G10HTSelection,
    assignment_set_sha256,
    canonical_sha256,
)
from .planner import (
    G10H_N_RNG_PROTOCOL,
    G10H_T_RNG_PROTOCOL,
    INNER_CHECKPOINT_OPERATIONS,
    build_row_bitset_pair_plan,
)
from .sampling import (
    LazyFisherYates,
    PCG64Bounded,
    bounded_uint64,
    lazy_first_success,
)
from .reference import (
    G10H_VALIDATED_REFERENCE_PROTOCOL,
    ValidatedDensePlacement,
    ValidatedResidentReference,
)
from .audit import G10HQueryGuard
from .ledger import (
    PreparedLedgerCommit,
    ReversibleG10HQueryLedger,
    final_audit_sha256,
    public_ledger_sha256,
)

__all__ = [
    "G10HDescriptorView",
    "G10HNTranscript",
    "G10HPair",
    "G10HPlan",
    "G10HPlanStats",
    "G10HStageContext",
    "G10HTSelection",
    "G10H_N_RNG_PROTOCOL",
    "G10H_T_RNG_PROTOCOL",
    "G10H_VALIDATED_REFERENCE_PROTOCOL",
    "G10HQueryGuard",
    "INNER_CHECKPOINT_OPERATIONS",
    "LazyFisherYates",
    "PCG64Bounded",
    "ResidentRowIndex",
    "PreparedLedgerCommit",
    "ReversibleG10HQueryLedger",
    "ValidatedDensePlacement",
    "ValidatedResidentReference",
    "assignment_set_sha256",
    "bounded_uint64",
    "build_row_bitset_pair_plan",
    "build_test_stage_context",
    "canonical_sha256",
    "final_audit_sha256",
    "lazy_first_success",
    "public_ledger_sha256",
]




