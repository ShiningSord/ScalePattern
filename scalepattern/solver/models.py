"""Shared status and record vocabulary for exact Stage 4 solving."""

from __future__ import annotations

try:
    from enum import StrEnum
except ImportError:  # pragma: no cover - exercised only on Python 3.10
    from enum import Enum

    class StrEnum(str, Enum):
        """Python 3.10 compatibility for the stdlib 3.11 StrEnum API used here."""

        def __str__(self) -> str:
            return str(self.value)


class ProcessingStatus(StrEnum):
    COMPLETE = "COMPLETE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class SolveStatus(StrEnum):
    SOLVED_OPTIMAL = "SOLVED_OPTIMAL"
    SOLVED_FEASIBLE = "SOLVED_FEASIBLE"
    INFEASIBLE_WITHIN_BOUND = "INFEASIBLE_WITHIN_BOUND"
    SEARCH_BOUND_EXHAUSTED = "SEARCH_BOUND_EXHAUSTED"
    SEARCH_TIMEOUT = "SEARCH_TIMEOUT"
    PROVEN_INFEASIBLE = "PROVEN_INFEASIBLE"
    DBU_UNREPRESENTABLE = "DBU_UNREPRESENTABLE"
    NO_DISTINCT_GEOMETRY = "NO_DISTINCT_GEOMETRY"
    COMPACT_REFERENCE_UNAVAILABLE = "COMPACT_REFERENCE_UNAVAILABLE"
    INTERNAL_CONSISTENCY_ERROR = "INTERNAL_CONSISTENCY_ERROR"
    MODEL_INVALID = "MODEL_INVALID"


class OptimizationQuality(StrEnum):
    OPTIMAL_WITHIN_BOUND = "OPTIMAL_WITHIN_BOUND"
    FEASIBLE_NOT_OPTIMIZED = "FEASIBLE_NOT_OPTIMIZED"
    FEASIBLE_WITHOUT_PROOF = "FEASIBLE_WITHOUT_PROOF"


class BoundaryQuality(StrEnum):
    BOUNDARY_OPTIMAL = "BOUNDARY_OPTIMAL"
    BOUNDARY_FEASIBLE_NOT_PROVEN = "BOUNDARY_FEASIBLE_NOT_PROVEN"
    BOUNDARY_UNAVAILABLE = "BOUNDARY_UNAVAILABLE"
