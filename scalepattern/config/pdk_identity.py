"""Fail-closed PDK identity contract shared by ScalePattern solver and export stages."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .registry import REGISTRY_PATH, get_pdk_config

STAGE3_PLAN_SCHEMA = "stage3-planning-result-v2"
STAGE4_SOLVE_SCHEMA = "stage4-solve-result-v4"


class PdkIdentityError(ValueError):
    """Raised when an artifact's declared PDK identity is not trustworthy."""


def require_registered_pdk(
    pdk: Any,
    *,
    label: str = "PDK",
    registry_path: Path = REGISTRY_PATH,
) -> str:
    """Return an exact registry PDK key or fail without normalization."""

    if not isinstance(pdk, str) or not pdk:
        raise PdkIdentityError(f"{label}: pdk must be a non-empty string")
    try:
        get_pdk_config(pdk, registry_path=registry_path)
    except (OSError, ValueError) as exc:
        raise PdkIdentityError(f"{label}: unregistered PDK {pdk!r}") from exc
    return pdk


def require_matching_pdk(expected: str, actual: Any, *, label: str) -> str:
    """Require exact PDK equality; never normalize, infer, or overwrite."""

    if not isinstance(actual, str) or not actual:
        raise PdkIdentityError(f"{label}: missing pdk")
    if actual != expected:
        raise PdkIdentityError(
            f"{label}: pdk mismatch: expected {expected!r}, found {actual!r}"
        )
    return actual


def require_artifact_identity(
    artifact: Mapping[str, Any],
    *,
    expected_schema: str,
    expected_pdk: str | None = None,
    label: str = "artifact",
    registry_path: Path = REGISTRY_PATH,
) -> str:
    """Validate one canonical artifact and return its registered PDK."""

    if not isinstance(artifact, Mapping):
        raise PdkIdentityError(f"{label}: expected a JSON object")
    schema = artifact.get("schema")
    if schema != expected_schema:
        raise PdkIdentityError(
            f"{label}: schema mismatch: expected {expected_schema!r}, found {schema!r}"
        )
    pdk = require_registered_pdk(
        artifact.get("pdk"), label=label, registry_path=registry_path
    )
    if expected_pdk is not None:
        require_matching_pdk(expected_pdk, pdk, label=label)
    return pdk
