"""ASAP7 GDSII layer map loader."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scalepattern.config.pdk_identity import require_registered_pdk
from scalepattern.config.registry import (
    REGISTRY_PATH,
    get_pdk_config,
    registry_path as resolve_registry_path,
)

@dataclass(frozen=True)
class GdsLayer:
    name: str
    layer: int
    datatype: int
    cad_number: str | None = None
    design_name: str | None = None
    purpose: str | None = None


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_layer_map_path(pdk: str = "ASAP", registry_path: Path = REGISTRY_PATH) -> Path:
    require_registered_pdk(pdk, label="ASAP7 GDS layer map PDK", registry_path=registry_path)
    config = get_pdk_config(pdk, registry_path=registry_path)
    return resolve_registry_path(config, "layer_map")


def load_layer_map(pdk: str = "ASAP", *, registry_path: Path = REGISTRY_PATH) -> dict[str, GdsLayer]:
    """Load the 36-layer ASAP7 GDSII layer/datatype map from `asap7_layer_map.json`."""
    path = resolve_layer_map_path(pdk, registry_path=registry_path)
    payload = read_json(path)
    if not isinstance(payload, dict) or payload.get("pdk") != pdk or not isinstance(payload.get("layers"), list):
        raise ValueError(f"{path}: invalid ASAP7 layer map format")
    out: dict[str, GdsLayer] = {}
    for row in payload["layers"]:
        if not isinstance(row, dict):
            raise ValueError(f"{path}: invalid layer row")
        name = row.get("name")
        layer = row.get("gds_layer")
        datatype = row.get("gds_datatype")
        if (
            not isinstance(name, str)
            or not name
            or type(layer) is not int
            or type(datatype) is not int
            or not (0 <= layer <= 65535 and 0 <= datatype <= 65535)
        ):
            raise ValueError(f"{path}: invalid layer mapping entry {row!r}")
        if name in out:
            raise ValueError(f"{path}: duplicate layer {name!r}")
        out[name] = GdsLayer(
            name=name,
            layer=layer,
            datatype=datatype,
            cad_number=row.get("gds_num"),
            design_name=row.get("layer_id"),
            purpose=row.get("purpose"),
        )
    if len(out) != 36:
        raise ValueError(f"{path}: expected 36 ASAP7 layers, got {len(out)}")
    return out
