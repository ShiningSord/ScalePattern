"""Common schema, path, and publication operations for named runs."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class RunArtifactError(ValueError):
    """A named-run path, schema, integrity, or publication violation."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_run_id(run_id: Any, *, label: str = "run_id") -> str:
    if (
        not isinstance(run_id, str)
        or not RUN_ID_RE.fullmatch(run_id)
        or run_id in {".", ".."}
    ):
        raise RunArtifactError(
            f"{label} must start with an alphanumeric and contain only letters, "
            "digits, '.', '_', or '-'"
        )
    return run_id


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_json_object(path: Path) -> dict[str, Any]:
    try:
        value = read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise RunArtifactError(f"{path}: cannot read JSON object") from exc
    if not isinstance(value, dict):
        raise RunArtifactError(f"{path}: expected a JSON object")
    return value


def write_new_bytes(path: Path, content: bytes) -> None:
    """Create one file atomically without replacing an existing path."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            raise FileExistsError(path)
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_new_json(path: Path, value: Any) -> None:
    write_new_bytes(path, json_bytes(value))


def schema_validate(value: Any, schema_path: Path, *, label: str) -> None:
    try:
        import jsonschema
    except ImportError as exc:  # pragma: no cover
        raise RunArtifactError("jsonschema is required for named runs") from exc
    schema = read_json(schema_path)
    errors = sorted(
        jsonschema.Draft202012Validator(
            schema, format_checker=jsonschema.FormatChecker()
        ).iter_errors(value),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise RunArtifactError(
            f"{label} schema failure at {location}: {first.message}"
        )


def resolve_run_artifact(run_root: Path, path_text: Any, *, label: str) -> Path:
    """Resolve a manifest child path and prevent escape from the run root."""

    if not isinstance(path_text, str) or not path_text:
        raise RunArtifactError(f"{label}: path must be a non-empty string")
    child = Path(path_text)
    if child.is_absolute():
        raise RunArtifactError(f"{label}: run artifact path must be relative")
    root = run_root.resolve()
    resolved = (root / child).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise RunArtifactError(f"{label}: path escapes run root: {path_text}") from exc
    return resolved


def create_staging_root(final_root: Path) -> Path:
    final = final_root.resolve()
    if final.exists():
        raise FileExistsError(f"run root already exists: {final}")
    final.parent.mkdir(parents=True, exist_ok=True)
    return Path(
        tempfile.mkdtemp(prefix=f".{final.name}.staging-", dir=str(final.parent))
    )


def cleanup_staging_root(staging_root: Path | None) -> None:
    if staging_root is not None and staging_root.exists():
        shutil.rmtree(staging_root)


def publish_staging_root(staging_root: Path, final_root: Path) -> Path:
    staging = staging_root.resolve()
    final = final_root.resolve()
    if staging.parent != final.parent:
        raise RunArtifactError("staging root must be a sibling of final run root")
    if final.exists():
        raise FileExistsError(f"run root already exists: {final}")
    os.rename(staging, final)
    return final


def sha256_file(path: Path) -> str:
    import hashlib

    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_atomic(path: Path, content: bytes) -> None:
    """Publish one complete file, including on a repeated run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def golden_evidence():
    """Yield the six released arms with their stream precision and Golden observations."""
    import gzip
    from .config.registry import ASAP7_DATA

    for group, filename in (("scalepattern_k10", "scalepattern_k10_golden.json.gz"),
                            ("direct_n10", "direct_n10_golden.json.gz")):
        with gzip.open(ASAP7_DATA / "calibre_evidence" / filename, "rt", encoding="utf-8") as stream:
            evidence = json.load(stream)
        for backbone, arm in evidence["arms"].items():
            yield group, backbone, evidence, arm
