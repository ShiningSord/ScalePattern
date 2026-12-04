"""ASAP7 stream admission, translation-invariant signatures and Calibre-blind selection."""
from __future__ import annotations

from collections import deque
from itertools import pairwise
import math
from pathlib import Path
import re
from typing import Any

import gdstk

from scalepattern.artifact_io import read_json
from scalepattern.config.registry import ASAP7_DATA
from scalepattern.solver.signatures import digest
from .geometry_io import _canonical_ring


def allowed_layer_pairs() -> set[tuple[int, int]]:
    rows = read_json(ASAP7_DATA / "rules/asap7_layer_map.json")["layers"]
    pairs = {(r["gds_layer"], r["gds_datatype"]) for r in rows}
    if len(pairs) != len(rows) or len(rows) != 36:
        raise ValueError("unexpected ASAP7 layer map")
    return pairs


def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _crossing(a, b, c, d):
    return _orient(a, b, c) * _orient(a, b, d) < 0 and _orient(c, d, a) * _orient(c, d, b) < 0


def _coincident_same_direction(a, b, c, d):
    if _orient(a, b, c) or _orient(a, b, d):
        return False
    axis = 0 if a[0] != b[0] else 1
    x1, x2 = a[axis], b[axis]
    y1, y2 = c[axis], d[axis]
    return (x2 - x1) * (y2 - y1) > 0 and max(min(x1, x2), min(y1, y2)) < min(max(x1, x2), max(y1, y2))


def _first_invalid_pair(points):
    edges = list(zip(points, points[1:] + points[:1], strict=True))
    for i, (a, b) in enumerate(edges):
        for j, (c, d) in enumerate(edges[i + 2:], i + 2):
            if i == 0 and j == len(edges) - 1:
                continue
            if _crossing(a, b, c, d):
                return "proper_self_crossing_boundary", i, j
            if _coincident_same_direction(a, b, c, d):
                return "same_direction_overlapping_boundary", i, j
    return None


def _transverse_contact(points):
    size = len(points)
    for edge, a in enumerate(points):
        following = (edge + 1) % size
        b = points[following]
        if a == b:
            continue
        sides = [_orient(a, b, p) for p in points]
        axis = 0 if a[0] != b[0] else 1
        lower, upper = sorted((a[axis], b[axis]))
        for start, side in enumerate(sides):
            if side or not sides[start - 1]:
                continue
            traversal = [start]
            stop = (start + 1) % size
            while not sides[stop]:
                traversal.append(stop)
                stop = (stop + 1) % size
            if edge in traversal or following in traversal or sides[start - 1] * sides[stop] >= 0:
                continue
            if any(points[i] == b and points[j] == a for i, j in zip(traversal, traversal[1:])):
                continue
            scalars = [points[i][axis] for i in traversal]
            if max(scalars) > lower and min(scalars) < upper:
                return edge, traversal, [(start - 1) % size, stop]
    return None


def admit_asap7_gds(path: Path, expected_top: str, allowed_pairs: set[tuple[int, int]]) -> dict | None:
    """Common 0.5 nm pure-grid geometric admissibility check (zero Calibre usage)."""
    lib = gdstk.read_gds(str(path))
    top = lib.top_level()
    if (
        len(top) != 1
        or top[0].name != expected_top
        or not math.isclose(lib.unit, 1e-6, rel_tol=0, abs_tol=1e-18)
        or not math.isclose(lib.precision, 0.5e-9, rel_tol=0, abs_tol=1e-18)
    ):
        return {"code": "unexpected_top_or_stream_units"}
    polys = top[0].get_polygons(apply_repetitions=True, include_paths=True)
    if not polys or {(p.layer, p.datatype) for p in polys} - allowed_pairs or any(c.labels for c in lib.cells):
        return {"code": "unexpected_drawing_record"}
    scale = lib.unit / lib.precision
    for index, poly in enumerate(polys):
        coords = poly.points * scale
        if not (abs(coords - coords.round()) <= 1e-6).all():
            return {"code": "off_grid_vertex", "polygon_index": index}
        pts = [tuple(xy) for xy in coords.round().astype("int64").tolist()]
        if invalid := _first_invalid_pair(pts):
            code, i, j = invalid
            return {"code": code, "cell": expected_top, "polygon_index": index,
                    "layer": poly.layer, "datatype": poly.datatype, "nonadjacent_edges": [i, j]}
        if tc := _transverse_contact(pts):
            edge, traversal, _ = tc
            code = "transverse_collinear_self_crossing" if len(traversal) > 1 else "transverse_vertex_self_crossing"
            return {"code": code, "cell": expected_top, "polygon_index": index,
                    "layer": poly.layer, "datatype": poly.datatype, "crossed_edge": edge}
        double_area = sum(ax * by - ay * bx for (ax, ay), (bx, by) in pairwise(pts + pts[:1]))
        if not double_area or len(set(pts)) < 3:
            return {"code": "zero_area_boundary_on_stream_grid", "polygon_index": index,
                    "distinct_vertices": len(set(pts))}
    return None


def select_multi10_exports(admitted_rows: list[dict], topology_keys: list[str], variants: list[str], per_polarity: int = 5) -> list[dict]:
    """Select <=5 PASS + <=5 VIOL per rule by deduplicated geometry and topology round-robin."""
    case_ordinals: dict[tuple[int, str, str], int] = {}
    enriched = []
    for r in admitted_rows:
        ord_i = int(r["candidate_id"].removeprefix("candidate_"))
        ck = (ord_i, r["polarity"], r["boundary_case_id"])
        order = case_ordinals.setdefault(ck, len(case_ordinals))
        enriched.append({
            **r,
            "candidate_ordinal": ord_i,
            "case_order": order,
            "variant_order": variants.index(r["variant"]),
            "structural_key": topology_keys[ord_i],
            "geometry_key": r["gds_signature"],
        })
    selected = []
    for label in ("pass", "violation"):
        queues = {tk: deque() for tk in topology_keys}
        seen = set()
        for row in sorted((x for x in enriched if x["polarity"] == label),
                          key=lambda x: (x["candidate_ordinal"], x["case_order"], x["variant_order"])):
            if row["geometry_key"] in seen:
                continue
            queues[row["structural_key"]].append(row)
            seen.add(row["geometry_key"])
        active = deque(q for q in queues.values() if q)
        taken = 0
        while active and taken < per_polarity:
            q = active.popleft()
            row = q.popleft()
            selected.append(row)
            taken += 1
            if q:
                active.append(q)
    return selected


def polygon_ring(points):
    # Remove repeated and straight-through vertices before normalizing the ring.
    points = [tuple(point) for point, previous in zip(points, points[-1:] + points[:-1])
              if point != previous]
    ring = []
    for a, b, c in zip(points[-1:] + points[:-1], points, points[1:] + points[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ex, ey = c[0] - b[0], c[1] - b[1]
        if dx * ey != dy * ex or dx * ex + dy * ey <= 0:
            ring.append(b)
    return _canonical_ring(ring)


def gds_signatures_with_dbu(path: Path, expected_dbu_nm: float = 0.5) -> dict[str, Any]:
    """Compute canonical topology, exact translation-normalized GDS, and edge-gap vectors.

    Gap lengths and coordinates use the stream database unit.
    """
    library = gdstk.read_gds(str(path))
    tops = library.top_level()
    expected_precision = expected_dbu_nm * 1e-9
    if len(tops) != 1 or not math.isclose(library.precision, expected_precision, rel_tol=0, abs_tol=1e-18):
        raise ValueError(f"{path}: expected one top cell on {expected_dbu_nm} nm grid (got {library.precision})")
    scale = library.unit / library.precision
    rings = []
    xs, ys = set(), set()
    for polygon in tops[0].get_polygons(apply_repetitions=True, include_paths=True):
        coords = polygon.points * scale
        snapped = coords.round()
        if not (abs(coords - snapped) <= 1e-6).all():
            raise ValueError(f"{path}: flattened vertices are off the stream grid")
        ring = polygon_ring(snapped.astype("int64").tolist())
        xs.update(p[0] for p in ring)
        ys.update(p[1] for p in ring)
        rings.append((polygon.layer, polygon.datatype, ring))
    if not rings:
        raise ValueError(f"{path}: empty GDS geometry")
    x, y = sorted(xs), sorted(ys)
    xr, yr = {p: n for n, p in enumerate(x)}, {p: n for n, p in enumerate(y)}
    exact = sorted(
        (layer, datatype, tuple((a - x[0], b - y[0]) for a, b in ring))
        for layer, datatype, ring in rings
    )
    topology = sorted(
        (layer, datatype, tuple((xr[a], yr[b]) for a, b in ring))
        for layer, datatype, ring in rings
    )
    gaps = tuple(b - a for axis in (x, y) for a, b in zip(axis, axis[1:]))
    return {
        "topology_signature": digest(topology),
        "gds_signature": digest(exact),
        "gds_gaps": gaps,
    }


def separated_count(vectors, threshold=0.05):
    """Count farthest-first representatives using normalized L1 edge-gap distance."""
    if not vectors:
        return 0
    remaining = list(vectors[1:])
    nearest = [math.inf] * len(remaining)
    selected = vectors[0]
    count = 1
    while remaining:
        for i, vector in enumerate(remaining):
            norm = sum(vector) + sum(selected)
            distance = sum(abs(a - b) for a, b in zip(vector, selected, strict=True))
            nearest[i] = min(nearest[i], distance / norm if norm else 0.0)
        index = max(range(len(nearest)), key=nearest.__getitem__)
        if nearest[index] < threshold:
            break
        selected = remaining.pop(index)
        nearest.pop(index)
        count += 1
    return count


_CAND_NAME_RE = re.compile(
    r"^(?P<rule>.+?)__candidate_(?P<cand>\d+)__(?P<pol>pass|violation)__(?P<case>.+?)__(?P<var>[^/]+)\.gds$"
)
_VARIANT_RANK = {"compact": 0, "sample_000": 1, "sample_001": 2}
def select_one_pair_exports(admitted_rows: list[dict]) -> list[dict]:
    """Pick the first static filename-ranked layout for each rule and polarity."""
    first = {}
    for row in admitted_rows:
        name = Path(row["gds"]).name
        match = _CAND_NAME_RE.fullmatch(name)
        if not match:
            raise ValueError(f"unexpected ScalePattern filename {name}")
        rank = (int(match["cand"]), _VARIANT_RANK.get(match["var"], 99), match["case"], name)
        key = row["rule_id"], row["expected_label"]
        if key not in first or rank < first[key][0]:
            first[key] = rank, row
    return [first[key][1] for key in sorted(first)]
