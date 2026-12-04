"""Exact decimal, rational, and integer-grid helpers for Stage 4."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any


LENGTH_UNITS = {"nm": 1, "um": 1_000}
AREA_UNITS = {"nm^2": 1, "um^2": 1_000_000}


class DbuUnrepresentable(ValueError):
    """Raised when an authored equality has no point on the selected DBU grid."""


def exact_decimal(value: Any, *, label: str = "numeric value") -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{label} must be a finite decimal")
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} must be a finite decimal") from exc
    if not decimal.is_finite():
        raise ValueError(f"{label} must be a finite decimal")
    return decimal


def exact_fraction(value: Any, *, label: str = "numeric value") -> Fraction:
    return Fraction(exact_decimal(value, label=label))


def threshold_to_nm_fraction(constraint: dict[str, Any]) -> Fraction:
    threshold = constraint.get("threshold_literal") or {}
    units = threshold.get("units")
    value = exact_fraction(threshold.get("value"), label="threshold value")
    if units in LENGTH_UNITS:
        return value * LENGTH_UNITS[str(units)]
    if units in AREA_UNITS:
        return value * AREA_UNITS[str(units)]
    raise ValueError(f"unsupported threshold units: {units!r}")


def measurement_dimension(constraint: dict[str, Any]) -> int:
    """Dimension of the solver measurement (point distance is squared)."""
    kind = constraint.get("kind")
    units = (constraint.get("threshold_literal") or {}).get("units")
    if kind == "line_distance" and units in LENGTH_UNITS:
        return 1
    if kind == "point_distance" and units in LENGTH_UNITS:
        return 2
    if kind == "orthogonal_region_area" and units in AREA_UNITS:
        return 2
    raise ValueError(
        f"constraint {constraint.get('id')!r} has incompatible kind/units: "
        f"{kind!r}/{units!r}"
    )


def threshold_to_grid_fraction(
    constraint: dict[str, Any], target_dbu_nm: Any
) -> Fraction:
    dbu = exact_fraction(target_dbu_nm, label="target_dbu_nm")
    if dbu <= 0:
        raise ValueError("target_dbu_nm must be positive")
    dimension = measurement_dimension(constraint)
    threshold = threshold_to_nm_fraction(constraint)
    if constraint.get("kind") == "point_distance":
        if threshold < 0:
            raise ValueError("point_distance threshold must be nonnegative")
        threshold = threshold ** 2
    return threshold / (dbu ** dimension)


def floor_fraction(value: Fraction) -> int:
    return value.numerator // value.denominator


def ceil_fraction(value: Fraction) -> int:
    return -((-value.numerator) // value.denominator)


@dataclass(frozen=True)
class IntegerComparison:
    operator: str
    bound: int | None
    tautology: bool = False
    impossible: bool = False


@dataclass(frozen=True)
class DiscreteBoundary:
    """Exact boundary values for an integer DBU/DBU² measurement."""

    operator: str
    threshold: Fraction
    targets: tuple[int, ...]
    sides: tuple[str, ...]
    impossible: bool = False


def compile_integer_comparison(operator: Any, threshold: Fraction) -> IntegerComparison:
    op = str(operator)
    if op == "<":
        return IntegerComparison("<=", ceil_fraction(threshold) - 1)
    if op == "<=":
        return IntegerComparison("<=", floor_fraction(threshold))
    if op == ">":
        return IntegerComparison(">=", floor_fraction(threshold) + 1)
    if op == ">=":
        return IntegerComparison(">=", ceil_fraction(threshold))
    integral = threshold.denominator == 1
    if op == "==":
        return IntegerComparison("==", int(threshold), impossible=not integral)
    if op == "!=":
        return IntegerComparison("!=", int(threshold) if integral else None, tautology=not integral)
    raise ValueError(f"unsupported constraint operator: {operator!r}")


def compile_discrete_boundary(operator: Any, threshold: Fraction) -> DiscreteBoundary:
    """Compile exact closest legal lattice boundary values without approximation."""

    op = str(operator)
    if op == "<":
        return DiscreteBoundary(op, threshold, (ceil_fraction(threshold) - 1,), ("upper",))
    if op == "<=":
        return DiscreteBoundary(op, threshold, (floor_fraction(threshold),), ("upper",))
    if op == ">":
        return DiscreteBoundary(op, threshold, (floor_fraction(threshold) + 1,), ("lower",))
    if op == ">=":
        return DiscreteBoundary(op, threshold, (ceil_fraction(threshold),), ("lower",))
    integral = threshold.denominator == 1
    if op == "==":
        if not integral:
            return DiscreteBoundary(op, threshold, (), (), impossible=True)
        return DiscreteBoundary(op, threshold, (int(threshold),), ("exact",))
    if op == "!=":
        if integral:
            value = int(threshold)
            return DiscreteBoundary(op, threshold, (value - 1, value + 1), ("lower", "upper"))
        return DiscreteBoundary(
            op,
            threshold,
            (floor_fraction(threshold), ceil_fraction(threshold)),
            ("lower", "upper"),
        )
    raise ValueError(f"unsupported constraint operator: {operator!r}")


def compile_constraint_boundary(
    constraint: dict[str, Any], target_dbu_nm: Any
) -> DiscreteBoundary:
    return compile_discrete_boundary(
        constraint.get("op_literal"),
        threshold_to_grid_fraction(constraint, target_dbu_nm),
    )


def compile_constraint_comparison(
    constraint: dict[str, Any], target_dbu_nm: Any
) -> IntegerComparison:
    comparison = compile_integer_comparison(
        constraint.get("op_literal"),
        threshold_to_grid_fraction(constraint, target_dbu_nm),
    )
    if comparison.impossible:
        raise DbuUnrepresentable(
            f"constraint {constraint.get('id')!r} equality is not representable "
            f"at target DBU {target_dbu_nm} nm"
        )
    return comparison


def fraction_json(value: Fraction) -> dict[str, int]:
    return {"numerator": value.numerator, "denominator": value.denominator}


def solver_unit_label(constraint: dict[str, Any]) -> str:
    return "DBU^2" if measurement_dimension(constraint) == 2 else "DBU"
