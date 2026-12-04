"""Solve saved ASAP7 Symbolic Squish Patterns (SSPs) in portable named runs."""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scalepattern.artifact_io import (
    cleanup_staging_root,
    create_staging_root,
    publish_staging_root,
    read_json_object,
    resolve_run_artifact,
    schema_validate,
    sha256_file,
    utc_now,
    validate_run_id,
    write_new_json,
)
from scalepattern.config.pdk_identity import STAGE3_PLAN_SCHEMA, require_artifact_identity
from scalepattern.config.registry import ASAP7_DATA, get_pdk_config, registry_path
from scalepattern.config.source_units import validate_source_units
from scalepattern.solver.boundary import validate_boundary_result_inventory
from scalepattern.solver.config import SolveConfig, asap7_solve_config
from scalepattern.solver.solver import (
    SOLVE_RESULT_SCHEMA_PATH,
    require_nonempty_candidates,
    solve_plan,
)

PDK = "ASAP"
RUN_SCHEMA = "asap7-public-run-v1"


@dataclass(frozen=True)
class Target:
    global_id: int
    rule_id: str

    @property
    def key(self) -> str:
        return f"{self.global_id}_{self.rule_id}"

    def as_record(self) -> dict[str, Any]:
        return {"global_id": self.global_id, "rule_id": self.rule_id}


@dataclass(frozen=True)
class Run:
    root: Path
    targets: tuple[Target, ...]
    config: SolveConfig

    @property
    def run_id(self) -> str:
        return self.root.name

    def path(self, target: Target, name: str) -> Path:
        return member_path(self.root, f"rules/{target.global_id}/{name}")


def member_path(root: Path, relative: str) -> Path:
    resolved = resolve_run_artifact(root, relative, label="run artifact")
    path = root / relative
    if path != resolved:
        raise ValueError(f"run artifact must not use a symbolic link: {relative}")
    return path


def public_config() -> dict[str, Any]:
    config = get_pdk_config(PDK)
    if config.get("runtime_only") is not True:
        raise ValueError("Use this command from the built ScalePattern ASAP7 source tree.")
    return config


def registered_rules() -> list[dict[str, Any]]:
    path = registry_path(public_config(), "input_json")
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: expected non-empty rule catalog array")
    validate_source_units(rows, label=str(path))
    ids: set[int] = set()
    rule_ids: set[str] = set()
    for row in rows:
        target = target_from_record(row.get("global_id"), row.get("Rule ID"))
        if target.global_id in ids or target.rule_id in rule_ids or row.get("source") != PDK:
            raise ValueError(f"{path}: duplicate identity or non-ASAP source for {target.key}")
        ids.add(target.global_id)
        rule_ids.add(target.rule_id)
    return rows


def target_from_record(global_id: object, rule_id: object) -> Target:
    if type(global_id) is not int or global_id < 1 or not isinstance(rule_id, str) or not rule_id:
        raise ValueError("expected a positive global_id and an exact non-empty rule ID")
    return Target(global_id, rule_id)


def run_root(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError(f"run directory must not be a symbolic link: {path}")
    root = path.resolve()
    validate_run_id(root.name)
    return root


def load_run(path: Path) -> Run:
    public_config()
    root = run_root(path)
    manifest_path = member_path(root, "run.json")
    if not manifest_path.is_file():
        raise ValueError(f"{root}: missing public run.json")
    manifest = read_json_object(manifest_path)
    if (manifest.get("schema"), manifest.get("pdk"), manifest.get("run_id")) != (
        RUN_SCHEMA,
        PDK,
        root.name,
    ):
        raise ValueError(f"{root}: public run identity/format mismatch")
    schema_validate(manifest, Path(__file__).with_name("run_manifest.schema.json"), label=root.name)
    rows = manifest.get("rules")
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{manifest_path}: invalid selected-rule list")
    targets = tuple(target_from_record(row.get("global_id"), row.get("rule_id")) for row in rows)
    ids = [target.global_id for target in targets]
    if ids != sorted(set(ids)) or len(targets) != len({target.rule_id for target in targets}):
        raise ValueError(f"{manifest_path}: duplicate or unsorted identities")
    if not isinstance(manifest.get("target_dbu_nm"), str):
        raise ValueError(f"{manifest_path}: missing target DBU")
    config = asap7_solve_config(manifest["k"], target_dbu_nm=manifest["target_dbu_nm"])
    if manifest.get("solve_profile") != config.to_profile():
        raise ValueError(f"{manifest_path}: incompatible solve profile")
    return Run(root, targets, config)


@contextmanager
def lock_run(path: Path):
    run = load_run(path)
    with member_path(run.root, ".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield run


def resolve_bundled_ssp(backbone: str, rule_selector: str) -> Path:
    """Resolve and SHA-256-verify a bundled saved SSP from `data/asap7/ssps/ssp_manifest.json`."""
    manifest = read_json_object(ASAP7_DATA / "ssps/ssp_manifest.json")
    arms = manifest.get("arms") or {}
    if backbone not in arms:
        raise ValueError(f"unknown SSP backbone {backbone!r}; expected one of {sorted(arms)}")
    matches = [
        row
        for row in arms[backbone]["rows"]
        if row.get("ssp_path") and rule_selector in (row["rule_id"], str(row["global_id"]), row["target"])
    ]
    if len(matches) != 1:
        raise ValueError(f"{backbone}: expected one bundled SSP matching {rule_selector!r}, found {len(matches)}")
    row = matches[0]
    ssp_path = ASAP7_DATA / Path(row["ssp_path"]).relative_to("data/asap7")
    if sha256_file(ssp_path) != row["ssp_sha256"]:
        raise ValueError(f"{backbone}/{row['target']}: bundled SSP SHA-256 mismatch")
    return ssp_path


def _validated_ssp(ssp: dict[str, Any]) -> tuple[Target, dict[str, Any]]:
    require_artifact_identity(ssp, expected_schema=STAGE3_PLAN_SCHEMA, expected_pdk=PDK, label="saved SSP")
    target = target_from_record(ssp.get("global_id"), ssp.get("Rule ID"))
    catalog = {(r["global_id"], r["Rule ID"]): r for r in registered_rules()}
    if (target.global_id, target.rule_id) not in catalog:
        raise ValueError(f"saved SSP identity {target.key} does not match ASAP7 catalog")
    require_nonempty_candidates(ssp, label=f"saved SSP {target.key}")
    return target, ssp


def init_run_from_ssp(
    path: Path,
    ssp_payload: dict[str, Any],
    *,
    target_dbu_nm: str = "0.5",
    k: int = 10,
) -> Run:
    """Create (or verify existing) named run bound to one validated saved SSP."""
    root = run_root(path)
    target, validated = _validated_ssp(ssp_payload)
    config = asap7_solve_config(k, target_dbu_nm=target_dbu_nm)
    if root.exists():
        run = load_run(root)
        if run.targets != (target,) or run.config != config:
            raise ValueError("existing run has a different rule selection, DBU, or K")
        if read_json_object(run.path(target, "ssp.json")) != validated:
            raise ValueError(f"{target.key}: existing saved SSP differs from supplied payload")
        return run

    root.parent.mkdir(parents=True, exist_ok=True)
    staging = create_staging_root(root)
    try:
        folder = f"rules/{target.global_id}"
        write_new_json(staging / folder / "ssp.json", validated)
        write_new_json(
            staging / "run.json",
            {
                "schema": RUN_SCHEMA,
                "pdk": PDK,
                "run_id": root.name,
                "created_at": utc_now(),
                "rules": [target.as_record()],
                "target_dbu_nm": config.target_dbu_nm,
                "k": k,
                "solve_profile": config.to_profile(),
            },
        )
        publish_staging_root(staging, root)
    finally:
        cleanup_staging_root(staging)
    return load_run(root)


def read_ssp(run: Run, target: Target) -> dict[str, Any]:
    ssp_path = run.path(target, "ssp.json")
    loaded = read_json_object(ssp_path)
    loaded_target, validated = _validated_ssp(loaded)
    if loaded_target != target:
        raise ValueError(f"{target.key}: saved SSP identity mismatch")
    return validated


def check_solve(run: Run, target: Target, result: dict[str, Any], ssp: dict[str, Any]) -> None:
    schema_validate(result, SOLVE_RESULT_SCHEMA_PATH, label=target.key)
    source = {
        "schema": ssp["schema"],
        "pdk": PDK,
        "global_id": target.global_id,
        "rule_id": target.rule_id,
        "rule_type": ssp.get("_rule_type"),
        "source_rule": ssp.get("source_rule"),
    }
    if (
        result["rule_key"] != target.key
        or result["pdk"] != PDK
        or result["source_stage3"] != source
        or result["solve_profile"] != run.config.to_profile()
    ):
        raise ValueError(f"{target.key}: solve input identity or profile mismatch")
    if result["processing_status"] != "COMPLETE":
        raise ValueError(f"{target.key}: solve failed. Inspect solve_result.json for details.")
    validate_boundary_result_inventory(result, ssp, label=target.key)


def solve(run: Run) -> None:
    for target in run.targets:
        ssp = read_ssp(run, target)
        output = run.path(target, "solve_result.json")
        if output.exists():
            result = read_json_object(output)
        else:
            result = solve_plan(ssp, target.key, run.config)
            write_new_json(output, result)
        check_solve(run, target, result, ssp)


def read_solve(run: Run, target: Target) -> dict[str, Any]:
    output = run.path(target, "solve_result.json")
    result = read_json_object(output)
    check_solve(run, target, result, read_ssp(run, target))
    return result
