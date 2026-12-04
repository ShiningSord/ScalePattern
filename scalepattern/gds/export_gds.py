"""Export solved variants, read back absolute DBU coordinates and screen geometry."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scalepattern.artifact_io import (
    cleanup_staging_root, create_staging_root, publish_staging_root,
    read_json_object, sha256_file, write_new_json,
)
from scalepattern.solver.coordinate_frame import frame_extent_dbu, validate_frame_coordinates
from scalepattern.solver.geometry import geometry_signature
from scalepattern.solver.run_lifecycle import Run, read_solve
from .admission import admit_asap7_gds, allowed_layer_pairs, gds_signatures_with_dbu
from .geometry_io import (
    ExportProfile, SolutionPlan, _readback_gds, _validate_layers_dbu, _write_solution_gds,
    cell_name, solution_filename,
)
from .layer_map import load_layer_map


def rule_cases(candidates):
    for candidate in candidates:
        for polarity, obligation in candidate["polarities"].items():
            identity = {"candidate_id": candidate["candidate_id"], "polarity": polarity}
            if obligation["obligation"] == "NULL":
                yield identity, None, obligation.get("reason", "Null obligation")
                continue
            for case in obligation["boundary_cases"]:
                case_id = {**identity, "boundary_case_id": case["case_id"]}
                if not case["variants"]:
                    yield case_id, None, case.get("failure_reason") or case["case_status"]
                for variant, solution in case["variants"].items():
                    key = {**case_id, "variant": variant}
                    if solution["stage5_eligible"]:
                        yield key, solution, None
                    else:
                        yield key, None, solution.get("failure_reason") or solution["status"]


def export_result(result, folder: Path, layer_map, allowed_pairs, *, prefix=""):
    """Write admitted GDS under folder and account for every candidate, case and variant."""
    profile = result["solve_profile"]
    frame = profile["coordinate_frame"]
    stream = ExportProfile("ASAP", profile["target_dbu_nm"], coordinate_frame=frame)
    upper = frame_extent_dbu(stream.target_dbu_nm, frame)
    source = result["source_stage3"]
    entries = []
    if result["processing_status"] != "COMPLETE":
        raise ValueError(f"{result['rule_key']}: incomplete solve")
    for identity, solution, reason in rule_cases(result["candidates"]):
        row = {"rule_id": source["rule_id"], "global_id": source["global_id"],
               **identity, "expected_label": identity["polarity"]}
        if solution is None:
            entries.append({**row, "status": "SKIPPED", "reason": reason})
            continue
        filename = solution_filename(result["rule_key"], identity)
        name = cell_name("__".join(identity[key] for key in
                                   ("candidate_id", "polarity", "boundary_case_id", "variant")))
        issues = validate_frame_coordinates(solution["coordinates_dbu"], stream.target_dbu_nm, frame)
        layers, mappings, count = _validate_layers_dbu(
            solution["layers_dbu"], label=filename, layer_map=layer_map, issues=issues)
        if issues:
            raise ValueError(f"{filename}: {'; '.join(issues)}")
        if (solution["target_dbu_nm"] != stream.target_dbu_nm
                or solution["geometry_signature"] != geometry_signature(layers)
                or any(not 0 <= v <= upper for layer in layers.values() for poly in layer["polygons"]
                       for point in poly["points"] for v in point)):
            raise ValueError(f"{filename}: inconsistent solved geometry")
        item = SolutionPlan(result["rule_key"], Path("solve_result.json"), identity, "EXPORTED",
                            None, filename, name, layers, mappings, count)
        relative = (Path(prefix) / filename).as_posix()
        path = folder / relative
        if path.exists():
            raise ValueError(f"duplicate GDS path {relative}")
        _write_solution_gds(path, item, stream)
        _readback_gds(path, item, stream)
        if rejection := admit_asap7_gds(path, name, allowed_pairs):
            entries.append({**row, "status": "REJECTED", "name": filename, "reason": rejection})
            path.unlink()
            continue
        entries.append({**row, "status": "EXPORTED", "gds": relative, "cell": name,
                        "source_gds_sha256": sha256_file(path), **gds_signatures_with_dbu(path),
                        "boundary_constraints": (solution.get("boundary_evidence") or {}).get("constraints", [])})
    return entries


def export_manifest(run: Run, folder: Path) -> dict:
    """Bind a reusable export to the exact solve inputs and all admitted files."""
    results = {}
    entries = []
    layer_map = load_layer_map("ASAP")
    allowed_pairs = allowed_layer_pairs()
    for target in run.targets:
        solved = read_solve(run, target)
        results[target.key] = sha256_file(run.path(target, "solve_result.json"))
        entries.extend(export_result(solved, folder, layer_map, allowed_pairs, prefix="gds"))
    return {"schema": "asap7-public-export-v1", "pdk": "ASAP", "run_id": run.run_id,
            "sources": results, "entries": entries,
            "exported": sum(r["status"] == "EXPORTED" for r in entries),
            "skipped": sum(r["status"] == "SKIPPED" for r in entries),
            "rejected": sum(r["status"] == "REJECTED" for r in entries)}


def read_export(run: Run) -> dict:
    root = run.root / "export"
    manifest = read_json_object(root / "manifest.json")
    with TemporaryDirectory(prefix="scalepattern-readback-") as temp:
        expected = export_manifest(run, Path(temp))
    if json.loads(json.dumps(expected)) != manifest:
        raise ValueError("saved export inventory differs from the selected run and solved geometry")
    admitted = [r for r in manifest["entries"] if r["status"] == "EXPORTED"]
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    if actual != {"manifest.json", *(r["gds"] for r in admitted)} or manifest["exported"] != len(admitted):
        raise ValueError("output files do not match the export inventory")
    for row in admitted:
        path = root / row["gds"]
        if path.is_symlink() or sha256_file(path) != row["source_gds_sha256"]:
            raise ValueError(f"changed GDS: {row['gds']}")
    return manifest


def export_run(run: Run) -> dict:
    root = run.root / "export"
    if root.exists():
        return read_export(run)
    staging = create_staging_root(root)
    try:
        manifest = export_manifest(run, staging)
        write_new_json(staging / "manifest.json", manifest)
        publish_staging_root(staging, root)
    finally:
        cleanup_staging_root(staging)
    return manifest
