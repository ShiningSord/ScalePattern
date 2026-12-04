"""Command line for the standalone ASAP7 reproduction and solver distribution."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from .artifact_io import read_json_object
from .gds.export_gds import export_run
from .solver.run_lifecycle import (
    init_run_from_ssp,
    load_run,
    lock_run,
    registered_rules,
    resolve_bundled_ssp,
    solve,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ScalePattern ASAP7 layout synthesis and benchmark verification")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("rules", help="list the 200 ASAP7 catalog rules")

    solving = actions.add_parser("solve", help="solve a saved SSP with exact integer CP-SAT on the frozen DBU")
    solving.add_argument("--run", type=Path, required=True, help="named run directory")
    source = solving.add_mutually_exclusive_group()
    source.add_argument("--ssp", type=Path, help="path to a saved SSP JSON file")
    source.add_argument("--backbone", help="bundled SSP arm (gpt61_terra, ds41_flash, gpt6_luna, qwen36_35b)")
    solving.add_argument("--rule", help="exact Rule ID, global ID, or target key when using --backbone")
    solving.add_argument("--k", type=int, default=10, help="random L1 gap targets per boundary case (default 10)")
    solving.add_argument("--dbu-nm", default="0.5", help="target database unit in nm (default 0.5)")

    exporting = actions.add_parser("export", help="export solved layouts to GDSII and check admissibility")
    exporting.add_argument("--run", type=Path, required=True, help="named run directory")

    status = actions.add_parser("status", help="show local run progress")
    status.add_argument("--run", type=Path, required=True, help="named run directory")

    from .calibre.runner import add_arguments as add_calibre_arguments
    add_calibre_arguments(actions.add_parser("calibre", help="verify exported GDS with Calibre"))

    from .eval.reproduce_tables import add_arguments as add_reproduce_arguments
    add_reproduce_arguments(actions.add_parser("reproduce", help="recompute ASAP7 metrics and verify tables/figures"))
    return parser


def display(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def show_status(root: Path) -> None:
    run = load_run(root)
    display(
        {
            "run_id": run.run_id,
            "rules": [
                {
                    **target.as_record(),
                    "ssp": run.path(target, "ssp.json").is_file(),
                    "solved": run.path(target, "solve_result.json").is_file(),
                }
                for target in run.targets
            ],
            "exported": (run.root / "export" / "manifest.json").is_file(),
        }
    )


def execute(args: argparse.Namespace) -> int:
    if args.action == "rules":
        for row in registered_rules():
            print(f"{row['global_id']:>3}  {row['Rule ID']}")
    elif args.action == "solve":
        if args.rule and not args.backbone:
            raise ValueError("--rule requires --backbone (or pass --ssp FILE)")
        if args.ssp is not None:
            init_run_from_ssp(args.run, read_json_object(args.ssp), target_dbu_nm=args.dbu_nm, k=args.k)
        elif args.backbone is not None:
            if not args.rule:
                raise ValueError("--backbone requires --rule")
            ssp_path = resolve_bundled_ssp(args.backbone, args.rule)
            init_run_from_ssp(args.run, read_json_object(ssp_path), target_dbu_nm=args.dbu_nm, k=args.k)
        with lock_run(args.run) as run:
            solve(run)
            print(run.root)
    elif args.action == "export":
        with lock_run(args.run) as run:
            manifest = export_run(run)
            display({key: manifest[key] for key in ("run_id", "exported", "skipped")})
    elif args.action == "status":
        show_status(args.run)
    elif args.action == "calibre":
        from .calibre.runner import execute as verify_calibre
        return verify_calibre(args)
    elif args.action == "reproduce":
        from .eval.reproduce_tables import execute as run_reproduce
        return run_reproduce(args)
    return 0


def main() -> int:
    parser = build_parser()
    try:
        return execute(parser.parse_args())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"ScalePattern: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
