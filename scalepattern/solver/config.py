"""Exact DBU-native configuration for Stage 4 CP-SAT solving."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any
import copy

from .coordinate_frame import frame_record, frame_extent_dbu


def _positive_decimal_text(value: Any, *, label: str) -> str:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a positive decimal")
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} must be a positive decimal") from exc
    if not decimal.is_finite() or decimal <= 0:
        raise ValueError(f"{label} must be a positive decimal")
    return format(decimal, "f")


@dataclass(frozen=True)
class SolveConfig:
    """An explicit K requests a compact layout and K random targets per boundary case.

    An unset count retains the compact, wide and tall variants of archived runs.
    """

    target_dbu_nm: str = "0.5"
    random_seed: int = 20260717
    num_search_workers: int = 1
    feasibility_time_limit_s: float = 120.0
    boundary_time_limit_s: float = 120.0
    compact_time_limit_s: float = 120.0
    wide_time_limit_s: float = 120.0
    tall_time_limit_s: float = 120.0
    min_horizon_dbu: int = 64
    horizon_multipliers: tuple[int, ...] = (1, 2, 4, 8)
    max_horizon_dbu: int = 10_000_000
    footprint_factors: tuple[str, ...] = ("1.5", "2.0", "4.0")
    max_duplicate_retries: int = 16
    variants: tuple[str, ...] = ("compact", "wide", "tall")
    coordinate_frame: dict[str, Any] | None = None
    random_target_count: int | None = None
    random_target_time_limit_s: float = 120.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "target_dbu_nm",
            _positive_decimal_text(self.target_dbu_nm, label="target_dbu_nm"),
        )
        if self.coordinate_frame is not None:
            object.__setattr__(self, 'coordinate_frame', copy.deepcopy(self.coordinate_frame))
        frame_extent_dbu(self.target_dbu_nm, self.coordinate_frame)
        if self.num_search_workers != 1:
            raise ValueError("Stage 4 CP-SAT must use exactly one search worker")
        if not isinstance(self.random_seed, int) or isinstance(self.random_seed, bool):
            raise ValueError("random_seed must be an integer")
        for name in (
            "feasibility_time_limit_s",
            "boundary_time_limit_s",
            "compact_time_limit_s",
            "wide_time_limit_s",
            "tall_time_limit_s",
            "random_target_time_limit_s",
        ):
            value = float(getattr(self, name))
            if value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.min_horizon_dbu < 1:
            raise ValueError("min_horizon_dbu must be positive")
        if self.max_horizon_dbu < self.min_horizon_dbu:
            raise ValueError("max_horizon_dbu must be >= min_horizon_dbu")
        if not self.horizon_multipliers or any(
            not isinstance(value, int) or value < 1 for value in self.horizon_multipliers
        ):
            raise ValueError("horizon_multipliers must contain positive integers")
        if tuple(sorted(set(self.horizon_multipliers))) != self.horizon_multipliers:
            raise ValueError("horizon_multipliers must be strictly increasing")
        factors = tuple(
            _positive_decimal_text(value, label="footprint factor")
            for value in self.footprint_factors
        )
        object.__setattr__(self, "footprint_factors", factors)
        if self.max_duplicate_retries < 0:
            raise ValueError("max_duplicate_retries must be nonnegative")
        if self.random_target_count is not None and (isinstance(self.random_target_count, bool)
                or not isinstance(self.random_target_count, int)
                or self.random_target_count < 0):
            raise ValueError("random_target_count must be a nonnegative integer")
        if self.variants != ("compact", "wide", "tall"):
            raise ValueError("Stage 4 variants are fixed to compact, wide, tall")

    @property
    def variant_names(self) -> tuple[str, ...]:
        if self.random_target_count is not None:
            return ("compact",) + tuple(
                f"sample_{index:03d}" for index in range(self.random_target_count)
            )
        return self.variants

    @property
    def target_dbu_fraction(self) -> Fraction:
        return Fraction(Decimal(self.target_dbu_nm))

    def phase_time_limit_s(self, phase: str) -> float:
        mapping = {
            "feasibility": self.feasibility_time_limit_s,
            "boundary": self.boundary_time_limit_s,
            "boundary_max": self.boundary_time_limit_s,
            "boundary_total": self.boundary_time_limit_s,
            "compact": self.compact_time_limit_s,
            "wide": self.wide_time_limit_s,
            "tall": self.tall_time_limit_s,
            "random_target": self.random_target_time_limit_s,
        }
        try:
            return float(mapping[phase])
        except KeyError as exc:
            raise ValueError(f"unknown Stage 4 phase: {phase!r}") from exc

    def to_profile(self) -> dict[str, Any]:
        profile = {
            "backend": "ortools.cp_sat",
            "coordinate_frame": copy.deepcopy(self.coordinate_frame) if self.coordinate_frame is not None else frame_record(),
            "strategy": "boundary_first_lexicographic_v1",
            "boundary_slack_scope": "selected_polarity_constraints_only",
            "boundary_aggregation": ["maximum_native_grid_slack", "total_native_grid_slack"],
            "target_dbu_nm": self.target_dbu_nm,
            "random_seed": self.random_seed,
            "num_search_workers": self.num_search_workers,
            "phase_time_limits_s": {
                "feasibility": float(self.feasibility_time_limit_s),
                "boundary": float(self.boundary_time_limit_s),
                "compact": float(self.compact_time_limit_s),
                "wide": float(self.wide_time_limit_s),
                "tall": float(self.tall_time_limit_s),
            },
            "min_horizon_dbu": self.min_horizon_dbu,
            "horizon_multipliers": list(self.horizon_multipliers),
            "max_horizon_dbu": self.max_horizon_dbu,
            "footprint_factors": list(self.footprint_factors),
            "max_duplicate_retries": self.max_duplicate_retries,
            "variants": list(self.variant_names),
        }
        if self.random_target_count is not None:
            profile["phase_time_limits_s"]["random_target"] = float(
                self.random_target_time_limit_s
            )
            profile["random_target_sampling"] = {
                "count": self.random_target_count,
                "target_space": "physical_edge_gaps_dbu",
                "distribution": "uniform_total_bounded_random_gap_allocation",
                "distance": "L1",
            }
        return profile


def asap7_solve_config(k: int = 10, *, target_dbu_nm: str = "0.5") -> SolveConfig:
    """Construct the paper profile, including its frozen absolute coordinate frame."""
    from scalepattern.artifact_io import read_json
    from scalepattern.config.registry import ASAP7_DATA

    contract = read_json(ASAP7_DATA / "rules/asap7_solve_contract_k10.json")
    if Decimal(_positive_decimal_text(target_dbu_nm, label="target_dbu_nm")) != Decimal(contract["target_dbu_nm"]):
        raise ValueError("the ASAP7 stream contract requires a 0.5 nm DBU")
    return SolveConfig(target_dbu_nm=contract["target_dbu_nm"], coordinate_frame=contract["runtime_frame"],
                       random_seed=contract["random_seed"], random_target_count=k)
