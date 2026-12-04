"""Independent exact-integer Stage 4 solution evaluator."""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Mapping

from .boundary import polarity_constraints
from .config import SolveConfig
from .coordinate_frame import validate_frame_coordinates
from .geometry import (
    CoordinateMap,
    active_coordinate_indices,
    geometry_signature,
    materialize_layers_dbu,
    measure_constraint_dbu,
    point_coordinates_dbu,
    selected_constraints,
    validate_coordinate_order,
)
from .units import (
    ceil_fraction,
    floor_fraction,
    fraction_json,
    measurement_dimension,
    solver_unit_label,
    threshold_to_grid_fraction,
    threshold_to_nm_fraction,
)


def constraint_satisfied_exact(
    constraint: dict[str, Any], measured_dbu: int, target_dbu_nm: Fraction
) -> bool:
    """Evaluate the authored operator directly; do not use compiler intervals."""

    measured_nm = Fraction(measured_dbu) * (
        target_dbu_nm ** measurement_dimension(constraint)
    )
    threshold_nm = threshold_to_nm_fraction(constraint)
    if constraint.get("kind") == "point_distance":
        if threshold_nm < 0:
            raise ValueError("point_distance threshold must be nonnegative")
        threshold_nm = threshold_nm ** 2
    op = constraint.get("op_literal")
    if op == "<":
        return measured_nm < threshold_nm
    if op == "<=":
        return measured_nm <= threshold_nm
    if op == ">":
        return measured_nm > threshold_nm
    if op == ">=":
        return measured_nm >= threshold_nm
    if op == "==":
        return measured_nm == threshold_nm
    if op == "!=":
        return measured_nm != threshold_nm
    raise ValueError(f"unsupported constraint operator: {op!r}")


def evaluate_solution(
    candidate: dict[str, Any],
    polarity: str,
    coordinates: CoordinateMap,
    config: SolveConfig,
    *,
    variant: str,
    boundary_case: dict[str, Any] | None = None,
    footprint_limit_dbu: int | None = None,
    forbidden_signatures: set[str] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    measurements: list[dict[str, Any]] = []
    dbu = config.target_dbu_fraction

    active = active_coordinate_indices(candidate, polarity)
    errors.extend(validate_coordinate_order(active, coordinates))
    errors.extend(validate_frame_coordinates(coordinates, config.target_dbu_nm, config.coordinate_frame))

    group_indices = {"support": 0, polarity: 0}
    measured_by_polarity_index: dict[int, int] = {}
    for group, constraint in selected_constraints(candidate, polarity):
        group_index = group_indices[group]
        group_indices[group] += 1
        measured = measure_constraint_dbu(constraint, coordinates)
        satisfied = constraint_satisfied_exact(constraint, measured, dbu)
        if not satisfied:
            errors.append(
                f"{group}:{constraint.get('id')} does not satisfy authored "
                f"operator {constraint.get('op_literal')}"
            )
        dimension = measurement_dimension(constraint)
        measurements.append(
            {
                "id": constraint.get("id"),
                "group": group,
                "constraint_index": group_index,
                "kind": constraint.get("kind"),
                "value_dbu": measured,
                "units_dbu": solver_unit_label(constraint),
                "value_physical_exact": fraction_json(Fraction(measured) * (dbu ** dimension)),
                "physical_units": "nm^2" if dimension == 2 else "nm",
                "op_literal": constraint.get("op_literal"),
                "threshold_literal": constraint.get("threshold_literal"),
                "satisfied": satisfied,
            }
        )
        if constraint.get("kind") == "point_distance":
            a, b = point_coordinates_dbu(constraint, coordinates)
            measurements[-1].update({
                "measurement_space": "squared_distance",
                "point_a_dbu": {"x": a[0], "y": a[1]},
                "point_b_dbu": {"x": b[0], "y": b[1]},
                "dx_dbu": abs(b[0] - a[0]), "dy_dbu": abs(b[1] - a[1]),
            })
        if group == polarity:
            measured_by_polarity_index[group_index] = measured

    boundary_evidence: dict[str, Any] | None = None
    if boundary_case is not None:
        boundary_errors, boundary_evidence = _evaluate_boundary_evidence(
            candidate,
            polarity,
            measured_by_polarity_index,
            config,
            boundary_case,
        )
        errors.extend(boundary_errors)

    layers: dict[str, Any] = {}
    bbox: dict[str, int] = {}
    absolute: dict[str, dict[int, int]] = {"x": {}, "y": {}}
    signature: str | None = None
    try:
        layers, bbox, absolute = materialize_layers_dbu(candidate, coordinates)
        width = int(bbox["width"])
        height = int(bbox["height"])
        if variant == "wide" and width < height + 1:
            errors.append("wide variant does not satisfy W >= H + 1 DBU")
        if variant == "tall" and height < width + 1:
            errors.append("tall variant does not satisfy H >= W + 1 DBU")
        if variant not in {
            "compact",
            "wide",
            "tall",
            "feasibility",
            "boundary_max",
            "boundary_total",
            "random_target",
        }:
            errors.append(f"unknown variant {variant!r}")
        if footprint_limit_dbu is not None and width + height > footprint_limit_dbu:
            errors.append("variant exceeds its compact-relative footprint limit")
        signature = geometry_signature(layers)
        if signature in (forbidden_signatures or set()):
            errors.append("physical geometry duplicates an accepted variant")
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"physical materialization failed: {exc}")

    return {
        "status": "VALID" if not errors else "INVALID_EVALUATION",
        "valid": not errors,
        "errors": errors,
        "measurements_dbu": measurements,
        "layers_dbu": layers,
        "bbox_dbu": bbox,
        "absolute_coordinates_dbu": {
            axis: {str(index): value for index, value in sorted(absolute[axis].items())}
            for axis in ("x", "y")
        },
        "geometry_signature": signature,
        "boundary_evidence": boundary_evidence,
    }


def _independent_boundary_targets(
    constraint: dict[str, Any], config: SolveConfig
) -> list[tuple[str, int]]:
    threshold = threshold_to_grid_fraction(constraint, config.target_dbu_nm)
    op = constraint.get("op_literal")
    if op == "<":
        return [("upper", ceil_fraction(threshold) - 1)]
    if op == "<=":
        return [("upper", floor_fraction(threshold))]
    if op == ">":
        return [("lower", floor_fraction(threshold) + 1)]
    if op == ">=":
        return [("lower", ceil_fraction(threshold))]
    if op == "==":
        return [] if threshold.denominator != 1 else [("exact", int(threshold))]
    if op == "!=":
        if threshold.denominator == 1:
            value = int(threshold)
            return [("lower", value - 1), ("upper", value + 1)]
        return [
            ("lower", floor_fraction(threshold)),
            ("upper", ceil_fraction(threshold)),
        ]
    raise ValueError(f"unsupported constraint operator: {op!r}")


def _evaluate_boundary_evidence(
    candidate: dict[str, Any],
    polarity: str,
    measurements: Mapping[int, int],
    config: SolveConfig,
    boundary_case: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    """Recompute case-local evidence from Stage 3 literals, independently."""

    errors: list[str] = []
    constraints = polarity_constraints(candidate, polarity)
    recorded_targets = boundary_case.get("targets") or []
    if len(recorded_targets) != len(constraints):
        errors.append("boundary target inventory length disagrees with selected polarity")
    target_by_index = {
        item.get("constraint_index"): item
        for item in recorded_targets
        if isinstance(item, dict)
    }
    driver = boundary_case.get("driver")
    evidence: list[dict[str, Any]] = []
    coverage_ok = True
    for index, constraint in enumerate(constraints):
        measured = measurements[index]
        choices = _independent_boundary_targets(constraint, config)
        record = target_by_index.get(index)
        if record is None:
            errors.append(f"missing boundary target for constraint index {index}")
            continue
        expected_alternatives = [
            {"side": side, "value_dbu": value} for side, value in choices
        ]
        if (
            record.get("constraint_id") != str(constraint.get("id"))
            or record.get("operator") != constraint.get("op_literal")
            or record.get("alternatives") != expected_alternatives
        ):
            errors.append(
                f"boundary target compiler/evaluator disagreement for "
                f"{constraint.get('id')!r}"
            )
        if not choices:
            errors.append(
                f"constraint {constraint.get('id')!r} equality is not representable"
            )
            continue
        selected_side = (
            str(driver.get("side"))
            if isinstance(driver, dict) and driver.get("constraint_index") == index
            else None
        )
        if selected_side is not None:
            selected = next(
                (item for item in choices if item[0] == selected_side), None
            )
            if selected is None:
                errors.append(
                    f"boundary driver side {selected_side!r} is invalid for "
                    f"{constraint.get('id')!r}"
                )
                continue
        else:
            selected = min(
                choices,
                key=lambda item: (
                    abs(measured - item[1]),
                    0 if item[0] == "lower" else 1,
                ),
            )
        side, target = selected
        slack = abs(measured - target)
        covered = True
        if selected_side == "lower":
            covered = measured <= target
        elif selected_side == "upper":
            covered = measured >= target
        if not covered:
            coverage_ok = False
            errors.append(
                f"boundary case side guard failed for {constraint.get('id')!r} "
                f"{selected_side}"
            )
        evidence.append(
            {
                "constraint_id": str(constraint.get("id")),
                "constraint_index": index,
                "kind": constraint.get("kind"),
                "operator": constraint.get("op_literal"),
                "threshold_grid": fraction_json(
                    threshold_to_grid_fraction(constraint, config.target_dbu_nm)
                ),
                "units_dbu": solver_unit_label(constraint),
                "selected_side": side,
                "target_dbu": target,
                "measured_dbu": measured,
                "slack_dbu": slack,
                "driver": selected_side is not None,
                "side_covered": covered,
            }
        )
    slacks = [item["slack_dbu"] for item in evidence]
    return errors, {
        "case_id": boundary_case.get("case_id"),
        "driver": driver,
        "coverage_status": "COVERED" if coverage_ok else "NOT_COVERED",
        "constraints": evidence,
        "max_slack": max(slacks, default=0),
        "total_slack": sum(slacks),
        "slack_scope": "selected_polarity_constraints_only",
    }
