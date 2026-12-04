"""Exercise the installed CLI, GDS recovery, and local and SSH Calibre transports."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from scalepattern.calibre.oracle_deck import generate_oracle_decks
from scalepattern.config.pdk_identity import STAGE3_PLAN_SCHEMA
from scalepattern.config.registry import REPO_ROOT
from scalepattern.solver.solver import solve_plan


def well_ssp() -> dict:
    width = {
        "id": "width",
        "kind": "line_distance",
        "axis": "H",
        "coord_a": {"axis": "x", "pos": 10},
        "coord_b": {"axis": "x", "pos": 20},
        "threshold_literal": {"value": 108, "units": "nm"},
    }
    fixed_height = {
        **width,
        "id": "height",
        "axis": "V",
        "coord_a": {"axis": "y", "pos": 5},
        "coord_b": {"axis": "y", "pos": 25},
        "op_literal": "==",
    }
    return {
        "schema": STAGE3_PLAN_SCHEMA,
        "pdk": "ASAP",
        "global_id": 1,
        "Rule ID": "WELL.W.1",
        "_rule_type": "W",
        "source_rule": {
            "Description": "Minimum horizontal width of WELL",
            "Operator": ">=",
            "Value": "108",
            "Units": "nm",
            "source": "ASAP",
        },
        "grid_size": 128,
        "status": "LLM_PLANNED",
        "unsupported": None,
        "candidates": [{
            "topology": {"layers": {"WELL": {"components": [{
                "id": "WELL_c0",
                "rects": [{"id": "WELL_c0_r0", "rc": [5, 25, 10, 20]}],
            }]}}},
            "support_constraints": [fixed_height],
            "pass_constraints": [{**width, "op_literal": ">="}],
            "violation_constraints": [{**width, "op_literal": "<"}],
            "notes": [],
        }],
    }


FAKE_CALIBRE = r'''#!/usr/bin/env python3
import re
import sys
from pathlib import Path
import gdstk

run = Path(sys.argv[-1]).read_text()
field = lambda pattern: re.search(pattern, run)[1]
gds = field(r'LAYOUT PATH "([^"]+)"')
cell = field(r'LAYOUT PRIMARY "([^"]+)"')
check = field(r'DRC SELECT CHECK (\S+)')
deck = Path(field(r'INCLUDE "([^"]+)"')).read_text()
threshold = float(re.search(r'INTERNAL WELL < (\d+\.\d+)', deck)[1])
poly = gdstk.read_gds(gds).top_level()[0].polygons[0]
lo, hi = poly.bounding_box()
hits = int(hi[0] - lo[0] < threshold - 1e-9)
Path(cell + ".OUT").write_text("mock observations\n")
Path(cell + ".SUM").write_text(
    f"--- RULECHECK RESULTS STATISTICS\nRULECHECK {check} .... TOTAL Result Count = {hits} ({hits})\n")
print("Calibre mock-build")
print("TOTAL RULECHECKS EXECUTED = 1")
print(f"TOTAL RESULTS GENERATED = {hits}")
print("CALIBRE::DRC-H COMPLETED")
'''


class PublicWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run = self.root / "width"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        self.ssp = self.root / "ssp.json"
        self.ssp.write_text(json.dumps(well_ssp()))

    def cli(self, *args, code=0):
        out = subprocess.run([sys.executable, "-B", "-m", "scalepattern", *map(str, args)],
                             cwd=REPO_ROOT, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        return out

    def workflow(self):
        self.cli("solve", "--run", self.run, "--ssp", self.ssp, "--k", 2)
        return json.loads(self.cli("export", "--run", self.run).stdout)

    def synthetic_deck(self):
        deck = self.root / "fixture.svrf"
        deck.write_text("WELL.W.1 {\n    INTERNAL WELL < 0.108000\n}\n"
                        "UNRELATED {\n    EXTERNAL WELL < 0.342000\n}\n")
        return deck

    def test_solve_export_status_and_tamper_detection(self):
        self.assertEqual(len(self.cli("rules").stdout.splitlines()), 200)
        result = self.workflow()
        self.assertEqual(result["exported"], 2)
        status = json.loads(self.cli("status", "--run", self.run).stdout)
        self.assertEqual(status["rules"][0], {"global_id": 1, "rule_id": "WELL.W.1", "ssp": True, "solved": True})
        self.assertTrue(status["exported"])
        manifest = self.run / "export/manifest.json"
        before = manifest.stat().st_mtime_ns
        self.assertEqual(json.loads(self.cli("export", "--run", self.run).stdout), result)
        self.assertEqual(manifest.stat().st_mtime_ns, before)
        rows = [r for r in json.loads(manifest.read_text())["entries"] if r["status"] == "EXPORTED"]
        self.assertEqual({r["polarity"] for r in rows}, {"pass", "violation"})
        self.assertIn("reproduce", self.cli("reproduce", "--help").stdout)
        bundled_run = self.root / "bundled"
        self.cli("solve", "--run", bundled_run, "--backbone", "gpt61_terra", "--rule", "WELL.W.1", "--k", 1)
        bundled_export = json.loads(self.cli("export", "--run", bundled_run).stdout)
        self.assertGreaterEqual(bundled_export["exported"], 2)
        (manifest.parent / rows[0]["gds"]).unlink()
        self.assertIn("output files do not match", self.cli("export", "--run", self.run, code=2).stderr)

    def test_empty_and_invalid_candidates_rejected(self):
        for bad_candidates in ([], None, "invalid"):
            bad_ssp = well_ssp()
            bad_ssp["candidates"] = bad_candidates
            ssp_path = self.root / "bad_candidates.json"
            ssp_path.write_text(json.dumps(bad_ssp))
            bad_run = self.root / "bad-run"
            res = self.cli("solve", "--run", bad_run, "--ssp", ssp_path, "--k", 1, code=2)
            self.assertIn("non-empty candidates list", res.stderr)
            self.assertFalse(bad_run.exists())
            with self.assertRaises(ValueError):
                solve_plan(bad_ssp, "empty-candidates")

    def test_reproduce_all_bash32_empty_calibre_args(self):
        reproduce_sh = REPO_ROOT / "scripts/reproduce_all.sh"
        worker_sh = REPO_ROOT / "scalepattern/calibre/calibre_worker.sh"
        for script_path in (reproduce_sh, worker_sh):
            syntax = subprocess.run(["/bin/bash", "-n", str(script_path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(syntax.returncode, 0, syntax.stderr)
        sh_text = reproduce_sh.read_text(encoding="utf-8")
        self.assertIn('${args[@]+"${args[@]}"}', sh_text)
        self.assertNotIn('run_calibre_verify.py "${args[@]}"', sh_text)
        empty_run = subprocess.run(
            [
                "/bin/bash", "-euo", "pipefail", "-c",
                f'args=(); "{sys.executable}" -c "import sys; assert sys.argv[1:] == []" '
                + '${args[@]+"${args[@]}"}'
                + f'; args=(--deck "a b"); "{sys.executable}" -c "import sys; assert sys.argv[1:] == [\'--deck\', \'a b\']" '
                + '${args[@]+"${args[@]}"}',
            ],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(empty_run.returncode, 0, empty_run.stdout + empty_run.stderr)

    def test_oracle_deck_edits_and_isolation(self):
        deck = self.synthetic_deck()
        with deck.open("a") as f:
            f.write("WELL.A.1A {\n    AREA WELL < 0.01500000\n}\n"
                    "V0.S.2 {\n    EXTERNAL V0 < 0.040000 CORNER TO CORNER\n}\n")
        original = deck.read_bytes()
        variants = generate_oracle_decks(deck, self.root / "oracle")
        self.assertEqual(deck.read_bytes(), original)
        for role, expected, area in (("tighter","0.108500","0.01500025"), ("looser","0.107500","0.01499975")):
            item = variants[role]
            self.assertEqual(item["path"].name, role + "_1step.svrf")
            text = item["path"].read_text()
            self.assertIn("INTERNAL WELL < "+expected, text)
            self.assertIn("AREA WELL < "+area, text)
            self.assertIn("EXTERNAL WELL < 0.342000", text)
            self.assertEqual(item["isolation"]["modified_checks"], 3)
            self.assertTrue(item["isolation"]["outside_bytes_identical"])

    def test_local_and_ssh_calibre_with_boundary_oracle(self):
        self.workflow()
        deck = self.synthetic_deck()
        binary = self.root / "calibre"
        binary.write_text(FAKE_CALIBRE)
        binary.chmod(0o755)
        ssh = self.root / "ssh"
        ssh.write_text('#!/usr/bin/env bash\nexec bash -c "${!#}"\n')
        ssh.chmod(0o755)
        self.env["PATH"] = os.pathsep.join([str(self.root), str(Path(sys.executable).parent), self.env["PATH"]])
        for transport in ([], ["--ssh-host", uuid4().hex]):
            report = self.root / "live.json"
            args = ["--run", self.run, "--deck", deck, "--calibre-bin", binary, "--version", "mock-build",
                    "--boundary-oracle", "--output", report, *transport]
            if transport:
                self.cli("calibre", *args)
            else:
                result = subprocess.run([sys.executable, "-B", str(REPO_ROOT / "scripts/run_calibre_verify.py"),
                                         *map(str, args)], env=self.env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = json.loads(report.read_text())
            self.assertEqual(data["golden_matched"], 2)
            oracle = data["boundary_oracle"]
            self.assertEqual(oracle["eligible_rules"], 131)
            self.assertEqual(oracle["conditional_golden_matched"]["overall"],
                             {"numerator": 2, "denominator": 2, "percent": 100.0})
            self.assertEqual({r["deck_role"] for r in oracle["layouts"]}, {"tighter", "looser"})
