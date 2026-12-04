"""Stage 5 GDS serialization and absolute integer-DBU readback checks."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import GDS_UNIT_M
from .layer_map import GdsLayer


GDS_TIMESTAMP = dt.datetime(2000, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class ExportProfile:
    pdk: str
    target_dbu_nm: str
    stage4_strategy: str = "boundary_first_lexicographic_v1"
    gds_unit_m: float = GDS_UNIT_M
    coordinate_frame: dict[str, Any] | None = None

    @property
    def target_dbu_decimal(self) -> Decimal:
        return Decimal(self.target_dbu_nm)

    @property
    def precision_m(self) -> float:
        return float(self.target_dbu_decimal * Decimal("1e-9"))


@dataclass(frozen=True)
class SolutionPlan:
    rule_key: str
    source_solve_result: Path
    solution: dict[str, Any]
    status: str
    reason: str | None
    filename: str | None
    cell_name: str | None
    layers_dbu: dict[str, Any] | None
    mappings: dict[str, GdsLayer]
    polygon_count: int


def sanitize_name(value: str, *, max_length: int = 120) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.$-]+", "_", value)[:max_length] or "solution"
    if cleaned == ".":
        return "_dot_"
    if cleaned == "..":
        return "_dot_dot_"
    return cleaned


def cell_name(value: str) -> str:
    """Return an ASCII GDS structure name within the 32-byte format limit."""

    return sanitize_name(value, max_length=32)


def solution_filename(rule_key: str, solution: dict[str, Any]) -> str:
    identity = "__".join(
        sanitize_name(str(solution[field]), max_length=48)
        for field in ("candidate_id", "polarity", "boundary_case_id", "variant")
    )
    return f"{sanitize_name(rule_key, max_length=64)}__{identity}.gds"


def _validate_layers_dbu(
    layers: Any,
    *,
    label: str,
    layer_map: dict[str, GdsLayer],
    issues: list[str],
) -> tuple[dict[str, Any] | None, dict[str, GdsLayer], int]:
    if not isinstance(layers, dict) or not layers:
        issues.append(f"{label}: exportable solution requires non-empty layers_dbu")
        return None, {}, 0
    resolved: dict[str, GdsLayer] = {}
    polygon_count = 0
    for layer_name, payload in layers.items():
        layer_label = f"{label}.layers_dbu[{layer_name!r}]"
        if not isinstance(layer_name, str) or not layer_name:
            issues.append(f"{layer_label}: layer name must be a non-empty string")
            continue
        if not isinstance(payload, dict):
            issues.append(f"{layer_label}: layer payload must be an object")
            continue
        if payload.get("measurement_only") is True or payload.get("role") in {
            "measurement",
            "measurement_only",
        }:
            issues.append(f"{layer_label}: measurement-only geometry cannot be emitted")
        polygons = payload.get("polygons")
        if not isinstance(polygons, list) or not polygons:
            issues.append(f"{layer_label}: polygons must be a non-empty array")
            continue
        mapping = layer_map.get(layer_name)
        if mapping is None:
            issues.append(f"{layer_label}: missing legal selected-PDK layer mapping")
        else:
            resolved[layer_name] = mapping
        for polygon_index, polygon in enumerate(polygons):
            polygon_label = f"{layer_label}.polygons[{polygon_index}]"
            if not isinstance(polygon, dict):
                issues.append(f"{polygon_label}: polygon must be an object")
                continue
            measurement_only = polygon.get("measurement_only") is True or polygon.get(
                "role"
            ) in {"measurement", "measurement_only"}
            if measurement_only:
                issues.append(
                    f"{polygon_label}: measurement-only geometry cannot be emitted"
                )
            points = polygon.get("points")
            if not isinstance(points, list) or len(points) < 3:
                issues.append(f"{polygon_label}: points must contain at least 3 vertices")
                continue
            valid_polygon = not measurement_only
            integer_points: list[tuple[int, int]] = []
            for point_index, point in enumerate(points):
                point_label = f"{polygon_label}.points[{point_index}]"
                if not isinstance(point, list) or len(point) != 2:
                    issues.append(f"{point_label}: point must be [x, y]")
                    valid_polygon = False
                    continue
                if any(isinstance(coordinate, bool) or not isinstance(coordinate, int) for coordinate in point):
                    issues.append(f"{point_label}: coordinates must be integer DBU values")
                    valid_polygon = False
                    continue
                integer_points.append((point[0], point[1]))
            if valid_polygon:
                signed_twice_area = sum(
                    x1 * y2 - x2 * y1
                    for (x1, y1), (x2, y2) in zip(
                        integer_points, integer_points[1:] + integer_points[:1]
                    )
                )
                if signed_twice_area == 0:
                    issues.append(f"{polygon_label}: polygon area must be non-zero")
                    valid_polygon = False
            if valid_polygon:
                polygon_count += 1
    if polygon_count == 0:
        issues.append(f"{label}: exportable solution has no valid DBU polygon")
    return layers, resolved, polygon_count


def _write_solution_gds(path: Path, item: SolutionPlan, profile: ExportProfile) -> None:
    try:
        import gdstk
    except ModuleNotFoundError as exc:  # pragma: no cover
        raise RuntimeError("gdstk is required for Stage 5 GDS export") from exc
    if item.layers_dbu is None or item.cell_name is None:
        raise RuntimeError("cannot serialize a skipped solution")
    scale_dbu_to_user = profile.target_dbu_decimal / Decimal("1000")
    library = gdstk.Library(unit=profile.gds_unit_m, precision=profile.precision_m)
    cell = library.new_cell(item.cell_name)
    for layer_name, payload in item.layers_dbu.items():
        mapping = item.mappings[layer_name]
        for polygon in payload["polygons"]:
            points = [
                (
                    float(Decimal(x) * scale_dbu_to_user),
                    float(Decimal(y) * scale_dbu_to_user),
                )
                for x, y in polygon["points"]
            ]
            cell.add(
                gdstk.Polygon(
                    points, layer=mapping.layer, datatype=mapping.datatype
                )
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    library.write_gds(str(path), timestamp=GDS_TIMESTAMP)


def _canonical_ring(points):
    points = tuple(tuple(p) for p in points)
    if len(points) > 1 and points[0] == points[-1]:
        points = points[:-1]
    if not points:
        raise RuntimeError("empty GDS polygon")
    # Vertex start and winding are serialization details; location is not.
    return min(ring[i:] + ring[:i] for ring in (points, points[::-1]) for i in range(len(ring)))


def _readback_gds(path: Path, item: SolutionPlan, profile: ExportProfile) -> None:
    import gdstk

    library = gdstk.read_gds(str(path))
    if not math.isclose(library.unit, profile.gds_unit_m, rel_tol=0, abs_tol=1e-18):
        raise RuntimeError(f"{path}: GDS unit readback mismatch")
    if not math.isclose(
        library.precision,
        profile.precision_m,
        rel_tol=0,
        abs_tol=1e-18,
    ):
        raise RuntimeError(f"{path}: GDS precision readback mismatch")
    if len(library.cells) != 1 or library.cells[0].name != item.cell_name:
        raise RuntimeError(f"{path}: GDS cell identity mismatch")
    cell = library.cells[0]
    if cell.references or cell.paths:
        raise RuntimeError(f"{path}: unexpected GDS placement reference or path")
    scale = float(profile.target_dbu_decimal / Decimal("1000"))
    actual_vertices = Counter()
    for polygon in cell.polygons:
        if polygon.repetition.size > 1:
            raise RuntimeError(f"{path}: unexpected polygon placement repetition")
        points = []
        for point in polygon.points:
            converted = []
            for value in point:
                dbu = float(value) / scale
                if not math.isfinite(dbu) or abs(dbu - round(dbu)) > 1e-6:
                    raise RuntimeError(f"{path}: off-grid GDS vertex readback")
                converted.append(round(dbu))
            points.append(converted)
        actual_vertices[(polygon.layer, polygon.datatype, _canonical_ring(points))] += 1
    expected_vertices = Counter()
    for name, payload in (item.layers_dbu or {}).items():
        mapping = item.mappings[name]
        for polygon in payload["polygons"]:
            expected_vertices[(mapping.layer, mapping.datatype, _canonical_ring(polygon["points"]))] += 1
    if actual_vertices != expected_vertices:
        raise RuntimeError(f"{path}: absolute GDS coordinate readback mismatch")
    actual: Counter[tuple[int, int]] = Counter()
    for polygon in library.cells[0].polygons:
        actual[(polygon.layer, polygon.datatype)] += 1
    expected: Counter[tuple[int, int]] = Counter()
    if item.layers_dbu is not None:
        for name, mapping in item.mappings.items():
            expected[(mapping.layer, mapping.datatype)] += len(
                item.layers_dbu[name]["polygons"]
            )
    if actual != expected or sum(actual.values()) != item.polygon_count:
        raise RuntimeError(f"{path}: GDS layer/datatype or polygon-count mismatch")
