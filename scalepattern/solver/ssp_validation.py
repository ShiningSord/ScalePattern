"""Pure geometric validation for Symbolic Squish Pattern (SSP) constraints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GRID_MIN = 0
GRID_MAX = 128

Point = tuple[int, int]  # x, y
Segment = tuple[Point, Point]


@dataclass
class ValidationReport:
    """Accumulates geometric validation errors across SSP candidates."""

    errors: list[str] = field(default_factory=list)

    def extend(self, other: "ValidationReport") -> None:
        self.errors.extend(other.errors)


def validate_ssp_geometry(obj: dict[str, Any]) -> ValidationReport:
    """Validate pure geometric topology and constraint primitives on an SSP object."""
    report = ValidationReport()
    candidates = obj.get("candidates") or []
    has_pass = False
    has_violation = False

    for idx, candidate in enumerate(candidates):
        path = f"candidates[{idx}]"
        topology = candidate.get("topology") or {}
        report.extend(validate_topology(topology, path))

        for group_key in ("support_constraints", "pass_constraints", "violation_constraints"):
            constraints = candidate.get(group_key)
            if group_key == "pass_constraints" and constraints is not None:
                has_pass = True
            if group_key == "violation_constraints" and constraints is not None:
                has_violation = True
            if constraints is None:
                continue
            if not isinstance(constraints, list):
                report.errors.append(f"{path}.{group_key} must be an array or null")
                continue
            report.extend(validate_constraint_group(constraints, f"{path}.{group_key}"))

    if obj.get("status") == "LLM_PLANNED":
        if not has_pass:
            report.errors.append("solved SSP requires at least one non-null pass_constraints group")
        if not has_violation:
            report.errors.append("solved SSP requires at least one non-null violation_constraints group")

    return report


def validate_topology(topology: dict[str, Any], path: str) -> ValidationReport:
    """Validate disjoint component/rectangle identifiers and non-degenerate rectangles."""
    report = ValidationReport()
    component_ids: set[str] = set()
    layers = topology.get("layers") or {}
    for layer_name, layer in layers.items():
        components = layer.get("components") or []
        for comp_idx, component in enumerate(components):
            comp_path = f"{path}.topology.layers.{layer_name}.components[{comp_idx}]"
            comp_id = component.get("id")
            if comp_id in component_ids:
                report.errors.append(f"{comp_path}.id duplicates component id {comp_id!r}")
            component_ids.add(comp_id)
            rect_ids: set[str] = set()
            for rect_idx, rect in enumerate(component.get("rects") or []):
                rect_path = f"{comp_path}.rects[{rect_idx}]"
                rect_id = rect.get("id")
                if rect_id in rect_ids:
                    report.errors.append(f"{rect_path}.id duplicates rect id {rect_id!r}")
                rect_ids.add(rect_id)
                rc = rect.get("rc")
                if not isinstance(rc, list) or len(rc) != 4:
                    report.errors.append(f"{rect_path}.rc must be [row_start,row_end,col_start,col_end]")
                    continue
                r0, r1, c0, c1 = rc
                if not (r0 < r1 and c0 < c1):
                    report.errors.append(f"{rect_path}.rc must have row_start < row_end and col_start < col_end")
    return report


def validate_constraint_group(constraints: list[dict[str, Any]], path: str) -> ValidationReport:
    """Validate one constraint list (`support_`, `pass_`, or `violation_constraints`)."""
    report = ValidationReport()
    ids: set[str] = set()
    for idx, constraint in enumerate(constraints):
        constraint_path = f"{path}[{idx}]"
        constraint_id = constraint.get("id")
        if constraint_id in ids:
            report.errors.append(f"{constraint_path}.id duplicates constraint id {constraint_id!r}")
        ids.add(constraint_id)
        kind = constraint.get("kind")
        if kind == "line_distance":
            report.extend(validate_line_distance(constraint, constraint_path))
        elif kind == "point_distance":
            report.extend(validate_point_distance(constraint, constraint_path))
        elif kind == "orthogonal_region_area":
            report.extend(validate_orthogonal_region_area(constraint, constraint_path))
        else:
            report.errors.append(f"{constraint_path}.kind unsupported constraint kind {kind!r}")
    return report


def validate_point_distance(constraint: dict[str, Any], path: str) -> ValidationReport:
    """Check a diagonal `point_distance` endpoint pair and threshold unit."""
    report = ValidationReport()
    if not threshold_units_in(constraint, {"nm", "um"}):
        report.errors.append(f"{path}.threshold_literal.units must be 'nm' or 'um' for point_distance")
    points = []
    for key in ("point_a", "point_b"):
        point = constraint.get(key)
        if (
            not isinstance(point, list)
            or len(point) != 2
            or any(type(index) is not int or not GRID_MIN <= index <= GRID_MAX for index in point)
        ):
            report.errors.append(f"{path}.{key} must be [y_pos, x_pos] integers in [0, 128]")
        else:
            points.append(point)
    if len(points) == 2 and any(a == b for a, b in zip(*points)):
        report.errors.append(f"{path}: point_distance requires distinct row and column indices (diagonal points)")
    value = (constraint.get("threshold_literal") or {}).get("value")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value < 0:
        report.errors.append(f"{path}: point_distance threshold must be nonnegative")
    return report


def validate_line_distance(constraint: dict[str, Any], path: str) -> ValidationReport:
    """Check `line_distance` axis alignment, coordinate refs, and threshold units."""
    report = ValidationReport()
    axis = constraint.get("axis")
    expected_axis = {"H": "x", "V": "y"}.get(axis)
    if expected_axis is None:
        report.errors.append(f"{path}.axis must be H or V")
        return report
    if not threshold_units_in(constraint, {"nm", "um"}):
        report.errors.append(f"{path}.threshold_literal.units must be 'nm' or 'um' for line_distance")
    for key in ("coord_a", "coord_b"):
        coord = constraint.get(key)
        coord_path = f"{path}.{key}"
        report.extend(validate_coord_ref(coord, coord_path))
        if isinstance(coord, dict) and coord.get("axis") != expected_axis:
            report.errors.append(
                f"{coord_path}.axis must be {expected_axis!r} when line_distance.axis is {axis!r}"
            )
    return report


def validate_coord_ref(coord: Any, path: str) -> ValidationReport:
    """Validate one `{axis, pos}` symbolic grid reference."""
    report = ValidationReport()
    if not isinstance(coord, dict):
        report.errors.append(f"{path} must be an object")
        return report
    axis = coord.get("axis")
    pos = coord.get("pos")
    if axis not in {"x", "y"}:
        report.errors.append(f"{path}.axis must be 'x' or 'y'")
    if not isinstance(pos, int):
        report.errors.append(f"{path}.pos must be an integer")
    elif not (GRID_MIN <= pos <= GRID_MAX):
        report.errors.append(f"{path}.pos must be in [{GRID_MIN}, {GRID_MAX}]")
    return report


def validate_orthogonal_region_area(constraint: dict[str, Any], path: str) -> ValidationReport:
    """Validate outer and hole loops for `orthogonal_region_area`."""
    report = ValidationReport()
    if not threshold_units_in(constraint, {"nm^2", "um^2"}):
        report.errors.append(
            f"{path}.threshold_literal.units must be 'nm^2' or 'um^2' for orthogonal_region_area"
        )
    outer_report, outer = validate_loop(constraint.get("outer"), f"{path}.outer")
    report.extend(outer_report)
    holes: list[list[Point]] = []
    for idx, hole_loop in enumerate(constraint.get("holes") or []):
        hole_report, hole = validate_loop(hole_loop, f"{path}.holes[{idx}]")
        report.extend(hole_report)
        if hole:
            holes.append(hole)
    if outer and not report.errors:
        for idx, hole in enumerate(holes):
            report.extend(validate_hole(outer, hole, f"{path}.holes[{idx}]"))
        for i in range(len(holes)):
            for j in range(i + 1, len(holes)):
                if loops_intersect(holes[i], holes[j]) or point_in_or_on_loop(holes[i][0], holes[j]):
                    report.errors.append(f"{path}.holes[{i}] overlaps or nests inside holes[{j}]")
                elif point_in_or_on_loop(holes[j][0], holes[i]):
                    report.errors.append(f"{path}.holes[{j}] overlaps or nests inside holes[{i}]")
    return report


def threshold_units_in(constraint: dict[str, Any], units: set[str]) -> bool:
    threshold = constraint.get("threshold_literal")
    return isinstance(threshold, dict) and threshold.get("units") in units


def validate_loop(loop: Any, path: str) -> tuple[ValidationReport, list[Point] | None]:
    report = ValidationReport()
    if not isinstance(loop, list):
        report.errors.append(f"{path} must be an array of [y,x] vertices")
        return report, None
    points: list[Point] = []
    for idx, vertex in enumerate(loop):
        vertex_path = f"{path}[{idx}]"
        if not isinstance(vertex, list) or len(vertex) != 2:
            report.errors.append(f"{vertex_path} must be [y,x]")
            continue
        y, x = vertex
        if not isinstance(y, int) or not isinstance(x, int):
            report.errors.append(f"{vertex_path} coordinates must be integers")
            continue
        if not (GRID_MIN <= y <= GRID_MAX and GRID_MIN <= x <= GRID_MAX):
            report.errors.append(f"{vertex_path} coordinates must be in [{GRID_MIN}, {GRID_MAX}]")
            continue
        points.append((x, y))
    if len(points) >= 2 and points[0] == points[-1]:
        points = points[:-1]
    if len(points) < 4:
        report.errors.append(f"{path} must have at least four distinct implicit-closure vertices")
        return report, None
    for idx, segment in enumerate(loop_segments(points)):
        (x0, y0), (x1, y1) = segment
        if x0 == x1 and y0 == y1:
            report.errors.append(f"{path} edge {idx} has zero length")
        elif x0 != x1 and y0 != y1:
            report.errors.append(f"{path} edge {idx} is not horizontal or vertical")
    if polygon_area2(points) == 0:
        report.errors.append(f"{path} has zero signed area")
    if has_self_intersection(points):
        report.errors.append(f"{path} self-intersects")
    return report, points


def loop_segments(points: list[Point]) -> list[Segment]:
    return [(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]


def polygon_area2(points: list[Point]) -> int:
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in loop_segments(points))


def has_self_intersection(points: list[Point]) -> bool:
    segments = loop_segments(points)
    n = len(segments)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if segments_intersect(segments[i], segments[j]):
                return True
    return False


def validate_hole(outer: list[Point], hole: list[Point], path: str) -> ValidationReport:
    report = ValidationReport()
    if loops_intersect(outer, hole):
        report.errors.append(f"{path} intersects the outer loop")
        return report
    for point in hole:
        if point_on_loop_boundary(point, outer):
            report.errors.append(f"{path} touches the outer loop boundary")
            break
        if not point_inside_loop(point, outer):
            report.errors.append(f"{path} is not strictly inside the outer loop")
            break
    return report


def loops_intersect(a: list[Point], b: list[Point]) -> bool:
    return any(segments_intersect(seg_a, seg_b) for seg_a in loop_segments(a) for seg_b in loop_segments(b))


def point_in_or_on_loop(point: Point, loop: list[Point]) -> bool:
    return point_on_loop_boundary(point, loop) or point_inside_loop(point, loop)


def point_on_loop_boundary(point: Point, loop: list[Point]) -> bool:
    return any(point_on_segment(point, segment) for segment in loop_segments(loop))


def point_on_segment(point: Point, segment: Segment) -> bool:
    (x, y) = point
    (x0, y0), (x1, y1) = segment
    return (
        min(x0, x1) <= x <= max(x0, x1)
        and min(y0, y1) <= y <= max(y0, y1)
        and cross((x1 - x0, y1 - y0), (x - x0, y - y0)) == 0
    )


def point_inside_loop(point: Point, loop: list[Point]) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in loop_segments(loop):
        if y0 == y1:
            continue
        low_y, high_y = min(y0, y1), max(y0, y1)
        if low_y <= y < high_y and x0 + (y - y0) * (x1 - x0) / (y1 - y0) > x:
            inside = not inside
    return inside


def segments_intersect(a: Segment, b: Segment) -> bool:
    (p1, p2), (q1, q2) = a, b
    o1, o2 = orientation(p1, p2, q1), orientation(p1, p2, q2)
    o3, o4 = orientation(q1, q2, p1), orientation(q1, q2, p2)
    if o1 == 0 and point_on_segment(q1, a):
        return True
    if o2 == 0 and point_on_segment(q2, a):
        return True
    if o3 == 0 and point_on_segment(p1, b):
        return True
    if o4 == 0 and point_on_segment(p2, b):
        return True
    return (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0)


def orientation(a: Point, b: Point, c: Point) -> int:
    value = cross((b[0] - a[0], b[1] - a[1]), (c[0] - a[0], c[1] - a[1]))
    if value == 0:
        return 0
    return 1 if value > 0 else -1


def cross(a: Point, b: Point) -> int:
    return a[0] * b[1] - a[1] * b[0]
