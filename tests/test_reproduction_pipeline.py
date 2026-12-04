"""Integrate all six frozen archives, live CP-SAT stream generation, and the report checker."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import gdstk

from scalepattern.config.registry import REPO_ROOT
from scalepattern.gds.admission import admit_asap7_gds, allowed_layer_pairs


def script(name, *args, code=0):
    run = subprocess.run([sys.executable, "-B", str(REPO_ROOT / "scripts" / name), *map(str, args)],
                         env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), capture_output=True,
                         text=True, cwd=REPO_ROOT, timeout=180)
    if run.returncode != code:
        raise AssertionError(run.stdout + run.stderr)
    return run


class ReproductionTests(unittest.TestCase):
    def test_unpack_solve_readback_check_and_detect_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gds = root / "gds"
            self.assertIn("41,322 individual GDS", script("unpack_gds.py", "--output", gds).stdout)
            cmd = ("--k", 10, "--smoke", "--workers", 2, "--output", root / "solves",
                   "--verify-signatures", "--gds-root", gds)
            self.assertIn("4 SSPs, 264 admitted GDS", script("run_cpsat_to_gds.py", *cmd).stdout)
            out = root / "reports"
            res = script("reproduce_asap7_tables.py", "--gds-root", gds, "--out", out, "--check")
            self.assertIn("Paper checks passed", res.stdout)
            self.assertIn("Sec. IV-E controls, Sec. IV-F timing", res.stdout)
            self.assertIn("5.64 -> 5.10 -> 5.61 -> 12.95 (2.31x from +G to +Exp)", res.stdout)
            self.assertIn("1.58k", res.stdout)
            self.assertNotIn("Sec. IV-D", res.stdout)
            report = json.loads((out / "asap7_reproduction.json").read_text())
            self.assertEqual(report["gds_read_back"], 41322)
            self.assertEqual(report["benchmark_metadata"], {
                "drm_pages": 79,
                "catalog_rule_count": 200,
                "evaluated_rule_count": 179,
                "dbu_nm": 0.5,
            })

            m = report["arms"]["codex_gpt6_luna"]["slices"]["full"]["metrics"]
            self.assertEqual((m["strict_vr_including_invalid"]["numerator"], m["strict_rule_pass_vr"]["numerator"]),
                             (90, 95))

            # Verify Table II token metrics and GPT-6 Luna aggregate audit (1.58k = 10.0x cheaper)
            eff = report["efficiency"]
            self.assertEqual(eff["arms"]["gpt6_luna"]["total_tokens"], 13806851)
            self.assertAlmostEqual(eff["arms"]["gpt6_luna"]["tokens_per_valid_gds"], 1584.26288, places=4)
            self.assertAlmostEqual(eff["luna_cost_ratio_vs_codex_luna"], 10.0286, places=3)
            self.assertAlmostEqual(eff["terra_cost_ratio_vs_codex_terra"], 7.4106, places=3)

            for evidence_name in ("asap7_token_and_amortization.json", "ablations_asap7.json"):
                raw_ev = (REPO_ROOT / "data/asap7/calibre_evidence" / evidence_name).read_text(encoding="utf-8")
                for omitted_key in ("prompt_tokens", "cached_input_tokens", "completion_tokens", "reasoning_tokens", "unmetered_attempts", "tokens_lower_bound"):
                    self.assertNotIn(omitted_key, raw_ev)

            # Verify offline amortization & Fig. 11 V1.S.3 tight sample_001 case
            amort = report["offline_amortization"]
            self.assertEqual(amort["total_offline_tokens"], 84569579)
            self.assertEqual(round(amort["curves"]["gpt61_terra"][-1]["amortized_tokens_per_valid_gds"] / 1000, 2), 1.56)
            v1s3_cases = {c["case_id"]: c for c in report["fig11_qualitative_cases"]}
            self.assertEqual(v1s3_cases["case5_lay1"]["gds"],
                             "scalepattern_k10/gpt6_luna/128_V1.S.3/128_V1.S.3__candidate_0__pass__single__sample_001.gds")
            self.assertEqual(v1s3_cases["case5_lay1"]["slack_dbu"], 0)

            md_text = (out / "asap7_reproduction.md").read_text()
            for marker in ("Table I", "Table II", "Fig. 9", "Fig. 10(a)", "Fig. 11",
                           "Fig. 13(a)", "Fig. 13(b)", "Fig. 15(a)", "Fig. 15(b)",
                           "Sec. IV-B", "Sec. IV-E", "Sec. IV-F", "5.25x", "5.02 s", "19.17 s",
                           "Primary 1-Pair", "Fixed-3", "1.58k", "10.7k", "15.9k", "1.45k", "1.35k", "84.57M"):
                self.assertIn(marker, md_text)
            self.assertNotIn("Sec. IV-D", md_text)

            # Ensure stale early Luna token values do not reappear in generated artifacts
            raw_dump = json.dumps(report).lower()
            for forbidden in ("9.11k", "79361057"):
                self.assertNotIn(forbidden, raw_dump)
                self.assertNotIn(forbidden, md_text.lower())

            path = next((gds / "scalepattern_k10/gpt61_terra/1_WELL.W.1").glob("*.gds"))
            path.write_bytes(b"damaged")
            self.assertIn("SHA-256 mismatch", script("unpack_gds.py", "--output", gds, code=1).stderr)

    def test_k_zero_and_batch0_compact_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = script("run_cpsat_to_gds.py", "--batch0-smoke", "--k", 0, "--output", tmp, "--workers", 2)
            self.assertIn("24 SSPs, 48 admitted GDS", output.stdout)
            curve = json.loads((Path(tmp) / "k0/batch0/k_curve.json").read_text())
            self.assertEqual(curve, [{"k": 0, "accepted_gds": 48, "separated_005": 48}])

    def test_admission_rejects_crossing_and_off_grid_hierarchy(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "geometry.gds"
            layer, datatype = next(iter(allowed_layer_pairs()))
            for crossing in (True, False):
                lib = gdstk.Library(unit=1e-6, precision=0.5e-9)
                cell = lib.new_cell("shape")
                if crossing:
                    cell.add(gdstk.Polygon([(0,0),(.01,.01),(0,.01),(.01,0)], layer=layer, datatype=datatype))
                else:
                    rect = gdstk.rectangle((0,0),(.0005,.006),layer=layer,datatype=datatype)
                    cell.add(rect)
                    lib.new_cell("top").add(gdstk.Reference(cell, magnification=0.5))
                lib.write_gds(str(output))
                reason = admit_asap7_gds(output, "shape" if crossing else "top", allowed_layer_pairs())
                self.assertEqual(reason["code"], "proper_self_crossing_boundary" if crossing else "off_grid_vertex")

    def test_bundled_asap7_calibre_deck_integrity(self):
        import gzip
        import hashlib
        import re

        from scalepattern.calibre.oracle_deck import generate_oracle_decks
        from scalepattern.calibre.runner import default_calibre_deck
        from scalepattern.cli import build_parser
        from scalepattern.config.registry import get_pdk_config, registry_path

        self.assertNotIn("requests", (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower())

        zh_re = re.compile(r"[\u4e00-\u9fff]")
        for rel_dir in ("data/asap7/rules", "data/asap7/calibre_evidence"):
            for path in sorted((REPO_ROOT / rel_dir).iterdir()):
                if path.name.endswith(".json.gz"):
                    txt = gzip.decompress(path.read_bytes()).decode("utf-8")
                elif path.suffix == ".json":
                    txt = path.read_text(encoding="utf-8")
                else:
                    continue
                self.assertIsNone(zh_re.search(txt), f"unexpected CJK text in {path.name}")
                for bad in ("graph_references", "superseded_arms", "tcad"):
                    self.assertNotIn(bad, txt.lower(), f"unexpected {bad!r} in {path.name}")

        b1_txt = (REPO_ROOT / "data/asap7/ssps/batch1_353cases.json").read_text(encoding="utf-8")
        for bad in ("graph_references", "superseded_arms", "tcad", "output_planning_result"):
            self.assertNotIn(bad, b1_txt.lower(), f"unexpected {bad!r} in batch1_353cases.json")

        for omitted_path in (
            "scalepattern/planning",
            "scalepattern/knowledge",
            "data/asap7/knowledge",
            "data/asap7/deck/src",
            "data/asap7/deck/module_order.json",
            "data/asap7/docs/asap7_drm_201207a.pdf",
        ):
            self.assertFalse((REPO_ROOT / omitted_path).exists(), f"omitted artifact present: {omitted_path}")

        deck_path = registry_path(get_pdk_config(), "calibre_deck")
        self.assertEqual(deck_path, REPO_ROOT / "data/asap7/deck/asap7.svrf")
        self.assertEqual(default_calibre_deck(), deck_path)
        self.assertTrue(deck_path.is_file())
        self.assertGreater(deck_path.stat().st_size, 100_000)

        oracle_evidence = json.loads((REPO_ROOT / "data/asap7/calibre_evidence/asap7_boundary_oracle_131.json").read_text())
        expected_sha = oracle_evidence["k10_coverage"]["golden_deck_sha256"]
        actual_sha = hashlib.sha256(deck_path.read_bytes()).hexdigest()
        self.assertEqual(actual_sha, expected_sha)

        deck_text = deck_path.read_text(encoding="utf-8")
        checks = re.findall(r"^([A-Z][A-Z0-9]*(?:\.[A-Z0-9]+)+)\s*\{", deck_text, re.M)
        self.assertEqual(len(checks), 258)
        self.assertEqual(len(set(checks)), 258)

        cohort_ids = {
            row["rule_id"]
            for row in json.loads((REPO_ROOT / "data/asap7/rules/asap7_cohort_179.json").read_text())["rules"]
        }
        self.assertEqual(len(cohort_ids), 179)
        self.assertEqual(cohort_ids - set(checks), set())

        forbidden_re = re.compile(
            r"(?:/(?:Users|home)/|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
            re.I,
        )
        self.assertIsNone(forbidden_re.search(deck_text), "unexpected private path or email in asap7.svrf")

        with tempfile.TemporaryDirectory() as tmp:
            variants = generate_oracle_decks(deck_path, Path(tmp))
            for role in ("tighter", "looser"):
                self.assertEqual(variants[role]["isolation"]["modified_checks"], 131)
                self.assertEqual(variants[role]["perturbed_sha256"], oracle_evidence["k10_coverage"]["oracle_deck_sha256"][role])

        parsed = build_parser().parse_args(["calibre"])
        self.assertIsNone(parsed.deck)
        help_res = script("run_calibre_verify.py", "--help")
        self.assertIn("data/asap7/deck/asap7.svrf", help_res.stdout)

    def test_repository_packaging_hygiene(self):
        import tarfile
        import tomllib

        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["tool"]["setuptools"]["license-files"], ["LICENSE", "NOTICE"])
        for license_name in ("LICENSE", "NOTICE"):
            self.assertTrue((REPO_ROOT / license_name).is_file(), f"missing {license_name}")

        expected_svrf = {"data/asap7/deck/asap7.svrf"}
        found_svrf = set()
        skip_dirs = {".git", ".venv", "build", "dist"}
        for folder, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.endswith(".egg-info"))
            for d in dirs:
                self.assertNotEqual(d, "__pycache__", f"unexpected bytecode directory in {folder}/{d}")
            for name in sorted(files):
                path = Path(folder) / name
                rel = path.relative_to(REPO_ROOT).as_posix()
                if name.lower().endswith(".svrf"):
                    self.assertIn(rel, expected_svrf, f"unexpected rule deck file: {rel}")
                    found_svrf.add(rel)
                self.assertFalse(name.lower().endswith(".pdf"), f"unexpected PDF file: {rel}")
                self.assertFalse(name.endswith(".pyc"), f"unexpected bytecode file: {rel}")
                if name.lower().endswith((".tar.gz", ".tgz", ".tar")):
                    with tarfile.open(path, "r|*") as archive:
                        for member in archive:
                            member_name = member.name.lower()
                            self.assertFalse(
                                member_name.endswith(".svrf"),
                                f"unexpected rule deck in archive {rel}: {member.name}",
                            )
                            self.assertFalse(
                                member_name.endswith(".pdf"),
                                f"unexpected PDF in archive {rel}: {member.name}",
                            )
                            self.assertFalse(
                                member_name.endswith(".pyc") or "__pycache__" in Path(member.name).parts,
                                f"unexpected bytecode in archive {rel}: {member.name}",
                            )
        self.assertEqual(found_svrf, expected_svrf)
