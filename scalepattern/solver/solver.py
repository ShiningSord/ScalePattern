"""Exact integer DBU Stage 4 solver backed only by OR-Tools CP-SAT."""

from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Mapping

from scalepattern.config.pdk_identity import (
    STAGE3_PLAN_SCHEMA,
    STAGE4_SOLVE_SCHEMA,
    require_artifact_identity,
)
from .ssp_validation import validate_point_distance

from .config import SolveConfig
from .sampling import sample_gap_targets, sampling_seed
from .coordinate_frame import FRAME_LAST_INDEX, frame_extent_dbu
from .boundary import plan_boundary_cases
from .evaluator import evaluate_solution
from .geometry import (
    active_bbox_indices,
    active_coordinate_indices,
    coordinates_to_json,
    normalize_loop,
    physical_edge_assignment,
    physical_edge_indices,
    selected_constraints,
)
from .models import BoundaryQuality, OptimizationQuality, ProcessingStatus, SolveStatus
from .units import (
    DbuUnrepresentable,
    ceil_fraction,
    compile_constraint_comparison,
    measurement_dimension,
    threshold_to_grid_fraction,
)


INT64_MAX = (1 << 63) - 1
SOLVE_RESULT_SCHEMA_PATH = Path(__file__).with_name("solve_result.schema.json")


class DependencyMissing(RuntimeError):
    pass


class InternalSolverError(RuntimeError):
    pass


class StaticContradiction(ValueError):
    pass


def require_cp_sat():
    try:
        import ortools
        from ortools.sat.python import cp_model
    except ImportError as exc:  # pragma: no cover - explicit deployment failure
        raise DependencyMissing(
            "OR-Tools is required for the exact Stage 4 CP-SAT backend; "
            "install ortools==9.14.6206"
        ) from exc
    return ortools, cp_model


def iter_constraints(candidate: dict[str, Any]) -> Iterable[dict[str, Any]]:
    for key in ("support_constraints", "pass_constraints", "violation_constraints"):
        value = candidate.get(key)
        if value is not None:
            yield from value


def validate_candidate_surface(candidate: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(candidate.get("topology"), dict):
        errors.append("candidate topology must be an object")
    for constraint in iter_constraints(candidate):
        if constraint.get("kind") not in {"line_distance", "point_distance", "orthogonal_region_area"}:
            errors.append(f"unsupported constraint kind {constraint.get('kind')!r}")
        if constraint.get("kind") == "point_distance":
            errors.extend(validate_point_distance(constraint, "point_distance").errors)
    for key in ("support_constraints", "pass_constraints", "violation_constraints"):
        if candidate.get(key) is not None and not isinstance(candidate.get(key), list):
            errors.append(f"{key} must be an array or null")
    return errors


def ensure_int64(label: str, value: int) -> int:
    if not isinstance(value, int) or abs(value) > INT64_MAX:
        raise InternalSolverError(f"{label} exceeds CP-SAT signed int64 range: {value}")
    return value


def _symbolic_orientation(loop: list[list[int]]) -> int:
    points = normalize_loop(loop)
    total = 0
    for index, (row0, col0) in enumerate(points):
        row1, col1 = points[(index + 1) % len(points)]
        total += col0 * row1 - col1 * row0
    if total == 0:
        raise ValueError("area loop is symbolically degenerate")
    return 1 if total > 0 else -1


def _constraint_coordinate_scale_dbu(
    constraint: dict[str, Any], target_dbu_nm: str
) -> int:
    threshold = abs(threshold_to_grid_fraction(constraint, target_dbu_nm))
    if measurement_dimension(constraint) == 1:
        return max(1, ceil_fraction(threshold))
    area = max(1, ceil_fraction(threshold))
    return max(1, math.isqrt(area) + (0 if math.isqrt(area) ** 2 == area else 1))


def estimate_initial_horizon_dbu(
    candidate: dict[str, Any], polarity: str, config: SolveConfig
) -> int:
    active = active_coordinate_indices(candidate, polarity)
    scale = 1
    for _group, constraint in selected_constraints(candidate, polarity):
        scale = max(
            scale,
            _constraint_coordinate_scale_dbu(constraint, config.target_dbu_nm),
        )
    coordinate_count = max(len(active["x"]), len(active["y"]))
    base = max(config.min_horizon_dbu, scale + coordinate_count + 2)
    return min(base, config.max_horizon_dbu)


def horizon_sequence(
    candidate: dict[str, Any], polarity: str, config: SolveConfig
) -> tuple[int, ...]:
    base = estimate_initial_horizon_dbu(candidate, polarity, config)
    values = {
        min(config.max_horizon_dbu, base * multiplier)
        for multiplier in config.horizon_multipliers
    }
    cap = min(config.max_horizon_dbu, frame_extent_dbu(config.target_dbu_nm, config.coordinate_frame))
    return tuple(sorted({min(v, cap) for v in values} | {cap}))


def _area_term_limit(candidate: dict[str, Any], polarity: str) -> int:
    terms = 0
    for _group, constraint in selected_constraints(candidate, polarity):
        if constraint.get("kind") == "orthogonal_region_area":
            terms += len(normalize_loop(constraint.get("outer") or [])) * 2
            terms += sum(
                len(normalize_loop(hole)) * 2
                for hole in (constraint.get("holes") or [])
            )
    return max(1, terms)


@dataclass
class ModelBundle:
    model: Any
    x_vars: dict[int, Any]
    y_vars: dict[int, Any]
    width: Any
    height: Any
    active: dict[str, tuple[int, ...]]
    physical_vars: list[Any]
    physical_keys: list[tuple[str, int]]
    boundary_max_slack: Any
    boundary_total_slack: Any
    boundary_slack_vars: list[Any]


class _ModelBuilder:
    def __init__(
        self,
        candidate: dict[str, Any],
        polarity: str,
        horizon_dbu: int,
        config: SolveConfig,
    ) -> None:
        _ortools, cp_model = require_cp_sat()
        self.cp_model = cp_model
        self.model = cp_model.CpModel()
        self.candidate = candidate
        self.polarity = polarity
        self.horizon = ensure_int64("coordinate horizon", int(horizon_dbu))
        self.frame_upper = frame_extent_dbu(config.target_dbu_nm, config.coordinate_frame)
        self.horizon = min(self.horizon, self.frame_upper)
        self.config = config
        active = active_coordinate_indices(candidate, polarity)
        active = {axis: tuple(sorted(set(indices) | {0, FRAME_LAST_INDEX})) for axis, indices in active.items()}
        self.active = active
        self.x_vars = {
            index: self.model.new_int_var(0, self.frame_upper if index == FRAME_LAST_INDEX else self.horizon, f"x_{index}")
            for index in active["x"]
        }
        self.y_vars = {
            index: self.model.new_int_var(0, self.frame_upper if index == FRAME_LAST_INDEX else self.horizon, f"y_{index}")
            for index in active["y"]
        }
        self._product_index = 0
        self._measurement_index = 0
        self._polarity_measurements: dict[int, Any] = {}
        self.boundary_slack_vars: list[Any] = []
        self._boundary_slack_bounds: list[int] = []
        self.boundary_max_slack: Any | None = None
        self.boundary_total_slack: Any | None = None
        self._add_ordering("x", self.x_vars)
        self._add_ordering("y", self.y_vars)

    def _add_ordering(self, axis: str, variables: Mapping[int, Any]) -> None:
        indices = self.active[axis]
        self.model.add(variables[0] == 0)
        self.model.add(variables[FRAME_LAST_INDEX] == self.frame_upper)
        for left, right in zip(indices, indices[1:]):
            self.model.add(variables[right] >= variables[left] + 1)

    def _coordinate(self, axis: str, index: int):
        variables = self.x_vars if axis == "x" else self.y_vars
        try:
            return variables[index]
        except KeyError as exc:
            raise InternalSolverError(
                f"compiler requested inactive {axis} coordinate {index}"
            ) from exc

    def _new_product(self, left: Any, right: Any, name: str):
        product_max = ensure_int64("coordinate product bound", self.horizon * self.horizon)
        variable = self.model.new_int_var(0, product_max, f"product_{self._product_index}_{name}")
        self._product_index += 1
        self.model.add_multiplication_equality(variable, [left, right])
        return variable

    def _loop_area(self, loop: list[list[int]], name: str):
        points = normalize_loop(loop)
        orientation = _symbolic_orientation(loop)
        positive_products: list[Any] = []
        negative_products: list[Any] = []
        for index, (row0, col0) in enumerate(points):
            row1, col1 = points[(index + 1) % len(points)]
            positive_products.append(
                self._new_product(
                    self._coordinate("x", col0),
                    self._coordinate("y", row1),
                    f"{name}_p_{index}",
                )
            )
            negative_products.append(
                self._new_product(
                    self._coordinate("x", col1),
                    self._coordinate("y", row0),
                    f"{name}_n_{index}",
                )
            )
        area_max = ensure_int64("loop area bound", self.horizon * self.horizon)
        area = self.model.new_int_var(0, area_max, f"area_{name}")
        signed_twice = sum(positive_products) - sum(negative_products)
        self.model.add(2 * area == orientation * signed_twice)
        return area

    def _measurement(self, constraint: dict[str, Any], name: str):
        kind = constraint.get("kind")
        if kind == "point_distance":
            a, b = constraint["point_a"], constraint["point_b"]
            squares = []
            for axis, position in (("x", 1), ("y", 0)):
                low, high = sorted((a[position], b[position]))
                delta = self.model.new_int_var(0, self.horizon, f"delta_{axis}_{name}")
                self.model.add(delta == self._coordinate(axis, high) - self._coordinate(axis, low))
                squares.append(self._new_product(delta, delta, f"{axis}_{name}"))
            maximum = ensure_int64("squared distance sum bound", 2 * self.horizon ** 2)
            measurement = self.model.new_int_var(0, maximum, f"measurement_{name}")
            self.model.add(measurement == sum(squares))
            return measurement
        if kind == "line_distance":
            axis = "x" if constraint.get("axis") == "H" else "y"
            a = int((constraint.get("coord_a") or {})["pos"])
            b = int((constraint.get("coord_b") or {})["pos"])
            low, high = sorted((a, b))
            measurement = self.model.new_int_var(0, self.horizon, f"measurement_{name}")
            self.model.add(
                measurement == self._coordinate(axis, high) - self._coordinate(axis, low)
            )
            return measurement
        if kind == "orthogonal_region_area":
            outer = self._loop_area(constraint.get("outer") or [], f"{name}_outer")
            holes = [
                self._loop_area(hole, f"{name}_hole_{index}")
                for index, hole in enumerate(constraint.get("holes") or [])
            ]
            area_max = ensure_int64("region area bound", self.horizon * self.horizon)
            measurement = self.model.new_int_var(0, area_max, f"measurement_{name}")
            self.model.add(measurement == outer - sum(holes))
            return measurement
        raise ValueError(f"unsupported constraint kind: {kind!r}")

    def _add_boundary_slack(
        self,
        measurement: Any,
        target_record: dict[str, Any],
        *,
        constraint_index: int,
    ) -> None:
        alternatives = target_record.get("alternatives") or []
        if not alternatives:
            raise DbuUnrepresentable(
                f"constraint {target_record.get('constraint_id')!r} equality is "
                f"not representable at target DBU {self.config.target_dbu_nm} nm"
            )
        selected_side = target_record.get("selected_side")
        selected = (
            [
                item
                for item in alternatives
                if item.get("side") == selected_side
            ]
            if selected_side is not None
            else list(alternatives)
        )
        if not selected:
            raise InternalSolverError(
                f"invalid boundary side {selected_side!r} for "
                f"{target_record.get('constraint_id')!r}"
            )
        slack_max = ensure_int64(
            "boundary slack bound",
            2 * self.horizon * self.horizon
            + max(abs(int(item["value_dbu"])) for item in selected),
        )
        distances: list[Any] = []
        for alternative_index, item in enumerate(selected):
            target = int(item["value_dbu"])
            distance = self.model.new_int_var(
                0,
                slack_max,
                f"boundary_distance_{constraint_index}_{alternative_index}",
            )
            self.model.add_abs_equality(distance, measurement - target)
            distances.append(distance)
        slack = self.model.new_int_var(
            0, slack_max, f"boundary_slack_{constraint_index}"
        )
        if len(distances) == 1:
            self.model.add(slack == distances[0])
        else:
            self.model.add_min_equality(slack, distances)
        self.boundary_slack_vars.append(slack)
        self._boundary_slack_bounds.append(slack_max)

    def add_authored_constraints(self, boundary_case: dict[str, Any]) -> None:
        group_indices = {"support": 0, self.polarity: 0}
        for group, constraint in selected_constraints(self.candidate, self.polarity):
            group_index = group_indices[group]
            group_indices[group] += 1
            name = f"{group}_{self._measurement_index}_{constraint.get('id')}"
            self._measurement_index += 1
            measurement = self._measurement(constraint, name)
            if group == self.polarity:
                self._polarity_measurements[group_index] = measurement
            comparison = compile_constraint_comparison(
                constraint, self.config.target_dbu_nm
            )
            if comparison.tautology:
                continue
            assert comparison.bound is not None
            if comparison.operator in {"<=", "=="} and comparison.bound < 0:
                raise StaticContradiction(
                    f"nonnegative measurement cannot satisfy {comparison.operator} "
                    f"{comparison.bound} for {constraint.get('id')!r}"
                )
            if comparison.operator == "<=":
                self.model.add(measurement <= comparison.bound)
            elif comparison.operator == ">=":
                self.model.add(measurement >= comparison.bound)
            elif comparison.operator == "==":
                self.model.add(measurement == comparison.bound)
            elif comparison.operator == "!=":
                self.model.add(measurement != comparison.bound)
            else:  # pragma: no cover - guarded by exact compiler
                raise InternalSolverError(f"unknown compiled operator {comparison.operator}")

        target_by_index = {
            item["constraint_index"]: item
            for item in boundary_case.get("targets") or []
        }
        if set(target_by_index) != set(self._polarity_measurements):
            raise InternalSolverError("boundary target inventory does not match polarity constraints")
        driver = boundary_case.get("driver")
        if isinstance(driver, dict):
            driver_index = int(driver["constraint_index"])
            measurement = self._polarity_measurements[driver_index]
            target = int(driver["target_dbu"])
            if driver.get("side") == "lower":
                self.model.add(measurement <= target)
            elif driver.get("side") == "upper":
                self.model.add(measurement >= target)
            else:
                raise InternalSolverError(f"invalid boundary driver side {driver.get('side')!r}")
        for index, measurement in sorted(self._polarity_measurements.items()):
            self._add_boundary_slack(
                measurement,
                target_by_index[index],
                constraint_index=index,
            )
        aggregate_max = max([0, *self._boundary_slack_bounds])
        aggregate_max = ensure_int64("aggregate boundary slack bound", aggregate_max)
        self.boundary_max_slack = self.model.new_int_var(
            0, aggregate_max, "boundary_max_slack"
        )
        self.boundary_total_slack = self.model.new_int_var(
            0,
            ensure_int64(
                "aggregate boundary total bound",
                aggregate_max * max(1, len(self.boundary_slack_vars)),
            ),
            "boundary_total_slack",
        )
        if self.boundary_slack_vars:
            self.model.add_max_equality(
                self.boundary_max_slack, self.boundary_slack_vars
            )
            self.model.add(
                self.boundary_total_slack == sum(self.boundary_slack_vars)
            )
        else:
            self.model.add(self.boundary_max_slack == 0)
            self.model.add(self.boundary_total_slack == 0)

    def _add_boundary_score_bound(
        self, score: tuple[int, int], *, exact: bool
    ) -> None:
        assert self.boundary_max_slack is not None
        assert self.boundary_total_slack is not None
        maximum, total = score
        if exact:
            self.model.add(self.boundary_max_slack == maximum)
            self.model.add(self.boundary_total_slack == total)
            return
        self.model.add(self.boundary_max_slack <= maximum)
        if maximum == 0:
            self.model.add(self.boundary_total_slack <= total)
            return
        same_max = self.model.new_bool_var("boundary_same_best_known_max")
        self.model.add(self.boundary_max_slack == maximum).only_enforce_if(same_max)
        self.model.add(self.boundary_max_slack <= maximum - 1).only_enforce_if(
            same_max.Not()
        )
        self.model.add(self.boundary_total_slack <= total).only_enforce_if(same_max)

    def finish(
        self,
        *,
        variant: str,
        footprint_limit_dbu: int | None,
        hint: Mapping[str, Mapping[int, int]] | None,
        forbidden_assignments: list[tuple[tuple[str, int, int], ...]],
        boundary_score_bound: tuple[int, int] | None,
        boundary_score_exact: bool,
        random_targets: dict[str, Any] | None,
    ) -> ModelBundle:
        bbox = active_bbox_indices(self.candidate)
        width = self.model.new_int_var(1, self.horizon, "physical_width")
        height = self.model.new_int_var(1, self.horizon, "physical_height")
        self.model.add(
            width
            == self._coordinate("x", bbox["max_x"])
            - self._coordinate("x", bbox["min_x"])
        )
        self.model.add(
            height
            == self._coordinate("y", bbox["max_y"])
            - self._coordinate("y", bbox["min_y"])
        )
        if boundary_score_bound is not None:
            self._add_boundary_score_bound(
                boundary_score_bound, exact=boundary_score_exact
            )
        if variant == "boundary_max":
            self.model.minimize(self.boundary_max_slack)
        elif variant == "boundary_total":
            self.model.minimize(self.boundary_total_slack)
        elif variant == "compact":
            self.model.minimize(width + height)
        elif variant == "wide":
            self.model.add(width >= height + 1)
            if footprint_limit_dbu is not None:
                self.model.add(width + height <= footprint_limit_dbu)
            self.model.maximize(width - height)
        elif variant == "tall":
            self.model.add(height >= width + 1)
            if footprint_limit_dbu is not None:
                self.model.add(width + height <= footprint_limit_dbu)
            self.model.maximize(height - width)
        elif variant == "random_target":
            if random_targets is None:
                raise ValueError("random_target requires sampled gap targets")
            if footprint_limit_dbu is not None:
                self.model.add(width + height <= footprint_limit_dbu)
            errors = []
            for index, gap in enumerate(random_targets["gaps"]):
                distance = (
                    self._coordinate(gap["axis"], gap["right"])
                    - self._coordinate(gap["axis"], gap["left"])
                )
                error = self.model.new_int_var(
                    0, self.frame_upper, f"random_target_error_{index}"
                )
                self.model.add_abs_equality(error, distance - gap["target_dbu"])
                errors.append(error)
            ensure_int64("sampling objective bound", len(errors) * self.frame_upper)
            self.model.minimize(sum(errors))
        elif variant != "feasibility":
            raise ValueError(f"unsupported solve variant: {variant!r}")

        if hint is not None:
            for index, variable in self.x_vars.items():
                value = hint.get("x", {}).get(index)
                if isinstance(value, int) and 0 <= value <= self.horizon:
                    self.model.add_hint(variable, value)
            for index, variable in self.y_vars.items():
                value = hint.get("y", {}).get(index)
                if isinstance(value, int) and 0 <= value <= self.horizon:
                    self.model.add_hint(variable, value)

        physical = physical_edge_indices(self.candidate)
        keys = [(axis, index) for axis in ("x", "y") for index in physical[axis]]
        variables = [self._coordinate(axis, index) for axis, index in keys]
        for nogood_index, assignment in enumerate(forbidden_assignments):
            values_by_key = {(axis, index): value for axis, index, value in assignment}
            if set(values_by_key) != set(keys):
                raise InternalSolverError("physical no-good assignment key mismatch")
            # Exclude the same shape at every translation, while leaving the
            # actual physical coordinates free to satisfy absolute anchors.
            relative_vars = []
            values = []
            for axis, index in keys:
                base_index = physical[axis][0]
                relative = self.model.new_int_var(0, self.horizon, f"nogood_{nogood_index}_{axis}_{index}")
                self.model.add(relative == self._coordinate(axis, index) - self._coordinate(axis, base_index))
                relative_vars.append(relative)
                values.append(values_by_key[(axis, index)] - values_by_key[(axis, base_index)])
            if all(0 <= value <= self.horizon for value in values):
                self.model.add_forbidden_assignments(relative_vars, [values])

        return ModelBundle(
            model=self.model,
            x_vars=self.x_vars,
            y_vars=self.y_vars,
            width=width,
            height=height,
            active=self.active,
            physical_vars=variables,
            physical_keys=keys,
            boundary_max_slack=self.boundary_max_slack,
            boundary_total_slack=self.boundary_total_slack,
            boundary_slack_vars=self.boundary_slack_vars,
        )


def build_cp_sat_model(
    candidate: dict[str, Any],
    polarity: str,
    *,
    horizon_dbu: int,
    variant: str,
    config: SolveConfig,
    footprint_limit_dbu: int | None = None,
    hint: Mapping[str, Mapping[int, int]] | None = None,
    forbidden_assignments: list[tuple[tuple[str, int, int], ...]] | None = None,
    boundary_case: dict[str, Any] | None = None,
    boundary_score_bound: tuple[int, int] | None = None,
    boundary_score_exact: bool = False,
    random_targets: dict[str, Any] | None = None,
) -> ModelBundle:
    ensure_int64(
        "area expression bound",
        horizon_dbu * horizon_dbu * _area_term_limit(candidate, polarity),
    )
    builder = _ModelBuilder(candidate, polarity, horizon_dbu, config)
    cases = (
        [boundary_case]
        if boundary_case is not None
        else plan_boundary_cases(candidate, polarity, config.target_dbu_nm)
    )
    if len(cases) != 1:
        raise ValueError("build_cp_sat_model requires one explicit boundary case")
    assert cases[0] is not None
    builder.add_authored_constraints(cases[0])
    return builder.finish(
        variant=variant,
        footprint_limit_dbu=footprint_limit_dbu,
        hint=hint,
        forbidden_assignments=forbidden_assignments or [],
        boundary_score_bound=boundary_score_bound,
        boundary_score_exact=boundary_score_exact,
        random_targets=random_targets,
    )


def _solver_provenance(
    solver: Any,
    bundle: ModelBundle,
    *,
    phase: str,
    horizon_dbu: int,
    footprint_factor: str | None,
    time_limit_s: float,
    config: SolveConfig,
    response_status: str,
) -> dict[str, Any]:
    ortools, _cp_model = require_cp_sat()
    proto = bundle.model.proto
    return {
        "backend": "ortools.cp_sat",
        "ortools_version": ortools.__version__,
        "response_status": response_status,
        "phase": phase,
        "horizon_dbu": horizon_dbu,
        "footprint_factor": footprint_factor,
        "time_limit_s": time_limit_s,
        "random_seed": config.random_seed,
        "num_search_workers": config.num_search_workers,
        "model_summary": {
            "variables": len(proto.variables),
            "constraints": len(proto.constraints),
        },
        "wall_time_s": float(solver.wall_time),
        "branches": int(solver.num_branches),
        "conflicts": int(solver.num_conflicts),
    }


def _extract_coordinates(solver: Any, bundle: ModelBundle) -> dict[str, dict[int, int]]:
    return {
        "x": {index: int(solver.value(var)) for index, var in bundle.x_vars.items()},
        "y": {index: int(solver.value(var)) for index, var in bundle.y_vars.items()},
    }


def _attempt_status_record(
    *,
    status: str,
    response_status: str,
    horizon_dbu: int,
    elapsed_s: float,
    footprint_factor: str | None,
    provenance: dict[str, Any] | None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "response_status": response_status,
        "horizon_dbu": horizon_dbu,
        "elapsed_s": elapsed_s,
        "footprint_factor": footprint_factor,
        "reason": reason,
        "provenance": provenance,
    }


def _solve_phase_once(
    candidate: dict[str, Any],
    candidate_id: str,
    polarity: str,
    *,
    phase: str,
    config: SolveConfig,
    deadline: float,
    footprint_limit_dbu: int | None,
    footprint_factor: str | None,
    hint: Mapping[str, Mapping[int, int]] | None,
    forbidden_assignments: list[tuple[tuple[str, int, int], ...]],
    forbidden_signatures: set[str],
    boundary_case: dict[str, Any],
    boundary_score_bound: tuple[int, int] | None,
    boundary_score_exact: bool,
    random_targets: dict[str, Any] | None,
) -> dict[str, Any]:
    _ortools, cp_model = require_cp_sat()
    attempts: list[dict[str, Any]] = []
    horizons = horizon_sequence(candidate, polarity, config)
    if phase == "random_target":
        # A preliminary horizon would clip otherwise feasible target sizes.
        horizons = (horizons[-1],)
    for horizon in horizons:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                "status": SolveStatus.SEARCH_TIMEOUT.value,
                "failure_reason": f"{phase} phase exhausted its time budget",
                "attempts": attempts,
            }
        started = time.monotonic()
        try:
            bundle = build_cp_sat_model(
                candidate,
                polarity,
                horizon_dbu=horizon,
                variant=phase,
                config=config,
                footprint_limit_dbu=footprint_limit_dbu,
                hint=hint,
                forbidden_assignments=forbidden_assignments,
                boundary_case=boundary_case,
                boundary_score_bound=boundary_score_bound,
                boundary_score_exact=boundary_score_exact,
                random_targets=random_targets,
            )
        except DbuUnrepresentable as exc:
            return {
                "status": SolveStatus.DBU_UNREPRESENTABLE.value,
                "failure_reason": str(exc),
                "attempts": attempts,
                "proof_kind": "OFF_GRID_EQUALITY",
            }
        except StaticContradiction as exc:
            return {
                "status": SolveStatus.PROVEN_INFEASIBLE.value,
                "failure_reason": str(exc),
                "attempts": attempts,
                "proof_kind": "STATIC_NONNEGATIVE_MEASUREMENT_CONTRADICTION",
            }
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = config.num_search_workers
        solver.parameters.random_seed = config.random_seed
        solver.parameters.max_time_in_seconds = max(0.001, remaining)
        status = solver.solve(bundle.model)
        elapsed = time.monotonic() - started
        response_name = solver.status_name(status)
        provenance = _solver_provenance(
            solver,
            bundle,
            phase=phase,
            horizon_dbu=horizon,
            footprint_factor=footprint_factor,
            time_limit_s=max(0.001, remaining),
            config=config,
            response_status=response_name,
        )
        if status == cp_model.MODEL_INVALID:
            raise InternalSolverError(
                f"CP-SAT MODEL_INVALID for {candidate_id}/{polarity}/{phase}"
            )
        if status == cp_model.INFEASIBLE:
            attempts.append(
                _attempt_status_record(
                    status=SolveStatus.INFEASIBLE_WITHIN_BOUND.value,
                    response_status=response_name,
                    horizon_dbu=horizon,
                    elapsed_s=elapsed,
                    footprint_factor=footprint_factor,
                    provenance=provenance,
                )
            )
            continue
        if status == cp_model.UNKNOWN:
            attempts.append(
                _attempt_status_record(
                    status=SolveStatus.SEARCH_TIMEOUT.value,
                    response_status=response_name,
                    horizon_dbu=horizon,
                    elapsed_s=elapsed,
                    footprint_factor=footprint_factor,
                    provenance=provenance,
                    reason="CP-SAT returned UNKNOWN without an incumbent",
                )
            )
            return {
                "status": SolveStatus.SEARCH_TIMEOUT.value,
                "failure_reason": "CP-SAT returned UNKNOWN without an incumbent",
                "attempts": attempts,
            }
        if status not in {cp_model.FEASIBLE, cp_model.OPTIMAL}:
            raise InternalSolverError(f"unexpected CP-SAT response {response_name}")

        coordinates = _extract_coordinates(solver, bundle)
        evaluator = evaluate_solution(
            candidate,
            polarity,
            coordinates,
            config,
            variant=phase,
            boundary_case=boundary_case,
            footprint_limit_dbu=footprint_limit_dbu,
            forbidden_signatures=forbidden_signatures,
        )
        assignment = physical_edge_assignment(candidate, coordinates)
        if not evaluator["valid"]:
            duplicate_only = evaluator["errors"] == [
                "physical geometry duplicates an accepted variant"
            ]
            if duplicate_only:
                attempts.append(
                    _attempt_status_record(
                        status=SolveStatus.NO_DISTINCT_GEOMETRY.value,
                        response_status=response_name,
                        horizon_dbu=horizon,
                        elapsed_s=elapsed,
                        footprint_factor=footprint_factor,
                        provenance=provenance,
                        reason=evaluator["errors"][0],
                    )
                )
                return {
                    "status": SolveStatus.NO_DISTINCT_GEOMETRY.value,
                    "failure_reason": evaluator["errors"][0],
                    "attempts": attempts,
                    "duplicate_assignment": assignment,
                }
            raise InternalSolverError(
                "CP-SAT feasible incumbent failed independent evaluation: "
                + "; ".join(evaluator["errors"])
            )

        boundary_evidence = evaluator.get("boundary_evidence") or {}
        solver_boundary_score = (
            int(solver.value(bundle.boundary_max_slack)),
            int(solver.value(bundle.boundary_total_slack)),
        )
        evaluator_boundary_score = (
            int(boundary_evidence.get("max_slack", -1)),
            int(boundary_evidence.get("total_slack", -1)),
        )
        if solver_boundary_score != evaluator_boundary_score:
            raise InternalSolverError(
                "CP-SAT boundary score failed independent evaluation: "
                f"solver={solver_boundary_score}, evaluator={evaluator_boundary_score}"
            )

        solved_status = (
            SolveStatus.SOLVED_OPTIMAL.value
            if status == cp_model.OPTIMAL
            else SolveStatus.SOLVED_FEASIBLE.value
        )
        quality = (
            OptimizationQuality.OPTIMAL_WITHIN_BOUND.value
            if status == cp_model.OPTIMAL
            else OptimizationQuality.FEASIBLE_WITHOUT_PROOF.value
        )
        attempt = _attempt_status_record(
            status=solved_status,
            response_status=response_name,
            horizon_dbu=horizon,
            elapsed_s=elapsed,
            footprint_factor=footprint_factor,
            provenance=provenance,
        )
        if phase != "feasibility":
            attempt["objective_value"] = int(round(solver.objective_value))
            attempt["best_bound"] = int(round(solver.best_objective_bound))
        attempts.append(attempt)
        return {
            "status": solved_status,
            "quality": quality,
            "stage5_eligible": phase in {"compact", "wide", "tall", "random_target"},
            "target_dbu_nm": config.target_dbu_nm,
            "coordinates_dbu": coordinates_to_json(coordinates),
            "layers_dbu": evaluator["layers_dbu"],
            "bbox_dbu": evaluator["bbox_dbu"],
            "measurements_dbu": evaluator["measurements_dbu"],
            "boundary_evidence": boundary_evidence,
            "geometry_signature": evaluator["geometry_signature"],
            "evaluator": {
                "status": evaluator["status"],
                "valid": evaluator["valid"],
                "errors": evaluator["errors"],
            },
            "solver": provenance,
            "attempts": attempts,
            "_coordinates": coordinates,
            "_physical_assignment": assignment,
        }
    return {
        "status": SolveStatus.SEARCH_BOUND_EXHAUSTED.value,
        "failure_reason": "all configured finite coordinate horizons were infeasible",
        "attempts": attempts,
    }


def _solve_phase(
    candidate: dict[str, Any],
    candidate_id: str,
    polarity: str,
    *,
    phase: str,
    config: SolveConfig,
    footprint_limit_dbu: int | None = None,
    footprint_factor: str | None = None,
    hint: Mapping[str, Mapping[int, int]] | None = None,
    forbidden_assignments: list[tuple[tuple[str, int, int], ...]] | None = None,
    forbidden_signatures: set[str] | None = None,
    deadline: float | None = None,
    boundary_case: dict[str, Any] | None = None,
    boundary_score_bound: tuple[int, int] | None = None,
    boundary_score_exact: bool = False,
    random_targets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    phase_deadline = deadline or (time.monotonic() + config.phase_time_limit_s(phase))
    no_goods = list(forbidden_assignments or [])
    signatures = set(forbidden_signatures or set())
    aggregate_attempts: list[dict[str, Any]] = []
    for _retry in range(config.max_duplicate_retries + 1):
        result = _solve_phase_once(
            candidate,
            candidate_id,
            polarity,
            phase=phase,
            config=config,
            deadline=phase_deadline,
            footprint_limit_dbu=footprint_limit_dbu,
            footprint_factor=footprint_factor,
            hint=hint,
            forbidden_assignments=no_goods,
            forbidden_signatures=signatures,
            boundary_case=boundary_case
            or plan_boundary_cases(candidate, polarity, config.target_dbu_nm)[0],
            boundary_score_bound=boundary_score_bound,
            boundary_score_exact=boundary_score_exact,
            random_targets=random_targets,
        )
        aggregate_attempts.extend(result.pop("attempts", []))
        duplicate = result.pop("duplicate_assignment", None)
        if result.get("status") != SolveStatus.NO_DISTINCT_GEOMETRY.value or duplicate is None:
            result["attempts"] = aggregate_attempts
            return result
        no_goods.append(duplicate)
        if time.monotonic() >= phase_deadline:
            break
    return {
        "status": SolveStatus.NO_DISTINCT_GEOMETRY.value,
        "failure_reason": "no physically distinct geometry found within retry/time limits",
        "attempts": aggregate_attempts,
    }


def _public_phase_result(result: dict[str, Any], *, variant: str | None = None) -> dict[str, Any]:
    public = {
        key: value
        for key, value in result.items()
        if not key.startswith("_")
    }
    if variant is not None:
        public = {"variant": variant, **public}
    public.setdefault("stage5_eligible", False)
    return public


def _footprint_limit(compact_footprint: int, factor_text: str) -> int:
    factor = Fraction(Decimal(factor_text))
    return (compact_footprint * factor.numerator) // factor.denominator


def _boundary_score(result: Mapping[str, Any] | None) -> tuple[int, int] | None:
    evidence = (result or {}).get("boundary_evidence") or {}
    maximum = evidence.get("max_slack")
    total = evidence.get("total_slack")
    if isinstance(maximum, int) and isinstance(total, int):
        return maximum, total
    return None


def _boundary_quality_record(
    *,
    quality: str,
    score: tuple[int, int] | None,
    max_result: Mapping[str, Any] | None,
    total_result: Mapping[str, Any] | None,
) -> dict[str, Any]:
    return {
        "quality": quality,
        "max_slack": score[0] if score is not None else None,
        "total_slack": score[1] if score is not None else None,
        "slack_scope": "selected_polarity_constraints_only",
        "aggregation_order": [
            "maximum_native_grid_slack",
            "total_native_grid_slack",
        ],
        "max_phase": _public_phase_result(dict(max_result or {
            "status": "NOT_ATTEMPTED",
            "attempts": [],
        })),
        "total_phase": _public_phase_result(dict(total_result or {
            "status": "NOT_ATTEMPTED",
            "attempts": [],
        })),
    }


def solve_boundary_case(
    candidate: dict[str, Any],
    candidate_id: str,
    polarity: str,
    config: SolveConfig,
    boundary_case: dict[str, Any],
) -> dict[str, Any]:
    case_result: dict[str, Any] = {
        "case_id": boundary_case["case_id"],
        "ordinal": boundary_case["ordinal"],
        "case_status": boundary_case["status"],
        "failure_reason": boundary_case.get("failure_reason"),
        "driver": boundary_case.get("driver"),
        "targets": boundary_case.get("targets") or [],
        "feasibility": {
            "status": "NOT_ATTEMPTED",
            "stage5_eligible": False,
            "attempts": [],
        },
        "boundary_quality": _boundary_quality_record(
            quality=BoundaryQuality.BOUNDARY_UNAVAILABLE.value,
            score=None,
            max_result=None,
            total_result=None,
        ),
        "variants": {},
    }
    if boundary_case["status"] == "IMPOSSIBLE":
        case_result["feasibility"] = {
            "status": SolveStatus.PROVEN_INFEASIBLE.value,
            "stage5_eligible": False,
            "attempts": [],
            "proof_kind": "NEGATIVE_BOUNDARY_SIDE",
            "failure_reason": boundary_case.get("failure_reason"),
        }
        return case_result

    feasibility = _solve_phase(
        candidate,
        candidate_id,
        polarity,
        phase="feasibility",
        config=config,
        boundary_case=boundary_case,
    )
    case_result["feasibility"] = _public_phase_result(feasibility)
    if feasibility.get("status") in {
        SolveStatus.DBU_UNREPRESENTABLE.value,
        SolveStatus.PROVEN_INFEASIBLE.value,
    }:
        case_result["case_status"] = feasibility["status"]
        case_result["failure_reason"] = feasibility.get("failure_reason")
        return case_result

    seed = feasibility.get("_coordinates")
    seed_result: dict[str, Any] | None = feasibility if seed is not None else None
    boundary_deadline = time.monotonic() + config.phase_time_limit_s("boundary")
    maximum = _solve_phase(
        candidate,
        candidate_id,
        polarity,
        phase="boundary_max",
        config=config,
        hint=seed,
        deadline=boundary_deadline,
        boundary_case=boundary_case,
    )
    maximum_score = _boundary_score(maximum)
    if maximum.get("_coordinates") is not None:
        seed = maximum["_coordinates"]
        seed_result = maximum

    total: dict[str, Any] | None = None
    if maximum_score is not None and time.monotonic() < boundary_deadline:
        total = _solve_phase(
            candidate,
            candidate_id,
            polarity,
            phase="boundary_total",
            config=config,
            hint=seed,
            deadline=boundary_deadline,
            boundary_case=boundary_case,
            boundary_score_bound=maximum_score,
            boundary_score_exact=False,
        )
        if total.get("_coordinates") is not None:
            seed = total["_coordinates"]
            seed_result = total

    score = _boundary_score(seed_result)
    boundary_proven = bool(
        maximum.get("status") == SolveStatus.SOLVED_OPTIMAL.value
        and total is not None
        and total.get("status") == SolveStatus.SOLVED_OPTIMAL.value
    )
    boundary_quality = (
        BoundaryQuality.BOUNDARY_OPTIMAL.value
        if boundary_proven
        else (
            BoundaryQuality.BOUNDARY_FEASIBLE_NOT_PROVEN.value
            if score is not None
            else BoundaryQuality.BOUNDARY_UNAVAILABLE.value
        )
    )
    case_result["boundary_quality"] = _boundary_quality_record(
        quality=boundary_quality,
        score=score,
        max_result=maximum,
        total_result=total,
    )
    if seed is None or score is None:
        case_result["case_status"] = maximum.get(
            "status", SolveStatus.SEARCH_TIMEOUT.value
        )
        case_result["failure_reason"] = maximum.get(
            "failure_reason", "boundary phase produced no accepted incumbent"
        )
        return case_result

    compact = _solve_phase(
        candidate,
        candidate_id,
        polarity,
        phase="compact",
        config=config,
        hint=seed,
        boundary_case=boundary_case,
        boundary_score_bound=score,
        boundary_score_exact=boundary_proven,
    )
    if compact.get("status") not in {
        SolveStatus.SOLVED_OPTIMAL.value,
        SolveStatus.SOLVED_FEASIBLE.value,
    } and seed is not None:
        fallback_eval = evaluate_solution(
            candidate,
            polarity,
            seed,
            config,
            variant="compact",
            boundary_case=boundary_case,
        )
        if not fallback_eval["valid"]:
            raise InternalSolverError(
                "feasibility seed failed compact fallback evaluation: "
                + "; ".join(fallback_eval["errors"])
            )
        compact = {
            "status": SolveStatus.SOLVED_FEASIBLE.value,
            "quality": OptimizationQuality.FEASIBLE_NOT_OPTIMIZED.value,
            "stage5_eligible": True,
            "target_dbu_nm": config.target_dbu_nm,
            "coordinates_dbu": coordinates_to_json(seed),
            "layers_dbu": fallback_eval["layers_dbu"],
            "bbox_dbu": fallback_eval["bbox_dbu"],
            "measurements_dbu": fallback_eval["measurements_dbu"],
            "boundary_evidence": fallback_eval["boundary_evidence"],
            "geometry_signature": fallback_eval["geometry_signature"],
            "evaluator": {
                "status": fallback_eval["status"],
                "valid": True,
                "errors": [],
            },
            "solver": {"backend": "ortools.cp_sat", "fallback_from": "feasibility"},
            "attempts": compact.get("attempts", []),
            "_coordinates": seed,
            "_physical_assignment": physical_edge_assignment(candidate, seed),
        }
    compact["boundary_case_id"] = boundary_case["case_id"]
    compact["boundary_quality"] = boundary_quality
    case_result["variants"]["compact"] = _public_phase_result(
        compact, variant="compact"
    )

    accepted_signatures: set[str] = set()
    accepted_assignments: list[tuple[tuple[str, int, int], ...]] = []
    if compact.get("stage5_eligible"):
        accepted_signatures.add(str(compact["geometry_signature"]))
        accepted_assignments.append(compact["_physical_assignment"])
    compact_bbox = compact.get("bbox_dbu") or {}
    compact_footprint = (
        int(compact_bbox["width"]) + int(compact_bbox["height"])
        if compact.get("stage5_eligible")
        else None
    )

    if config.random_target_count is not None:
        for ordinal in range(config.random_target_count):
            variant = f"sample_{ordinal:03d}"
            deadline = time.monotonic() + config.random_target_time_limit_s
            sample_attempts = []
            sample_result = None
            for factor in config.footprint_factors:
                limit = (
                    _footprint_limit(compact_footprint, factor)
                    if compact_footprint is not None else None
                )
                upper = min(
                    config.max_horizon_dbu,
                    frame_extent_dbu(config.target_dbu_nm, config.coordinate_frame),
                )
                target_seed = sampling_seed(
                    candidate,
                    random_seed=config.random_seed,
                    candidate_id=candidate_id,
                    polarity=polarity,
                    case_id=boundary_case["case_id"],
                    ordinal=ordinal,
                    footprint_factor=factor,
                )
                targets = sample_gap_targets(
                    candidate,
                    polarity,
                    target_dbu_nm=config.target_dbu_nm,
                    max_gap_dbu=min(upper, limit) if limit is not None else upper,
                    seed=target_seed,
                    footprint_limit_dbu=limit,
                    reference_footprint_dbu=compact_footprint,
                    boundary_evidence=compact.get("boundary_evidence"),
                    frame_upper_dbu=frame_extent_dbu(config.target_dbu_nm, config.coordinate_frame),
                )
                sample_result = _solve_phase(
                    candidate,
                    candidate_id,
                    polarity,
                    phase="random_target",
                    config=config,
                    hint=seed,
                    boundary_case=boundary_case,
                    boundary_score_bound=score,
                    boundary_score_exact=boundary_proven,
                    random_targets=targets,
                    footprint_limit_dbu=limit,
                    footprint_factor=factor,
                    forbidden_assignments=accepted_assignments,
                    forbidden_signatures=accepted_signatures,
                    deadline=deadline,
                )
                sample_attempts.extend(sample_result.pop("attempts", []))
                sample_result["sampling"] = {
                    **targets,
                    "footprint_factor": factor,
                    "footprint_limit_dbu": limit,
                }
                if sample_result.get("stage5_eligible"):
                    break
                if sample_result.get("status") == SolveStatus.SEARCH_TIMEOUT.value:
                    break
            assert sample_result is not None
            sample_result["attempts"] = sample_attempts
            sample_result["boundary_case_id"] = boundary_case["case_id"]
            sample_result["boundary_quality"] = boundary_quality
            case_result["variants"][variant] = _public_phase_result(
                sample_result, variant=variant
            )
            if sample_result.get("stage5_eligible"):
                accepted_signatures.add(str(sample_result["geometry_signature"]))
                accepted_assignments.append(sample_result["_physical_assignment"])
        return case_result

    for variant in ("wide", "tall"):
        deadline = time.monotonic() + config.phase_time_limit_s(variant)
        variant_attempts: list[dict[str, Any]] = []
        variant_result: dict[str, Any] | None = None
        factors: tuple[str | None, ...] = (
            tuple(config.footprint_factors) if compact_footprint is not None else (None,)
        )
        for factor in factors:
            limit = (
                _footprint_limit(compact_footprint, factor)
                if compact_footprint is not None and factor is not None
                else None
            )
            attempt = _solve_phase(
                candidate,
                candidate_id,
                polarity,
                phase=variant,
                config=config,
                footprint_limit_dbu=limit,
                footprint_factor=factor,
                hint=seed,
                forbidden_assignments=accepted_assignments,
                forbidden_signatures=accepted_signatures,
                deadline=deadline,
                boundary_case=boundary_case,
                boundary_score_bound=score,
                boundary_score_exact=boundary_proven,
            )
            variant_attempts.extend(attempt.pop("attempts", []))
            variant_result = attempt
            if attempt.get("stage5_eligible"):
                break
            if attempt.get("status") == SolveStatus.SEARCH_TIMEOUT.value:
                break
        assert variant_result is not None
        variant_result["attempts"] = variant_attempts
        variant_result["boundary_case_id"] = boundary_case["case_id"]
        variant_result["boundary_quality"] = boundary_quality
        case_result["variants"][variant] = _public_phase_result(
            variant_result, variant=variant
        )
        if variant_result.get("stage5_eligible"):
            accepted_signatures.add(str(variant_result["geometry_signature"]))
            accepted_assignments.append(variant_result["_physical_assignment"])
    return case_result


def solve_obligation(
    candidate: dict[str, Any],
    candidate_id: str,
    polarity: str,
    config: SolveConfig,
) -> dict[str, Any]:
    cases = plan_boundary_cases(candidate, polarity, config.target_dbu_nm)
    return {
        "polarity": polarity,
        "obligation": "PRESENT",
        "boundary_cases": [
            solve_boundary_case(
                candidate,
                candidate_id,
                polarity,
                config,
                boundary_case,
            )
            for boundary_case in cases
        ],
    }


def solve_candidate(
    candidate: dict[str, Any], index: int, config: SolveConfig
) -> dict[str, Any]:
    candidate_id = f"candidate_{index}"
    errors = validate_candidate_surface(candidate)
    if errors:
        raise InternalSolverError("; ".join(errors))
    polarities: dict[str, Any] = {}
    for polarity in ("pass", "violation"):
        if candidate.get(f"{polarity}_constraints") is None:
            polarities[polarity] = {
                "polarity": polarity,
                "obligation": "NULL",
                "reason": "Stage 3 candidate declares no obligation for this polarity",
            }
        else:
            polarities[polarity] = solve_obligation(
                candidate, candidate_id, polarity, config
            )
    return {"candidate_id": candidate_id, "polarities": polarities}


def _disable_stage5_eligibility(value: Any) -> None:
    if isinstance(value, dict):
        if "stage5_eligible" in value:
            value["stage5_eligible"] = False
        for item in value.values():
            _disable_stage5_eligibility(item)
    elif isinstance(value, list):
        for item in value:
            _disable_stage5_eligibility(item)


def _solution_counts(candidates: list[dict[str, Any]]) -> dict[str, int]:
    accepted = 0
    failed = 0
    obligations = 0
    null_polarities = 0
    boundary_cases = 0
    impossible_boundary_cases = 0
    for candidate in candidates:
        for polarity in candidate.get("polarities", {}).values():
            if polarity.get("obligation") == "NULL":
                null_polarities += 1
                continue
            obligations += 1
            for boundary_case in polarity.get("boundary_cases", []):
                boundary_cases += 1
                if boundary_case.get("case_status") in {
                    "IMPOSSIBLE",
                    SolveStatus.PROVEN_INFEASIBLE.value,
                }:
                    impossible_boundary_cases += 1
                for variant in boundary_case.get("variants", {}).values():
                    if variant.get("stage5_eligible"):
                        accepted += 1
                    else:
                        failed += 1
    return {
        "candidate_count": len(candidates),
        "obligation_count": obligations,
        "null_polarity_count": null_polarities,
        "boundary_case_count": boundary_cases,
        "impossible_boundary_case_count": impossible_boundary_cases,
        "eligible_solution_count": accepted,
        "noneligible_variant_count": failed,
    }


def require_nonempty_candidates(
    plan: dict[str, Any], *, label: str
) -> list[dict[str, Any]]:
    """Validate that an SSP/Stage-3 plan defines a non-empty list of candidate dicts."""
    candidates = plan.get("candidates")
    if (
        not isinstance(candidates, list)
        or not candidates
        or any(not isinstance(candidate, dict) for candidate in candidates)
    ):
        raise ValueError(f"{label}: expected a non-empty candidates list")
    return candidates


def solve_plan(
    plan: dict[str, Any], rule_key: str, config: SolveConfig | None = None
) -> dict[str, Any]:
    pdk = require_artifact_identity(
        plan,
        expected_schema=STAGE3_PLAN_SCHEMA,
        label=f"Stage 3 plan {rule_key}",
    )
    candidates = require_nonempty_candidates(
        plan, label=f"Stage 3 plan {rule_key}"
    )
    config = config or SolveConfig()
    require_cp_sat()
    started = time.monotonic()
    candidate_results: list[dict[str, Any]] = []
    internal_errors: list[dict[str, Any]] = []
    try:
        for index, candidate in enumerate(candidates):
            candidate_results.append(solve_candidate(candidate, index, config))
        processing_status = ProcessingStatus.COMPLETE.value
    except (InternalSolverError, OverflowError) as exc:
        processing_status = ProcessingStatus.INTERNAL_ERROR.value
        internal_errors.append(
            {
                "kind": type(exc).__name__,
                "message": str(exc),
                "candidate_id": f"candidate_{len(candidate_results)}",
            }
        )
        _disable_stage5_eligibility(candidate_results)

    summary = _solution_counts(candidate_results)
    summary["elapsed_s"] = time.monotonic() - started
    return {
        "schema": STAGE4_SOLVE_SCHEMA,
        "pdk": pdk,
        "built_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "rule_key": rule_key,
        "processing_status": processing_status,
        "source_stage3": {
            "schema": plan.get("schema"),
            "pdk": pdk,
            "global_id": plan.get("global_id"),
            "rule_id": plan.get("Rule ID"),
            "rule_type": plan.get("_rule_type"),
            "source_rule": plan.get("source_rule"),
        },
        "solve_profile": config.to_profile(),
        "summary": summary,
        "internal_errors": internal_errors,
        "candidates": candidate_results,
    }
