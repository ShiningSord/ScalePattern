"""Validate explicit source units without inferring or rewriting rule data."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

LENGTH_TYPES = frozenset({"W", "S", "L", "EN", "EX", "P", "O", "OV"})
LENGTH_UNITS = frozenset({"nm", "um"})
AREA_UNITS = frozenset({"nm^2", "um^2"})
PHYSICAL_UNITS = LENGTH_UNITS | AREA_UNITS


class SourceUnitError(ValueError):
    """The source corpus cannot be processed without a source correction."""


def validate_source_units(rows: Iterable[Mapping[str, Any]], *, label: str = "source") -> None:
    """Preflight the entire input; explicit qualitative null pairs are legal."""
    errors: list[str] = []
    for index, row in enumerate(rows):
        identity = f"{label}[{index}] global_id={row.get('global_id')!r} Rule ID={row.get('Rule ID')!r}"
        missing = {"Value", "Units"} - row.keys()
        if missing:
            errors.append(f"{identity}: missing fields {sorted(missing)}")
            continue
        value, unit = row["Value"], row["Units"]
        if value is None:
            if unit is not None:
                errors.append(f"{identity}: Value=null requires Units=null")
            continue
        if isinstance(value, str) and not value.strip():
            errors.append(f"{identity}: empty Value; use explicit null for a qualitative rule")
            continue
        if not isinstance(unit, str) or unit not in PHYSICAL_UNITS:
            errors.append(f"{identity}: invalid source Units {unit!r}")
            continue
        rule_type = row.get("_rule_type")
        if rule_type is None:
            matches = set(str(row.get("Rule ID", "")).split(".")) & (LENGTH_TYPES | {"A"})
            rule_type = next(iter(matches)) if len(matches) == 1 else None
        if rule_type == "A" and unit not in AREA_UNITS:
            errors.append(f"{identity}: area rule requires area Units, got {unit!r}")
        elif isinstance(rule_type, str) and rule_type in LENGTH_TYPES and unit not in LENGTH_UNITS:
            errors.append(f"{identity}: length rule requires length Units, got {unit!r}")
    if errors:
        raise SourceUnitError("source-unit preflight failed:\n" + "\n".join(errors))
