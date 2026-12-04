"""Canonical Stage 4 boundary-case planning and exact evidence helpers."""

from __future__ import annotations

from typing import Any

from .units import (
    compile_constraint_boundary,
    fraction_json,
    solver_unit_label,
)


def polarity_constraints(
    candidate: dict[str, Any], polarity: str
) -> list[dict[str, Any]]:
    if polarity not in {"pass", "violation"}:
        raise ValueError(f"unsupported polarity: {polarity!r}")
    value = candidate.get(f"{polarity}_constraints")
    if value is None:
        raise ValueError(f"{polarity}_constraints is null")
    if not isinstance(value, list):
        raise ValueError(f"{polarity}_constraints must be an array or null")
    return value


def _target_record(
    constraint: dict[str, Any],
    constraint_index: int,
    target_dbu_nm: Any,
    *,
    driver_index: int | None,
    driver_side: str | None,
) -> dict[str, Any]:
    boundary = compile_constraint_boundary(constraint, target_dbu_nm)
    alternatives = [
        {"side": side, "value_dbu": target}
        for side, target in zip(boundary.sides, boundary.targets)
    ]
    is_driver = constraint_index == driver_index
    if boundary.operator == "!=":
        mode = "DRIVER_SIDE" if is_driver else "NEAREST_SIDE"
        selected_side = driver_side if is_driver else None
    else:
        mode = "SINGLE"
        selected_side = boundary.sides[0] if boundary.sides else None
    return {
        "constraint_id": str(constraint.get("id")),
        "constraint_index": constraint_index,
        "kind": constraint.get("kind"),
        "operator": boundary.operator,
        "threshold_grid": fraction_json(boundary.threshold),
        "units_dbu": solver_unit_label(constraint),
        "target_mode": mode,
        "selected_side": selected_side,
        "alternatives": alternatives,
        "representable": not boundary.impossible,
    }


def plan_boundary_cases(
    candidate: dict[str, Any], polarity: str, target_dbu_nm: Any
) -> list[dict[str, Any]]:
    """Return stable, ordered single or per-constraint lower/upper cases."""

    constraints = polarity_constraints(candidate, polarity)
    neq_indices = [
        index
        for index, constraint in enumerate(constraints)
        if constraint.get("op_literal") == "!="
    ]
    descriptors: list[tuple[str, int | None, str | None]] = (
        [("single", None, None)]
        if not neq_indices
        else [
            (f"neq-{index:03d}-{side}", index, side)
            for index in neq_indices
            for side in ("lower", "upper")
        ]
    )
    cases: list[dict[str, Any]] = []
    for ordinal, (case_id, driver_index, side) in enumerate(descriptors):
        targets = [
            _target_record(
                constraint,
                index,
                target_dbu_nm,
                driver_index=driver_index,
                driver_side=side,
            )
            for index, constraint in enumerate(constraints)
        ]
        driver: dict[str, Any] | None = None
        status = "RUNNABLE"
        failure_reason: str | None = None
        if driver_index is not None:
            driver_target = targets[driver_index]
            selected = next(
                item
                for item in driver_target["alternatives"]
                if item["side"] == side
            )
            driver = {
                "constraint_id": driver_target["constraint_id"],
                "constraint_index": driver_index,
                "side": side,
                "target_dbu": selected["value_dbu"],
                "units_dbu": driver_target["units_dbu"],
            }
            if selected["value_dbu"] < 0:
                status = "IMPOSSIBLE"
                failure_reason = (
                    "nonnegative measurement cannot cover "
                    f"{driver['constraint_id']} {side} side at "
                    f"{selected['value_dbu']} {driver['units_dbu']}"
                )
        cases.append(
            {
                "case_id": case_id,
                "ordinal": ordinal,
                "status": status,
                "failure_reason": failure_reason,
                "driver": driver,
                "targets": targets,
            }
        )
    return cases


def validate_boundary_result_inventory(
    result: dict[str, Any], plan: dict[str, Any], *, label: str
) -> None:
    result_candidates = result.get("candidates") or []
    plan_candidates = plan.get("candidates") or []
    if len(result_candidates) != len(plan_candidates):
        raise ValueError(f"{label}: candidate inventory mismatch")
    profile = result.get("solve_profile") or {}
    target_dbu_nm = profile.get("target_dbu_nm")
    if profile.get("strategy") != "boundary_first_lexicographic_v1":
        raise ValueError(f"{label}: not a boundary-first solve profile")
    for index, (candidate_result, candidate_plan) in enumerate(
        zip(result_candidates, plan_candidates)
    ):
        if candidate_result.get("candidate_id") != f"candidate_{index}":
            raise ValueError(f"{label}: candidate order/identity mismatch")
        for polarity_name in ("pass", "violation"):
            polarity = (candidate_result.get("polarities") or {}).get(polarity_name)
            if not isinstance(polarity, dict):
                raise ValueError(f"{label}: missing {polarity_name} polarity")
            source_constraints = candidate_plan.get(f"{polarity_name}_constraints")
            if source_constraints is None:
                if polarity.get("obligation") != "NULL" or "boundary_cases" in polarity:
                    raise ValueError(
                        f"{label}: null {polarity_name} polarity was expanded"
                    )
                continue
            expected = plan_boundary_cases(
                candidate_plan, polarity_name, target_dbu_nm
            )
            actual = polarity.get("boundary_cases") or []
            expected_identity = [
                (case["case_id"], case["ordinal"], case["driver"], case["targets"])
                for case in expected
            ]
            actual_identity = [
                (case.get("case_id"), case.get("ordinal"), case.get("driver"), case.get("targets"))
                for case in actual
            ]
            if actual_identity != expected_identity:
                raise ValueError(
                    f"{label}: {polarity_name} boundary-case inventory/order mismatch"
                )
            for case in actual:
                variants = case.get("variants") or {}
                if variants and set(variants) != set(profile.get("variants", ())):
                    raise ValueError(f"{label}: variant inventory differs from solve profile")
                signatures = [
                    variant.get("geometry_signature")
                    for variant in (case.get("variants") or {}).values()
                    if variant.get("stage5_eligible")
                ]
                if len(signatures) != len(set(signatures)):
                    raise ValueError(
                        f"{label}: duplicate eligible geometry inside "
                        f"{case.get('case_id')}"
                    )
                for name, variant in (case.get("variants") or {}).items():
                    if (
                        variant.get("variant") != name
                        or variant.get("boundary_case_id") != case.get("case_id")
                    ):
                        raise ValueError(
                            f"{label}: incomplete variant identity for "
                            f"{case.get('case_id')}/{name}"
                        )
