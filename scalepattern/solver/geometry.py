"""Integer DBU geometry helpers shared by Stage 4 solving and evaluation."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Iterator, Mapping


CoordinateMap = Mapping[str, Mapping[int, int]]


def iter_rects(candidate: dict[str, Any]) -> Iterator[tuple[str, Any, Any, tuple[int, int, int, int]]]:
    topology = candidate.get("topology") or {}
    for layer_name in sorted((topology.get("layers") or {})):
        layer = topology["layers"][layer_name]
        for component in layer.get("components") or []:
            component_id = component.get("id")
            for rect in component.get("rects") or []:
                rc = rect.get("rc")
                if isinstance(rc, list) and len(rc) == 4:
                    yield (
                        str(layer_name),
                        component_id,
                        rect.get("id"),
                        tuple(int(value) for value in rc),
                    )


def selected_constraints(candidate: dict[str, Any], polarity: str) -> list[tuple[str, dict[str, Any]]]:
    if polarity not in {"pass", "violation"}:
        raise ValueError(f"unsupported polarity: {polarity!r}")
    primary_key = f"{polarity}_constraints"
    primary = candidate.get(primary_key)
    if primary is None:
        raise ValueError(f"{primary_key} is null and has no solve obligation")
    selected: list[tuple[str, dict[str, Any]]] = []
    selected.extend(("support", item) for item in (candidate.get("support_constraints") or []))
    selected.extend((polarity, item) for item in primary)
    return selected


def normalize_loop(loop: Iterable[Iterable[Any]]) -> list[tuple[int, int]]:
    points = [(int(row), int(col)) for row, col in loop]
    if len(points) >= 2 and points[0] == points[-1]:
        points.pop()
    if len(points) < 4:
        raise ValueError("orthogonal loop must contain at least four distinct vertices")
    return points


def _add_constraint_coordinates(
    constraint: dict[str, Any], x_indices: set[int], y_indices: set[int]
) -> None:
    kind = constraint.get("kind")
    if kind == "point_distance":
        for row, col in (constraint["point_a"], constraint["point_b"]):
            y_indices.add(int(row))
            x_indices.add(int(col))
        return
    if kind == "line_distance":
        axis = "x" if constraint.get("axis") == "H" else "y"
        a = constraint.get("coord_a") or {}
        b = constraint.get("coord_b") or {}
        if a.get("axis") != axis or b.get("axis") != axis:
            raise ValueError(f"line_distance {constraint.get('id')!r} has axis mismatch")
        target = x_indices if axis == "x" else y_indices
        target.update((int(a["pos"]), int(b["pos"])))
        return
    if kind == "orthogonal_region_area":
        loops = [constraint.get("outer") or [], *(constraint.get("holes") or [])]
        for loop in loops:
            for row, col in normalize_loop(loop):
                y_indices.add(row)
                x_indices.add(col)
        return
    raise ValueError(f"unsupported constraint kind: {kind!r}")


def active_coordinate_indices(candidate: dict[str, Any], polarity: str) -> dict[str, tuple[int, ...]]:
    x_indices: set[int] = set()
    y_indices: set[int] = set()
    for _layer, _component, _rect, (row0, row1, col0, col1) in iter_rects(candidate):
        y_indices.update((row0, row1))
        x_indices.update((col0, col1))
    for _group, constraint in selected_constraints(candidate, polarity):
        _add_constraint_coordinates(constraint, x_indices, y_indices)
    if not x_indices or not y_indices:
        raise ValueError("candidate must contain physical topology on both axes")
    return {"x": tuple(sorted(x_indices)), "y": tuple(sorted(y_indices))}


def physical_edge_indices(candidate: dict[str, Any]) -> dict[str, tuple[int, ...]]:
    x_indices: set[int] = set()
    y_indices: set[int] = set()
    for _layer, _component, _rect, (row0, row1, col0, col1) in iter_rects(candidate):
        y_indices.update((row0, row1))
        x_indices.update((col0, col1))
    if not x_indices or not y_indices:
        raise ValueError("candidate has no physical topology rectangles")
    return {"x": tuple(sorted(x_indices)), "y": tuple(sorted(y_indices))}


def active_bbox_indices(candidate: dict[str, Any]) -> dict[str, int]:
    physical = physical_edge_indices(candidate)
    return {
        "min_x": physical["x"][0],
        "max_x": physical["x"][-1],
        "min_y": physical["y"][0],
        "max_y": physical["y"][-1],
    }


def _coordinate(coordinates: CoordinateMap, axis: str, index: int) -> int:
    try:
        value = coordinates[axis][index]
    except KeyError as exc:
        raise ValueError(f"missing active {axis} coordinate {index}") from exc
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"coordinate {axis}[{index}] must be an integer DBU")
    return value


def loop_twice_signed_area_dbu2(loop: Iterable[Iterable[Any]], coordinates: CoordinateMap) -> int:
    points = normalize_loop(loop)
    total = 0
    for position, (row0, col0) in enumerate(points):
        row1, col1 = points[(position + 1) % len(points)]
        x0 = _coordinate(coordinates, "x", col0)
        y0 = _coordinate(coordinates, "y", row0)
        x1 = _coordinate(coordinates, "x", col1)
        y1 = _coordinate(coordinates, "y", row1)
        total += x0 * y1 - x1 * y0
    return total


def loop_area_dbu2(loop: Iterable[Iterable[Any]], coordinates: CoordinateMap) -> int:
    twice = abs(loop_twice_signed_area_dbu2(loop, coordinates))
    if twice % 2:
        raise ValueError("orthogonal integer loop produced a non-integral DBU^2 area")
    return twice // 2


def measure_constraint_dbu(constraint: dict[str, Any], coordinates: CoordinateMap) -> int:
    kind = constraint.get("kind")
    if kind == "point_distance":
        a, b = point_coordinates_dbu(constraint, coordinates)
        return (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
    if kind == "line_distance":
        axis = "x" if constraint.get("axis") == "H" else "y"
        a = int((constraint.get("coord_a") or {})["pos"])
        b = int((constraint.get("coord_b") or {})["pos"])
        return abs(_coordinate(coordinates, axis, b) - _coordinate(coordinates, axis, a))
    if kind == "orthogonal_region_area":
        outer = loop_area_dbu2(constraint.get("outer") or [], coordinates)
        holes = sum(
            loop_area_dbu2(hole, coordinates)
            for hole in (constraint.get("holes") or [])
        )
        return outer - holes
    raise ValueError(f"unsupported constraint kind: {kind!r}")


def point_coordinates_dbu(
    constraint: dict[str, Any], coordinates: CoordinateMap
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return physical (x, y) endpoints; authored vertices are [row, column]."""
    a, b = constraint["point_a"], constraint["point_b"]
    return (
        (_coordinate(coordinates, "x", a[1]), _coordinate(coordinates, "y", a[0])),
        (_coordinate(coordinates, "x", b[1]), _coordinate(coordinates, "y", b[0])),
    )


def validate_coordinate_order(
    active: Mapping[str, Iterable[int]], coordinates: CoordinateMap
) -> list[str]:
    errors: list[str] = []
    for axis in ("x", "y"):
        indices = tuple(active[axis])
        if not indices:
            errors.append(f"{axis}: no active coordinates")
            continue
        values = [_coordinate(coordinates, axis, index) for index in indices]

        for left_index, right_index, left, right in zip(
            indices, indices[1:], values, values[1:]
        ):
            if right < left + 1:
                errors.append(
                    f"{axis}: active indices {left_index} < {right_index} are not "
                    "strictly separated by one DBU"
                )
    return errors


def coordinates_to_json(coordinates: CoordinateMap) -> dict[str, dict[str, int]]:
    return {
        axis: {str(index): int(value) for index, value in sorted(coordinates[axis].items())}
        for axis in ("x", "y")
    }


def materialize_layers_dbu(
    candidate: dict[str, Any], coordinates: CoordinateMap
) -> tuple[dict[str, Any], dict[str, int], dict[str, dict[int, int]]]:
    bbox_indices = active_bbox_indices(candidate)
    origin_x = _coordinate(coordinates, "x", bbox_indices["min_x"])
    origin_y = _coordinate(coordinates, "y", bbox_indices["min_y"])
    width = _coordinate(coordinates, "x", bbox_indices["max_x"]) - origin_x
    height = _coordinate(coordinates, "y", bbox_indices["max_y"]) - origin_y
    if width < 1 or height < 1:
        raise ValueError("physical topology bbox must be nondegenerate")

    layers: dict[str, Any] = {}
    for layer_name, component_id, rect_id, (row0, row1, col0, col1) in iter_rects(candidate):
        left = _coordinate(coordinates, "x", col0)
        right = _coordinate(coordinates, "x", col1)
        bottom = _coordinate(coordinates, "y", row0)
        top = _coordinate(coordinates, "y", row1)
        if right <= left or top <= bottom:
            raise ValueError(f"physical rectangle {rect_id!r} is degenerate")
        layers.setdefault(layer_name, {"polygons": []})["polygons"].append(
            {
                "component_id": component_id,
                "rect_id": rect_id,
                "points": [
                    [left, bottom],
                    [right, bottom],
                    [right, top],
                    [left, top],
                ],
            }
        )
    for layer in layers.values():
        layer["polygons"].sort(
            key=lambda polygon: (
                str(polygon.get("component_id")),
                str(polygon.get("rect_id")),
                polygon["points"],
            )
        )
    absolute = {
        "x": {
            index: _coordinate(coordinates, "x", index)
            for index in coordinates["x"]
        },
        "y": {
            index: _coordinate(coordinates, "y", index)
            for index in coordinates["y"]
        },
    }
    bbox = {
        "x_min": origin_x,
        "y_min": origin_y,
        "x_max": origin_x + width,
        "y_max": origin_y + height,
        "width": width,
        "height": height,
        "origin_x_dbu": origin_x,
        "origin_y_dbu": origin_y,
    }
    return layers, bbox, absolute


def geometry_signature(layers_dbu: Mapping[str, Any]) -> str:
    # Normalize only the diversity key; emitted coordinates stay absolute.
    points = [point for layer in layers_dbu.values() for polygon in layer.get("polygons", []) for point in polygon.get("points", [])]
    ox = min((p[0] for p in points), default=0)
    oy = min((p[1] for p in points), default=0)
    canonical: list[dict[str, Any]] = []
    for layer_name in sorted(layers_dbu):
        polygons = layers_dbu[layer_name].get("polygons") or []
        canonical_polygons = sorted(
            [[[int(point[0]) - ox, int(point[1]) - oy] for point in polygon.get("points") or []] for polygon in polygons]
        )
        canonical.append({"layer": layer_name, "polygons": canonical_polygons})
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def physical_edge_assignment(
    candidate: dict[str, Any], coordinates: CoordinateMap
) -> tuple[tuple[str, int, int], ...]:
    physical = physical_edge_indices(candidate)
    return tuple(
        (axis, index, _coordinate(coordinates, axis, index))
        for axis in ("x", "y")
        for index in physical[axis]
    )
