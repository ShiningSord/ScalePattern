"""Solve frozen ASAP7 SSPs and compare admitted streams with the released geometry."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import partial
from pathlib import Path
import fcntl
import shutil
from tempfile import TemporaryDirectory

from scalepattern.artifact_io import json_bytes, read_json, schema_validate, sha256_file, write_atomic
from scalepattern.config.registry import ARTIFACT_ROOT, ASAP7_DATA
from scalepattern.gds.admission import (
    allowed_layer_pairs, gds_signatures_with_dbu, select_multi10_exports, select_one_pair_exports,
    separated_count,
)
from scalepattern.gds.export_gds import export_result
from scalepattern.gds.layer_map import load_layer_map
from scalepattern.solver.signatures import executable_key, structural_key
from scalepattern.solver.boundary import validate_boundary_result_inventory
from scalepattern.solver.config import SolveConfig, asap7_solve_config
from scalepattern.solver.geometry import physical_edge_indices
from scalepattern.solver.solver import SOLVE_RESULT_SCHEMA_PATH, solve_plan

PLAN_COUNTS = {"gpt61_terra": 173, "ds41_flash": 176, "gpt6_luna": 174, "qwen36_35b": 177}
BACKBONES = tuple(PLAN_COUNTS)
SMOKE_RULES = dict(zip(BACKBONES, ("WELL.W.1", "WELL.S.1", "V0.W.1", "M1.W.1"), strict=True))
SIGNATURES = ("topology_signature", "gds_signature", "gds_gaps")
K_VALUES = (0, 1, 2, 4, 6, 8, 10, 12)


def check_signatures(admitted, reference: Path, k: int):
    if not reference.parent.is_dir():
        raise ValueError("missing reference GDS bundle; run scripts/unpack_gds.py")
    expected = {p.name: p for p in reference.glob("*.gds")
                if p.stem.endswith("__compact") or int(p.stem.rsplit("_", 1)[1]) < k}
    actual = {row["gds"]: row for row in admitted}
    if expected.keys() != actual.keys():
        raise ValueError(f"{reference.name}: GDS inventory differs; "
                         f"missing={sorted(expected.keys()-actual.keys())}, extra={sorted(actual.keys()-expected.keys())}")
    for name, path in expected.items():
        reference_signature = gds_signatures_with_dbu(path)
        for key in SIGNATURES:
            if actual[name][key] != reference_signature[key]:
                raise ValueError(f"{name}: {key} differs from bundled geometry")
    return len(expected)


def publish_solve(staged: Path, dest: Path):
    """Publish a completed trial. Recover the previous result after an interrupted rename."""
    backup = dest.with_name("." + dest.name + ".previous")
    with (dest.parent / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if backup.exists():
            if dest.exists():
                shutil.rmtree(backup)
            else:
                backup.rename(dest)
        if dest.exists():
            old = read_json(dest / "manifest.json")
            new = read_json(staged / "manifest.json")
            identity = ("backbone", "rule", "k", "ssp_sha256")
            if any(old[field] != new[field] for field in identity):
                raise ValueError(f"{dest.name}: conflicting trial identity in output directory")
            names = {"manifest.json", "solve_result.json", *(r["gds"] for r in old["entries"] if r["status"] == "EXPORTED")}
            if {p.name for p in dest.iterdir()} - names:
                raise ValueError(f"{dest.name}: output directory contains unrelated files")
            dest.rename(backup)
        try:
            staged.rename(dest)
        except OSError:
            if backup.exists():
                backup.rename(dest)
            raise
        if backup.exists():
            shutil.rmtree(backup)


def solve_rule(task, *, config, output, reference=None):
    backbone, row = task
    key = row["target"]
    path = ASAP7_DATA / Path(row["ssp_path"]).relative_to("data/asap7")
    if sha256_file(path) != row["ssp_sha256"]:
        raise ValueError(f"{backbone}/{key}: SSP SHA-256 mismatch")
    plan = read_json(path)
    if (plan["global_id"], plan["Rule ID"]) != (row["global_id"], row["rule_id"]):
        raise ValueError(f"{key}: incorrect SSP identity")
    topology = [structural_key(c) for c in plan["candidates"]]
    if "candidates" in row:
        expected = [(c["ordinal"], c["structural_key"], c["executable_key"]) for c in row["candidates"]]
        if expected != [(i, topology[i], executable_key(c)) for i, c in enumerate(plan["candidates"])]:
            raise ValueError(f"{key}: candidate manifest mismatch")
    result = solve_plan(plan, key, config)
    schema_validate(result, SOLVE_RESULT_SCHEMA_PATH, label=key)
    validate_boundary_result_inventory(result, plan, label=key)
    k = config.random_target_count
    dest = output / f"k{k}" / backbone / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".solve-") as tmp:
        staged = Path(tmp) / "result"
        staged.mkdir()
        entries = export_result(result, staged, load_layer_map("ASAP"), allowed_layer_pairs())
        admitted = [r for r in entries if r["status"] == "EXPORTED"]
        matched = check_signatures(admitted, reference / backbone / key, k) if reference else 0
        multi = select_multi10_exports(admitted, topology, list(config.variant_names))
        pair = select_one_pair_exports(admitted)
        receipt = {"backbone": backbone, "rule": key, "k": k, "ssp_sha256": row["ssp_sha256"],
                   "entries": entries, "multi10": [r["gds"] for r in multi],
                   "one_pair": [r["gds"] for r in pair]}
        (staged / "manifest.json").write_bytes(json_bytes(receipt))
        (staged / "solve_result.json").write_bytes(json_bytes(result))
        publish_solve(staged, dest)
    batch_vectors = []
    if backbone == "batch0":
        for cand, solved in zip(plan["candidates"], result["candidates"], strict=True):
            edges = physical_edge_indices(cand)
            for polarity, obligation in solved["polarities"].items():
                for case in obligation.get("boundary_cases", []):
                    for slot, variant in enumerate(case["variants"].values()):
                        if variant["stage5_eligible"]:
                            xy = variant["coordinates_dbu"]
                            vector = [xy[axis][str(b)] - xy[axis][str(a)] for axis, indices in edges.items()
                                      for a, b in zip(indices, indices[1:])]
                            batch_vectors.append(((key, polarity, case["case_id"]), slot, vector))
    return backbone, key, len(admitted), sum(r["status"] == "REJECTED" for r in entries), matched, batch_vectors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backbone", choices=BACKBONES, action="append", help="repeat to select multiple arms")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--rule", help="exact rule ID, numeric ID, or target key")
    group.add_argument("--all", action="store_true")
    group.add_argument("--smoke", action="store_true", help="one representative rule per backbone")
    group.add_argument("--batch0-smoke", action="store_true", help="replay the paired 24-rule K curve")
    parser.add_argument("--k", type=int, help="random targets per boundary case (default 10, Batch 0 uses 12)")
    parser.add_argument("--workers", type=int, default=1, help="parallel rules; each CP-SAT search uses one thread")
    parser.add_argument("--verify-signatures", "--verify", action="store_true")
    parser.add_argument("--gds-root", type=Path, default=ARTIFACT_ROOT / "gds")
    parser.add_argument("--output", type=Path, default=ARTIFACT_ROOT / "solves")
    args = parser.parse_args(argv)
    k = args.k if args.k is not None else (12 if args.batch0_smoke else 10)
    if k < 0 or args.workers < 1:
        parser.error("expected K >= 0 and workers >= 1")
    if args.verify_signatures and (args.batch0_smoke or k > 10):
        parser.error("the bundled signature reference covers the four main arms through K=10")
    tasks = []
    if args.batch0_smoke:
        if args.backbone:
            parser.error("Batch 0 uses its own frozen panel")
        exp = read_json(ASAP7_DATA / "ssps/batch0_24rules/experiment.json")
        cfg = exp["configs"]["random"].copy()
        for key in ("horizon_multipliers", "footprint_factors", "variants"):
            cfg[key] = tuple(cfg[key])
        config = SolveConfig(**{**cfg, "random_target_count": k})
        for r in exp["panel"]:
            key = f"{r['global_id']}_{r['rule_id']}"
            tasks.append(("batch0", {**r, "target": key, "ssp_sha256": r["frozen_sha256"],
                                     "ssp_path": f"data/asap7/ssps/batch0_24rules/{key}.json"}))
    else:
        config = asap7_solve_config(k)
        manifest = read_json(ASAP7_DATA / "ssps/ssp_manifest.json")["arms"]
        for arm in dict.fromkeys(args.backbone or BACKBONES):
            rule = SMOKE_RULES[arm] if args.smoke else args.rule
            rows = [r for r in manifest[arm]["rows"] if r["ssp_path"]]
            if len(rows) != PLAN_COUNTS[arm] or len(rows) != manifest[arm]["plans_count"]:
                raise ValueError(f"{arm}: unexpected SSP count")
            tasks.extend((arm, r) for r in rows if args.all or rule in
                         (r["rule_id"], str(r["global_id"]), r["target"]))
    if not tasks:
        parser.error("no frozen SSP matches this selection")
    worker = partial(solve_rule, config=config, output=args.output,
                     reference=args.gds_root / "scalepattern_k10" if args.verify_signatures else None)
    results = []
    def record(result):
        arm, key, count, rejected, matched, _ = result
        suffix = f", {matched} exact signature matches" if args.verify_signatures else ""
        print(f"{arm}/{key}: {count} admitted, {rejected} rejected{suffix}", flush=True)
        results.append(result)

    if args.workers == 1:
        for result in map(worker, tasks):
            record(result)
    else:
        if args.all:
            tasks.sort(key=lambda item: sum(c["predicted_k10_s"] for c in item[1]["candidates"]), reverse=True)
        with ProcessPoolExecutor(max_workers=min(args.workers, len(tasks))) as pool:
            futures = [pool.submit(worker, task) for task in tasks]
            for future in as_completed(futures):
                record(future.result())
    if args.batch0_smoke:
        vectors = [v for result in results for v in result[-1]]
        curve = []
        for cutoff in sorted({n for n in K_VALUES if n <= k} | {k}):
            cases = defaultdict(list)
            for key, slot, vector in vectors:
                if slot <= cutoff:
                    cases[key].append(vector)
            curve.append({"k": cutoff, "accepted_gds": sum(map(len, cases.values())),
                          "separated_005": sum(separated_count(v) for v in cases.values())})
        print("Batch 0 (K, accepted, 5%-separated):", [(r["k"], r["accepted_gds"], r["separated_005"]) for r in curve])
        frozen = read_json(ASAP7_DATA / "calibre_evidence/ablations_asap7.json")["batch0_k_scaling_24rules"]
        reference_curve = {p["k"]: p for p in frozen["k_curve"]}
        different = [p["k"] for p in curve if p["k"] in reference_curve and
                     (p["accepted_gds"], p["separated_005"]) !=
                     (reference_curve[p["k"]]["accepted_gds"], reference_curve[p["k"]]["geometric_separated"]["005"])]
        if different:
            print(f"Live Batch 0 differs from the frozen curve at K={different} under the archived wall-time limits.")
        write_atomic(args.output / f"k{k}/batch0/k_curve.json", json_bytes(curve))
    print(f"CP-SAT K={k}: {len(results)} SSPs, {sum(r[2] for r in results)} admitted GDS.")


if __name__ == "__main__":
    main()
