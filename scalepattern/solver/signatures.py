"""Canonical structural and executable SSP signature helpers."""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from typing import Any

STRUCTURE_VERSION = "layered-arrangement-v1"
PHYSICAL_STRUCTURE_VERSION = "physical-layered-arrangement-v2"
EXECUTABLE_VERSION = "oriented-coordinate-bindings-v1"


def canonical_bytes(value: Any) -> bytes:
    """Serialize JSON canonically for deterministic digest calculation."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def digest(value: Any) -> str:
    """Return the SHA-256 hex digest of canonically serialized JSON."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def rectangles(candidate: dict) -> list[tuple[str, tuple[int, ...]]]:
    """Return `(layer_name, (y0, y1, x0, x1))` tuples from an SSP candidate."""
    return [
        (layer, tuple(rect["rc"]))
        for layer, data in sorted(candidate["topology"]["layers"].items())
        for component in data["components"]
        for rect in component["rects"]
    ]


def _collapse(matrix: tuple) -> tuple:
    while True:
        original = matrix
        rows = tuple(row for i, row in enumerate(matrix) if i == 0 or row != matrix[i - 1])
        columns = tuple(zip(*rows))
        columns = tuple(col for i, col in enumerate(columns) if i == 0 or col != columns[i - 1])
        matrix = tuple(zip(*columns))
        if matrix == original:
            return matrix


def structure_normal_form(candidate: dict, physical_layers: dict | None = None) -> dict:
    """Compute D4 symmetry-canonical layered occupancy normal form for one candidate."""
    rects = rectangles(candidate)
    if physical_layers is not None:
        rects = [("GDS:" + physical_layers[layer], rc) for layer, rc in rects]
    if not rects:
        raise ValueError("structural comparison requires physical rectangles")
    layers = sorted({name for name, _ in rects})
    bits = {name: 1 << i for i, name in enumerate(layers)}
    ys = sorted({p for _, rc in rects for p in rc[:2]})
    xs = sorted({p for _, rc in rects for p in rc[2:]})
    yi, xi = {p: i for i, p in enumerate(ys)}, {p: i for i, p in enumerate(xs)}
    cells = [[0] * (len(xs) - 1) for _ in range(len(ys) - 1)]
    for layer, (y0, y1, x0, x1) in rects:
        if y0 >= y1 or x0 >= x1:
            raise ValueError("non-positive rectangle")
        for y in range(yi[y0], yi[y1]):
            for x in range(xi[x0], xi[x1]):
                cells[y][x] |= bits[layer]
    grid = _collapse(tuple(tuple(row) for row in cells))
    forms = []
    for _ in range(4):
        forms.extend((grid, tuple(tuple(reversed(row)) for row in grid)))
        grid = tuple(zip(*grid[::-1]))
    return {
        "contract": PHYSICAL_STRUCTURE_VERSION if physical_layers is not None else STRUCTURE_VERSION,
        "layers": layers,
        "cells": min(forms),
    }


def structural_key(candidate: dict, physical_layers: dict | None = None) -> str:
    """Return the symmetry-canonical structural digest for one SSP candidate."""
    return digest(structure_normal_form(candidate, physical_layers))


def _loop(points: list, coordinates: dict) -> tuple:
    vertices = tuple((coordinates["y"][y], coordinates["x"][x]) for y, x in points)
    if len(vertices) > 1 and vertices[0] == vertices[-1]:
        vertices = vertices[:-1]
    alternatives = []
    for seq in (vertices, vertices[::-1]):
        alternatives.extend(seq[i:] + seq[:i] for i in range(len(seq)))
    return min(alternatives)


def executable_normal_form(candidate: dict) -> dict:
    """Compute the normalized symbolic constraint and rectangle binding form."""
    rects = rectangles(candidate)
    indices = {"y": {0, 128}, "x": {0, 128}}
    for _, (y0, y1, x0, x1) in rects:
        indices["y"].update((y0, y1))
        indices["x"].update((x0, x1))
    for group in ("support_constraints", "pass_constraints", "violation_constraints"):
        for item in candidate[group] or []:
            if item["kind"] == "line_distance":
                for coord in (item["coord_a"], item["coord_b"]):
                    indices[coord["axis"]].add(coord["pos"])
            elif item["kind"] == "point_distance":
                for y, x in (item["point_a"], item["point_b"]):
                    indices["y"].add(y)
                    indices["x"].add(x)
            elif item["kind"] == "orthogonal_region_area":
                for loop in (item["outer"], *item.get("holes", [])):
                    for y, x in loop:
                        indices["y"].add(y)
                        indices["x"].add(x)
            else:
                raise ValueError("unsupported executable comparison primitive")
    coordinates = {
        axis: {p: i for i, p in enumerate(sorted(values))}
        for axis, values in indices.items()
    }

    def constraint(item):
        kind = item["kind"]
        literal = item["threshold_literal"]
        units = literal["units"]
        factor = 1_000_000 if units == "um^2" else 1000 if units == "um" else 1
        threshold = Fraction(str(literal["value"])) * factor
        result = {
            "kind": kind,
            "op": item["op_literal"],
            "threshold": [threshold.numerator, threshold.denominator],
            "units": "nm^2" if units.endswith("^2") else "nm",
        }
        if kind == "line_distance":
            result["axis"] = item["axis"]
            for key in ("coord_a", "coord_b"):
                coord = item[key]
                result[key] = [coord["axis"], coordinates[coord["axis"]][coord["pos"]]]
        elif kind == "point_distance":
            for key in ("point_a", "point_b"):
                y, x = item[key]
                result[key] = [coordinates["y"][y], coordinates["x"][x]]
        else:
            result["outer"] = _loop(item["outer"], coordinates)
            result["holes"] = sorted(_loop(loop, coordinates) for loop in item.get("holes", []))
        return result

    groups = {}
    for group in ("support_constraints", "pass_constraints", "violation_constraints"):
        value = candidate[group]
        groups[group] = (
            None
            if value is None
            else sorted((constraint(c) for c in value), key=canonical_bytes)
        )
    return {
        "contract": EXECUTABLE_VERSION,
        "anchors": {axis: [coordinates[axis][0], coordinates[axis][128]] for axis in coordinates},
        "rectangles": sorted(
            (
                layer,
                coordinates["y"][y0],
                coordinates["y"][y1],
                coordinates["x"][x0],
                coordinates["x"][x1],
            )
            for layer, (y0, y1, x0, x1) in rects
        ),
        **groups,
    }


def executable_key(candidate: dict) -> str:
    """Return the canonical digest of an SSP candidate's executable bindings."""
    return digest(executable_normal_form(candidate))
