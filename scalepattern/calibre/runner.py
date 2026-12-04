"""Verify released streams or a named run with the bundled or custom ASAP7 deck."""
import argparse
import shutil
import subprocess
from pathlib import Path

from scalepattern.artifact_io import golden_evidence, json_bytes, sha256_file, write_atomic
from scalepattern.config.registry import ARTIFACT_ROOT, get_pdk_config, registry_path
from scalepattern.gds.export_gds import read_export
from scalepattern.solver.run_lifecycle import load_run
from .boundary_oracle import compare_bundled_oracle, evaluate_boundary
from .calibre_session import CalibreSite, run_deck


def default_calibre_deck() -> Path:
    """Resolve the bundled ASAP7 reference Calibre SVRF deck path."""
    return registry_path(get_pdk_config(), "calibre_deck")


def add_arguments(parser):
    parser.add_argument(
        "--deck",
        default=None,
        type=Path,
        help="ASAP7 SVRF deck (defaults to bundled data/asap7/deck/asap7.svrf)",
    )
    parser.add_argument("--boundary-oracle", action="store_true", help="also verify one-step tighter and looser boundaries")
    parser.add_argument("--ssh-host", help="SSH destination (default uses local Calibre)")
    parser.add_argument("--calibre-bin", default="calibre")
    parser.add_argument("--setup-script", help="site environment script on the execution machine")
    parser.add_argument("--version", help="required Calibre version in each log")
    parser.add_argument("--gds-root", type=Path, default=ARTIFACT_ROOT / "gds")
    parser.add_argument("--run", type=Path, help="verify the exports of a named run")
    parser.add_argument("--backbone", help="select a backbone from the released bundles")
    parser.add_argument("--rule", help="select one rule ID")
    parser.add_argument("--output", type=Path, default=ARTIFACT_ROOT / "reports/asap7_calibre_live.json")


def execute(args):
    if args.run:
        if args.backbone:
            raise ValueError("--backbone applies to the released bundles")
        run = load_run(args.run)
        root = run.root / "export"
        cases = [r for r in read_export(run)["entries"] if r["status"] == "EXPORTED"]
    else:
        root = args.gds_root
        cases = [r for _, arm, _, evidence in golden_evidence() if not args.backbone or arm == args.backbone
                 for r in evidence["layouts"]]
    if args.rule:
        cases = [r for r in cases if r["rule_id"] == args.rule]
    if not cases:
        raise ValueError("no matching exported GDS")
    binary, setup = args.calibre_bin, args.setup_script
    if args.ssh_host is None:
        if "/" in binary:
            binary = str(Path(binary).resolve())
        if setup:
            setup = str(Path(setup).resolve(strict=True))
        elif shutil.which(binary) is None:
            raise ValueError("Calibre executable unavailable; supply --calibre-bin, --setup-script or --ssh-host")
    site = CalibreSite(binary, args.ssh_host, setup, args.version)
    deck = args.deck if args.deck is not None else default_calibre_deck()
    golden = run_deck(deck, cases, root, site)
    matches = sum(r["observed_label"] == r["expected_label"] for r in golden)
    differences = [r["gds"] for r, frozen in zip(golden, cases, strict=True)
                   if "target_hits" in frozen and r["target_hits"] != frozen["target_hits"]]
    report = {"deck_sha256": sha256_file(deck), "layouts": golden, "golden_matched": matches,
              "frozen_hit_count_differences": differences}
    boundary_differences = []
    if args.boundary_oracle:
        report["boundary_oracle"] = evaluate_boundary(deck, cases, golden, root, site)
        if not args.run:
            boundary_differences = compare_bundled_oracle(cases, report["boundary_oracle"], whole_arms=args.rule is None)
        print(f"Boundary oracle: {report['boundary_oracle']['verified']} eligible Golden-matched GDS verified")
    write_atomic(args.output, json_bytes(report))
    print(f"Golden: {matches}/{len(cases)} intended polarities matched; report {args.output.name}")
    return int(bool(differences or boundary_differences) or bool(args.run and matches != len(cases)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    try:
        return execute(parser.parse_args(argv))
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Calibre verification failed: {exc}\n")
