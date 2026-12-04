"""Resolve data paths in the standalone ASAP7 distribution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
_PACKAGED_DATA = Path(__file__).resolve().parents[1] / "_asap7_data"
ASAP7_DATA = _PACKAGED_DATA if _PACKAGED_DATA.is_dir() else REPO_ROOT / "data/asap7"
ARTIFACT_ROOT = (Path.cwd() if _PACKAGED_DATA.is_dir() else REPO_ROOT) / "artifacts"
REGISTRY_PATH = Path(__file__).with_name("pdk_registry.json")
DEFAULT_PDK = "ASAP"


def get_pdk_config(pdk: str = DEFAULT_PDK, *, registry_path: Path = REGISTRY_PATH) -> dict:
    if pdk != DEFAULT_PDK:
        raise ValueError(f"the public distribution supports only {DEFAULT_PDK}, got {pdk!r}")
    value = json.loads(registry_path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or set(value) != {DEFAULT_PDK}
        or not isinstance(value[DEFAULT_PDK], dict)
        or value[DEFAULT_PDK].get("runtime_only") is not True
    ):
        raise ValueError(f"{registry_path}: invalid public ASAP7 registry")
    return value[pdk]


def registry_path(config: dict[str, Any], key: str) -> Path:
    value = config.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"public registry is missing {key}")
    relative = Path(value)
    if not relative.is_relative_to("data/asap7") or ".." in relative.parts:
        raise ValueError(f"invalid ASAP7 data path for {key}")
    return ASAP7_DATA / relative.relative_to("data/asap7")
