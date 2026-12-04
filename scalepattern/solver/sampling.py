"""Deterministic target sampling for physical, translation-invariant gaps."""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

from .coordinate_frame import FRAME_LAST_INDEX
from .geometry import physical_edge_indices, selected_constraints
from .units import compile_constraint_comparison


def sampling_seed(
    candidate: dict[str, Any],
    *,
    random_seed: int,
    candidate_id: str,
    polarity: str,
    case_id: str,
    ordinal: int,
    footprint_factor: str,
) -> int:
    payload = json.dumps(
        [random_seed, candidate_id, polarity, case_id, ordinal, footprint_factor, candidate],
        sort_keys=True,
        separators=(",", ":"),
    )
    return int.from_bytes(hashlib.sha256(payload.encode()).digest()[:4], "big")


def sample_gap_targets(
    candidate: dict[str, Any],
    polarity: str,
    *,
    target_dbu_nm: str,
    max_gap_dbu: int,
    seed: int,
    footprint_limit_dbu: int | None = None,
    reference_footprint_dbu: int | None = None,
    boundary_evidence: dict[str, Any] | None = None,
    frame_upper_dbu: int | None = None,
) -> dict[str, Any]:
    """Sample desired gaps; all coupled constraints remain in the CP model."""
    physical = physical_edge_indices(candidate)
    direct_bounds = {}
    zero_boundary = bool(boundary_evidence is not None and
                         boundary_evidence.get("max_slack") == 0)
    fixed_targets = {row["constraint_id"]: row["target_dbu"]
                     for row in (boundary_evidence or {}).get("constraints", [])}
    for _group, constraint in selected_constraints(candidate, polarity):
        if constraint["kind"] != "line_distance":
            continue
        axis = "x" if constraint["axis"] == "H" else "y"
        left, right = sorted((
            int(constraint["coord_a"]["pos"]), int(constraint["coord_b"]["pos"])
        ))
        comparison = compile_constraint_comparison(constraint, target_dbu_nm)
        if comparison.tautology or comparison.bound is None:
            continue
        lower, upper = direct_bounds.get((axis, left, right), (1, max_gap_dbu))
        if comparison.operator in {">=", "=="}:
            lower = max(lower, comparison.bound)
        if comparison.operator in {"<=", "=="}:
            upper = min(upper, comparison.bound)
        if zero_boundary and _group != "support" and constraint["id"] in fixed_targets:
            lower = upper = int(fixed_targets[constraint["id"]])
        direct_bounds[axis, left, right] = lower, upper

    generator = random.Random(seed)
    targets = []
    for axis in ("x", "y"):
        for left, right in zip(physical[axis], physical[axis][1:]):
            lower, upper = direct_bounds.get((axis, left, right), (1, max_gap_dbu))
            if left == 0 and right == FRAME_LAST_INDEX and frame_upper_dbu is not None:
                lower = upper = frame_upper_dbu
            if lower > upper:
                raise ValueError(f"inconsistent sampling interval for {axis}[{left},{right}]")
            targets.append({
                "axis": axis,
                "left": left,
                "right": right,
                "lower_dbu": lower,
                "upper_dbu": upper,
                "target_dbu": lower,
            })
    if footprint_limit_dbu is None:
        for gap in targets:
            gap["target_dbu"] = generator.randint(gap["lower_dbu"], gap["upper_dbu"])
        return {"seed": seed, "gaps": targets}

    # Sample a total size, then a bounded random allocation of its free budget.
    # This prevents infeasible oversized targets from collapsing onto the same
    # flat L1 projection at the footprint boundary.
    minimum = sum(gap["lower_dbu"] for gap in targets)
    maximum = min(footprint_limit_dbu, sum(gap["upper_dbu"] for gap in targets))
    if minimum > maximum:
        raise ValueError("sampling bounds exceed the feasible footprint budget")
    reference = min(maximum, max(minimum, reference_footprint_dbu or minimum))
    total = generator.randint(reference, maximum)
    remaining = total - minimum
    active = {i: gap["upper_dbu"] - gap["lower_dbu"]
              for i, gap in enumerate(targets) if gap["upper_dbu"] > gap["lower_dbu"]}
    weights = {i: generator.expovariate(1.0) for i in active}
    while remaining and active:
        weight_sum = sum(weights[i] for i in active)
        shares = {i: remaining * weights[i] / weight_sum for i in active}
        capped = [i for i in active if shares[i] >= active[i]]
        if capped:
            for i in capped:
                targets[i]["target_dbu"] += active[i]
                remaining -= active.pop(i)
            continue
        allocations = {i: int(shares[i]) for i in active}
        residual = remaining - sum(allocations.values())
        for i in sorted(active, key=lambda i: shares[i] - allocations[i], reverse=True)[:residual]:
            allocations[i] += 1
        for i, amount in allocations.items():
            targets[i]["target_dbu"] += amount
        remaining = 0
    assert remaining == 0
    assert sum(gap["target_dbu"] for gap in targets) == total
    return {"seed": seed, "target_footprint_dbu": total, "gaps": targets}
