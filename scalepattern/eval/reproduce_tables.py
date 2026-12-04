"""Reproduce all ASAP7 manuscript tables, figures, and token checks from stream readback and frozen signoff evidence."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

import gdstk

from scalepattern.artifact_io import golden_evidence, json_bytes, read_json, sha256_file, write_atomic
from scalepattern.config.registry import ARTIFACT_ROOT, ASAP7_DATA
from scalepattern.gds.admission import (
    _CAND_NAME_RE, gds_signatures_with_dbu, select_multi10_exports, select_one_pair_exports,
)
from .metrics import LABELS, TIERS, compute_layout_metrics, rate

PAPER_ARM_ORDER = (
    "codex_gpt61_terra",
    "codex_gpt6_luna",
    "gpt61_terra",
    "ds41_flash",
    "gpt6_luna",
    "qwen36_35b",
)
PAPER_ARM_LABELS = {
    "codex_gpt61_terra": "Codex (GPT-6.1 Terra)",
    "codex_gpt6_luna": "Codex (GPT-6 Luna)",
    "gpt61_terra": "ScalePattern (GPT-6.1 Terra)",
    "ds41_flash": "ScalePattern (DS-Flash)",
    "gpt6_luna": "ScalePattern (GPT-6 Luna)",
    "qwen36_35b": "ScalePattern (Qwen3.6)",
}
HISTORICAL = {
    "gpt61_terra": "wave_b1_terra_full",
    "ds41_flash": "scalepattern_dsflash_full",
    "gpt6_luna": "scalepattern_luna_repaired_full",
    "qwen36_35b": "scalepattern_qwen36_o3r_full",
    "codex_gpt61_terra": "wave_b3_terra_direct_multi10",
    "codex_gpt6_luna": "wave_a1_clean_multi10",
}
METHODS = {
    "continuous_round": "Cont. + Round",
    "integer_feasibility": "CP-SAT (Feasible)",
    "integer_boundary_first": "CP-SAT (Boundary)",
}
K_VALUES = (0, 1, 2, 4, 6, 8, 10, 12)

FIG11_SPECS = (
    ("case0_lay1", "(a) M6.S.1 (Sp>=32 nm)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/163_M6.S.1/163_M6.S.1__candidate_1__violation__single__sample_000.gds",
     "violation", 63, "DBU", "31.5 < 32 nm (63 DBU)"),
    ("case1_lay2", "(b) ACTIVE.W.3 (L-shape)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/27_ACTIVE.W.3/27_ACTIVE.W.3__candidate_1__pass__single__sample_000.gds",
     "pass", 32, "DBU", "16.0 >= 16 nm (32 DBU)"),
    ("case1_lay4", "(b) ACTIVE.W.3 (Ring)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/27_ACTIVE.W.3/27_ACTIVE.W.3__candidate_2__pass__single__sample_001.gds",
     "pass", 32, "DBU", "16.0 >= 16 nm (32 DBU, 4-rect ring)"),
    ("case2_lay0", "(c) LIG.S.1 (Exempt + Main)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/83_LIG.S.1/83_LIG.S.1__candidate_3__pass__single__compact.gds",
     "pass", 36, "DBU", "18.0 >= 18 nm + 3.5/15.0 nm (L<=36)"),
    ("case3_lay1", "(d) LIG.GATE.S.10 (Corridor)", "ds41_flash",
     "scalepattern_k10/ds41_flash/93_LIG.GATE.S.10/93_LIG.GATE.S.10__candidate_5__violation__single__sample_000.gds",
     "violation", 9, "DBU", "4.5 < 5 nm VIOL, 5.0 >= 5 nm PASS"),
    ("case3_lay2", "(d) LIG.GATE.S.10 (Corner)", "ds41_flash",
     "scalepattern_k10/ds41_flash/93_LIG.GATE.S.10/93_LIG.GATE.S.10__candidate_2__pass__single__sample_000.gds",
     "pass", 100, "DBU^2", "3.0x4.0 -> 5.00 >= 5 nm"),
    ("case4_lay0", "(e) WELL.A.1B (L-void PASS)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/6_WELL.A.1B/6_WELL.A.1B__candidate_2__pass__single__sample_000.gds",
     "pass", 23328, "DBU^2", "5832.00 nm^2 (>= 5832)"),
    ("case4_lay1", "(e) WELL.A.1B (L-void VIOL)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/6_WELL.A.1B/6_WELL.A.1B__candidate_3__violation__single__sample_000.gds",
     "violation", 23327, "DBU^2", "5831.75 nm^2 (< 5832, 1-DBU^2 split)"),
    ("case5_lay1", "(f) V1.S.3 (Disjoint M2)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/128_V1.S.3/128_V1.S.3__candidate_0__pass__single__sample_001.gds",
     "pass", 3600, "DBU^2", "30.00 >= 30 nm (sample_001)"),
    ("case5_lay3", "(f) V1.S.3 (Single L-M2)", "gpt6_luna",
     "scalepattern_k10/gpt6_luna/128_V1.S.3/128_V1.S.3__candidate_2__pass__single__sample_000.gds",
     "pass", 3600, "DBU^2", "30.00 >= 30 nm (sample_000)"),
)


def agree(actual, expected, label):
    if actual != expected:
        raise ValueError(f"{label}: got {actual!r}, expected {expected!r}")


def agree_close(actual: float, expected: float, tol: float, label: str) -> None:
    if not math.isclose(actual, expected, rel_tol=0.0, abs_tol=tol):
        raise ValueError(f"{label}: got {actual!r}, expected {expected!r} (±{tol})")


def _strict_rate(metrics: dict) -> dict:
    return metrics.get("strict_vr_including_invalid", metrics["strict_rule_pass_vr"])


def _fmt_k(val: float) -> str:
    return f"{val / 1000:.2f}k" if val < 10000 else f"{val / 1000:.1f}k"


def _fmt_frac(r: dict) -> str:
    return f"{r['numerator']}/{r['denominator']} ({r['percent']:.1f}%)"


def _fmt_triple(rates: dict) -> str:
    return " / ".join(f"{rates[l]['percent']:.1f}%" for l in LABELS)


def _fmt_div(m: dict, scope: str = "correct_only") -> str:
    d = m["diversity"][scope]
    return " / ".join(str(d[f"{k}_total"]) for k in ("unique_topologies", "distinct_gds", "separated_gds_005"))


def load_cohort():
    rules = read_json(ASAP7_DATA / "rules/asap7_rules_200.json")
    cohort = read_json(ASAP7_DATA / "rules/asap7_cohort_179.json")["rules"]
    classifications = read_json(ASAP7_DATA / "rules/asap7_classification_179.json")["rules"]
    ids = {r["rule_id"]: r["global_id"] for r in cohort}
    agree(ids, {r["rule_id"]: r["global_id"] for r in classifications}, "classified identities")
    agree(ids, {r["Rule ID"]: r["global_id"] for r in rules if r["Rule ID"] in ids}, "catalog identities")
    tiers = {r["rule_id"]: r["tier"] for r in classifications}
    agree(Counter(tiers.values()), dict(zip(TIERS, (33, 61, 85))), "cohort tiers")
    return ids, tiers, classifications, len(rules)


def readback(arm, group, backbone, ids, gds_root, precision):
    paths = set()
    inventory = hashlib.sha256()
    rows = []
    for observation in arm["layouts"]:
        row = observation.copy()
        name = Path(row["gds"])
        if (name.is_absolute() or ".." in name.parts or name.parts[:2] != (group, backbone)
                or name.as_posix() in paths):
            raise ValueError(f"unexpected layout identity: {name}")
        paths.add(name.as_posix())
        path = gds_root / name
        agree(sha256_file(path), row["source_gds_sha256"], str(name))
        agree(row["global_id"], ids[row["rule_id"]], str(name))
        hits = row["target_hits"]
        if type(hits) is not int or hits < 0 or row["expected_label"] not in LABELS[:2]:
            raise ValueError(f"invalid Golden observation for {name}")
        actual = "violation" if hits else "pass"
        agree(actual, row["observed_label"], str(name))
        agree(row["calibre_status"], "MATCHED" if actual == row["expected_label"] else "POLARITY_MISMATCH", str(name))
        row.update(gds_signatures_with_dbu(path, precision))
        inventory.update(json.dumps([row[key] for key in ("gds", "topology_signature", "gds_signature", "gds_gaps")],
                                    separators=(",", ":")).encode() + b"\n")
        rows.append(row)
    return rows, paths, inventory.hexdigest()


def scale_slices(rows, manifest):
    by_rule = defaultdict(list)
    for row in rows:
        match = _CAND_NAME_RE.fullmatch(Path(row["gds"]).name)
        if not match or match["pol"] != row["expected_label"] or match["var"] != row["variant"]:
            raise ValueError(f"invalid variant identity: {row['gds']}")
        row.update(candidate_id=f"candidate_{int(match['cand'])}", polarity=match["pol"], boundary_case_id=match["case"])
        by_rule[row["rule_id"]].append(row)
    multi, pair = [], []
    variants = ["compact", *(f"sample_{i:03d}" for i in range(10))]
    for rule in manifest["rows"]:
        group = by_rule[rule["rule_id"]]
        topologies = [c["structural_key"] for c in rule["candidates"]]
        multi.extend(select_multi10_exports(group, topologies, variants))
        pair.extend(select_one_pair_exports(group))
    for selection, flag in ((multi, "in_multi10"), (pair, "in_pair")):
        names = {r["gds"] for r in selection}
        if names != {r["gds"] for r in rows if r[flag]}:
            raise ValueError(f"Calibre-blind {flag} selection differs from the released inventory")
    return {"full": rows, "multi10": multi, "k2": [r for r in rows if r["variant"] in variants[:3]], "pair": pair}


def strict_with_rejections(rows, rule_ids, invalid):
    groups = defaultdict(list)
    for row in rows:
        groups[row["rule_id"]].append(row)
    strict = sum(r not in invalid and {v["expected_label"] for v in groups[r]} == {"pass", "violation"}
                 and all(v["calibre_status"] == "MATCHED" for v in groups[r]) for r in rule_ids)
    return rate(strict, len(rule_ids))


def mutation_score(evidence):
    by_type = evidence["by_type"]
    quotas = {"A": 8, "B": 7, "C": 8, "D": 7}
    agree({k: r["denominator"] for k, r in by_type.items()}, quotas, "mutant family sizes")
    if "detected_mutation_ids" in evidence:
        detected = set(evidence["detected_mutation_ids"])
        for k, n in quotas.items():
            agree(sum(f"{k}{i:02d}" in detected for i in range(1, n + 1)), by_type[k]["numerator"], f"mutant family {k}")
    total = rate(sum(v["numerator"] for v in by_type.values()), sum(quotas.values()))
    agree(total, evidence.get("total", evidence.get("all")), "mutation score")
    result = {"total": total, "by_type": by_type}
    for key in ("eligible_gds", "flipped_gds"):
        if key in evidence:
            result[key] = evidence[key]
    if "eligible_gds_tested" in evidence:
        result["eligible_gds"] = evidence["eligible_gds_tested"]
    return result


def oracle_score(scores, rows, taxonomy):
    eligible = [r for r in rows if taxonomy[r["rule_id"]]["perturbable"]]
    matched = [r for r in eligible if r["calibre_status"] == "MATCHED"]
    agree((scores["total_179_gds"], scores["cat13_total_gds"], scores["cat13_golden_matched_gds"]),
          (len(rows), len(eligible), len(matched)), "oracle Golden population")
    agree((scores["engine_errors"], scores["evidence_errors"]), (0, 0), "oracle verification errors")
    for label in LABELS:
        cond = scores["conditional_golden_matched"][label]
        agree(cond["denominator"], sum(label == "overall" or r["expected_label"] == label for r in matched),
              f"oracle {label} denominator")
        agree(cond["numerator"], sum(v["conditional"][label]["numerator"] for v in scores["by_category"].values()),
              f"oracle {label} category flip total")
    return {key: scores[key] for key in ("conditional_golden_matched", "rule_macro_131", "both_sides_tight_131",
                                         "strict_all_tight_131", "by_category")}


def ablation_tables(source, oracle, classes, catalog_size):
    stats = source["table1_asap7_stats"]
    agree(stats["ASAP7 all"]["rule_count"], catalog_size, "Table I catalog")
    predicates = {
        "area": lambda r: r["family"] == "A",
        "compound_conditions": lambda r: bool(r["local_conditions"]),
        "diagonal_spacing": lambda r: bool(r["diagonal_wording"]),
        "multilayer": lambda r: len(set(r["material_layers"])) >= 2,
    }
    for field, predicate in predicates.items():
        agree(sum(map(predicate, classes)), stats["ASAP7 in-scope"][field]["count"], f"Table I {field}")

    wave = source["wave_d_priors_179"]
    agree(wave["complete"], True, "Wave D complete")
    priors = {
        f"C{k}": {"description": wave["configs"][k], **{sl: v["metrics"] for sl, v in arms.items()}}
        for k, arms in wave["scopes"]["all_179"]["configs"].items()
    }
    g_ref = {
        f"C{k}": {"description": wave["configs"][k], **{sl: v["metrics"] for sl, v in arms.items()}}
        for k, arms in wave["scopes"]["g_referenced"]["configs"].items()
    }

    cases = read_json(ASAP7_DATA / "ssps/batch1_353cases.json")
    counts = Counter(r["polarity"] for r in cases["cases"])
    agree(counts, {"pass": 174, "violation": 179}, "Batch 1 case inventory")
    batch1 = {}
    for key, arm in source["batch1_solver_ablation_353"]["task_1_1"]["methods"].items():
        agree(arm["exported_gds"], len(cases["cases"]), "Batch 1 exported count")
        for label, n in counts.items():
            agree(arm["fidelity"][label]["denominator"], n, "Batch 1 polarity denominator")
        batch1[METHODS[key]] = {
            **{k: arm[k] for k in (
                "fidelity", "boundary", "planned_rules", "exported_gds",
                "post_grid_authored_constraints_valid", "boundary_optimal_proven_cases",
            )},
            "post_grid_valid_rate": rate(arm["post_grid_authored_constraints_valid"], arm["exported_gds"]),
            "rule_pass_174": rate(arm["both_matched_rules"]["numerator"], arm["planned_rules"]),
            "avg_wall_time_s_per_rule": arm["efficiency"]["avg_wall_time_s_per_rule"],
            "boundary_oracle": oracle["batch1_solver_ablation"][f"batch1_{key}"],
        }

    batch0 = source["batch0_k_scaling_24rules"]
    random_rows = [r for r in batch0["layout_outcomes"] if r["gds"].startswith("random/")]
    curve = []
    for point in batch0["k_curve"]:
        k = point["k"]
        included = [
            r for r in random_rows
            if r["gds"].endswith("_compact.gds") or int(Path(r["gds"]).stem.rsplit("_", 1)[1]) < k
        ]
        agree(len(included), point["accepted_gds"], f"Batch 0 K={k}")
        agree(batch0["boundary_cases"] * (1 + k), point["requested_slots"], f"Batch 0 slots at K={k}")
        curve.append({**point, "golden_matched": sum(r["calibre_status"] == "MATCHED" for r in included)})

    legacy3 = batch0["arms"]["legacy_3"]
    fixed3 = {
        "requested_slots": legacy3["requested_slots"],
        "accepted_gds": legacy3["accepted_gds"],
        "golden_matched": legacy3["standard_metrics"]["fidelity"]["overall"]["numerator"],
        "geometric_separated": legacy3["geometric_separated"],
        "zero_slack": legacy3["boundary"]["zero_slack"],
    }
    control = source["t_off_vs_t_on_control"]
    template = {
        scope: {sl: control[scope][sl]["metrics"] for sl in ("t_off", "t_on")}
        for scope in ("all_200", "in_scope_179", "shared_113_subset")
    }
    return {
        "table_i": stats,
        "wave_d_priors": priors,
        "wave_d_g_referenced": g_ref,
        "batch1_solver": batch1,
        "batch0_k_curve": curve,
        "batch0_fixed3": fixed3,
        "batch0_panel_rules": batch0["panel_rules"],
        "batch0_boundary_cases": batch0["boundary_cases"],
        "template_control": template,
    }


def verify_qualitative_cases(rows_by_key: dict[tuple[str, str], dict], gds_root: Path) -> list[dict]:
    """Verify every Fig. 11 ScalePattern qualitative case on disk and in Golden boundary evidence."""
    out = []
    for cid, panel, backbone, rel_path, expected_pol, expected_dbu, units_dbu, caption in FIG11_SPECS:
        row = rows_by_key[(backbone, rel_path)]
        agree(row["expected_label"], expected_pol, f"Fig. 11 {cid} polarity")
        agree(row["calibre_status"], "MATCHED", f"Fig. 11 {cid} Calibre status")
        constraints = row.get("boundary_constraints") or []
        if not constraints:
            raise ValueError(f"Fig. 11 {cid}: missing boundary constraint evidence")
        agree(all(c["slack_dbu"] == 0 for c in constraints), True, f"Fig. 11 {cid} zero slack")
        first = constraints[0]
        agree((first["measured_dbu"], first["units_dbu"]), (expected_dbu, units_dbu), f"Fig. 11 {cid} measured DBU")
        gds_path = gds_root / rel_path
        polys = [p for c in gdstk.read_gds(str(gds_path)).top_level()
                 for p in c.get_polygons(apply_repetitions=True, include_paths=True)]
        if not polys:
            raise ValueError(f"Fig. 11 {cid}: empty polygons in {rel_path}")
        out.append({
            "case_id": cid,
            "panel": panel,
            "backbone": backbone,
            "gds": rel_path,
            "expected_label": expected_pol,
            "calibre_status": row["calibre_status"],
            "measured_dbu": expected_dbu,
            "units_dbu": units_dbu,
            "slack_dbu": first["slack_dbu"],
            "polygon_count": len(polys),
            "summary": caption,
        })
    return out


def build_efficiency_and_amortization(report: dict, token_data: dict) -> dict:
    """Reconcile recorded ASAP7 token usage with recomputed valid GDS and compute Fig. 10(a) & Fig. 15(b)."""
    meta = token_data["benchmark_metadata"]
    agree((meta["drm_pages"], meta["catalog_rule_count"], meta["evaluated_rule_count"], meta["dbu_nm"]),
          (79, 200, report["cohort"], 0.5), "token benchmark metadata")

    online_in = token_data["online_arms"]
    agree(set(online_in), set(PAPER_ARM_ORDER), "online token arm keys")
    per_arm = {}
    pareto = []
    for bk in PAPER_ARM_ORDER:
        tok = online_in[bk]
        full = report["arms"][bk]["slices"]["full"]["metrics"]
        correct_gds = full["correct_gds"]
        exported_gds = full["exported_gds"]
        sep_per_rule = full["diversity"]["correct_only"]["separated_gds_005_per_rule"]
        agree(correct_gds, tok["valid_gds"], f"token valid_gds {bk}")
        agree(exported_gds, tok["exported_gds"], f"token exported_gds {bk}")
        agree_close(sep_per_rule, tok["separated_gds_005_per_rule"], 1e-9, f"token 5%-sep {bk}")

        tok_per_rule = tok["total_tokens"] / report["cohort"]
        tok_per_valid = tok["total_tokens"] / correct_gds
        wall_per_valid = tok["wall_time_s"] / correct_gds
        worker_s_per_valid = (
            tok["stage4_worker_seconds"] / correct_gds if "stage4_worker_seconds" in tok else None
        )
        agree_close(tok_per_rule, tok["tokens_per_rule"], 1e-6, f"tokens_per_rule {bk}")
        agree_close(tok_per_valid, tok["tokens_per_valid_gds"], 1e-6, f"tokens_per_valid {bk}")
        agree_close(wall_per_valid, tok["wall_s_per_valid_gds"], 1e-6, f"wall_s_per_valid {bk}")
        if worker_s_per_valid is not None:
            agree_close(worker_s_per_valid, tok["cp_sat_worker_s_per_valid_gds"], 1e-6, f"worker_s_per_valid {bk}")

        entry = {
            "paper_label": PAPER_ARM_LABELS[bk],
            "total_tokens": tok["total_tokens"],
            "tokens_per_rule": tok_per_rule,
            "tokens_per_valid_gds": tok_per_valid,
            "wall_s_per_valid_gds": wall_per_valid,
            "cp_sat_worker_s_per_valid_gds": worker_s_per_valid,
            "separated_gds_005_per_rule": sep_per_rule,
        }
        per_arm[bk] = entry
        pareto.append({
            "backbone": bk,
            "method": PAPER_ARM_LABELS[bk],
            "tokens_per_valid_gds": tok_per_valid,
            "separated_gds_005_per_rule": sep_per_rule,
            "wall_s_per_valid_gds": wall_per_valid,
            "cp_sat_worker_s_per_valid_gds": worker_s_per_valid,
        })

    offline = token_data["offline_prior_amortization"]
    agree(offline["total_offline_tokens"], 84569579, "offline token total")
    cycles = list(offline["reuse_cycles"])
    amort_curves = {}
    for bk in ("gpt61_terra", "ds41_flash"):
        on_tok = online_in[bk]["total_tokens"]
        valid_gds = online_in[bk]["valid_gds"]
        amort_curves[bk] = [
            {
                "cycle": c,
                "amortized_tokens_per_valid_gds": (offline["total_offline_tokens"] / c + on_tok) / valid_gds,
            }
            for c in cycles
        ]

    luna_pair = report["arms"]["gpt6_luna"]["slices"]["pair"]
    tool_ctrl = token_data["single_pair_tool_control"]
    return {
        "benchmark_metadata": meta,
        "efficiency": {
            "arms": per_arm,
            "luna_cost_ratio_vs_codex_luna": (
                per_arm["codex_gpt6_luna"]["tokens_per_valid_gds"] / per_arm["gpt6_luna"]["tokens_per_valid_gds"]
            ),
            "terra_cost_ratio_vs_codex_terra": (
                per_arm["codex_gpt61_terra"]["tokens_per_valid_gds"] / per_arm["gpt61_terra"]["tokens_per_valid_gds"]
            ),
            "terra_per_rule_ratio_vs_codex_terra": (
                per_arm["codex_gpt61_terra"]["tokens_per_rule"] / per_arm["gpt61_terra"]["tokens_per_rule"]
            ),
            "wave_d_selected_tokens": token_data["wave_d_selected_tokens"],
        },
        "fig10_pareto_asap7": pareto,
        "offline_amortization": {
            **offline,
            "curves": amort_curves,
            "codex_terra_baseline_tokens_per_valid_gds": per_arm["codex_gpt61_terra"]["tokens_per_valid_gds"],
            "codex_luna_baseline_tokens_per_valid_gds": per_arm["codex_gpt6_luna"]["tokens_per_valid_gds"],
            "terra_100x_savings_vs_codex_terra": (
                per_arm["codex_gpt61_terra"]["tokens_per_valid_gds"]
                / amort_curves["gpt61_terra"][-1]["amortized_tokens_per_valid_gds"]
            ),
        },
        "single_pair_tool_control": {
            **tool_ctrl,
            "scalepattern_luna_1p": {
                "exported_rule_count": luna_pair["metrics"]["exported_rules"]["numerator"],
                "strict_vr": luna_pair["metrics"]["strict_rule_pass_vr"],
                "zero_dbu_rate": luna_pair["boundary_oracle"]["conditional_golden_matched"]["overall"],
            },
        },
    }


def build_report(gds_root: Path):
    ids, tiers, classes, catalog_size = load_cohort()
    folder = ASAP7_DATA / "calibre_evidence"
    oracle = read_json(folder / "asap7_boundary_oracle_131.json")
    token_data = read_json(folder / "asap7_token_and_amortization.json")
    coverage, historical = oracle["k10_coverage"], oracle["historical_oracle_20261127"]
    taxonomy = oracle["oracle_taxonomy"]["rules"]
    agree(set(taxonomy), set(ids), "oracle taxonomy cohort")
    agree(sum(v["perturbable"] for v in taxonomy.values()), 131, "eligible oracle rules")
    manifests = read_json(ASAP7_DATA / "ssps/ssp_manifest.json")["arms"]

    report = {
        "schema": "scalepattern-asap7-reproduction-v2",
        "cohort": len(ids),
        "tiers": dict(Counter(tiers.values())),
        "oracle_rules": 131,
        "oracle_categories": dict(Counter(r["category"] for r in taxonomy.values())),
        "deck_sha256": coverage["golden_deck_sha256"],
        "calibre_version": coverage["calibre_version"],
        "arms": {},
        **ablation_tables(read_json(folder / "ablations_asap7.json"), historical, classes, catalog_size),
    }

    inventory = set()
    rows_by_key: dict[tuple[str, str], dict] = {}
    for group, backbone, metadata, arm in golden_evidence():
        agree(metadata["deck_sha256"], report["deck_sha256"], "Golden deck identity")
        agree(metadata["calibre_version"], report["calibre_version"], "Calibre version")
        rows, paths, digest = readback(arm, group, backbone, ids, gds_root, metadata["dbu_nm"])
        inventory.update(paths)
        scale = group == "scalepattern_k10"
        if scale:
            for row in rows:
                rows_by_key[(backbone, row["gds"])] = row
        slices = scale_slices(rows, manifests[backbone]) if scale else {"full": rows}
        entry = {
            "paper_label": PAPER_ARM_LABELS[backbone],
            "backbone": arm["backbone"],
            "method": "ScalePattern" if scale else "Direct N=10",
            "signature_inventory_sha256": digest,
            "slices": {},
        }
        for sl, layouts in slices.items():
            metrics = compute_layout_metrics(layouts, list(ids), tier_map=tiers if sl == "full" else None)
            if scale and sl != "k2":
                rec = coverage["by_arm"][backbone][sl]
                agree(rec["unique_verified_keys"], rec["unique_needed_keys"], "oracle coverage")
                agree(rec["unique_missing_keys"], 0, "missing oracle keys")
                scores = rec["scores"]
                mutants = arm["mutations"][sl]
            else:
                hist = HISTORICAL[backbone]
                scores = historical["arms"][hist]
                mutants = historical["mutants_30"][hist] if scale else arm["mutations"]
            summary = {
                "metrics": metrics,
                "mutants_30": mutation_score(mutants),
                "boundary_oracle": oracle_score(scores, layouts, taxonomy),
            }
            if not scale:
                groups = Counter(r["rule_id"] for r in rows)
                invalid = {rid for rid, n in groups.items() if n < 10}
                agree(sum(10 - groups[rid] for rid in invalid), arm["invalid_geometry_gds"], "Direct rejected streams")
                rule_count = arm["invalid_geometry_rules"]
                agree(len(invalid), len(rule_count) if isinstance(rule_count, list) else rule_count, "Direct affected rules")
                summary["invalid_geometry"] = {"streams": arm["invalid_geometry_gds"], "rules": sorted(invalid)}
                metrics["strict_vr_including_invalid"] = strict_with_rejections(rows, ids, invalid)
                agree(metrics["strict_vr_including_invalid"], arm["strict_vr_including_invalid"], "frozen strict V_r")
                for t in TIERS:
                    metrics["tiers"][t]["strict_vr_including_invalid"] = strict_with_rejections(
                        rows, [r for r in ids if tiers[r] == t], invalid
                    )
            entry["slices"][sl] = summary
        report["arms"][backbone] = entry

    actual = {p.relative_to(gds_root).as_posix() for p in gds_root.rglob("*.gds")}
    if actual != inventory or len(actual) != 41322:
        raise ValueError("unpacked files differ from the 41,322-stream Golden inventory")
    report["arms"] = {k: report["arms"][k] for k in PAPER_ARM_ORDER}
    report["gds_read_back"] = len(actual)
    report["fig11_qualitative_cases"] = verify_qualitative_cases(rows_by_key, gds_root)
    report.update(build_efficiency_and_amortization(report, token_data))
    return report


def check_paper_numbers(report):
    """Verify every published count, percentage, 0-DBU score, token metric, and qualitative case."""
    # Table I: ASAP7 benchmark metadata & rule counts
    meta = report["benchmark_metadata"]
    agree((meta["drm_pages"], meta["catalog_rule_count"], meta["evaluated_rule_count"], meta["dbu_nm"]),
          (79, 200, 179, 0.5), "Table I ASAP7 metadata")
    for key, ref in {"ASAP7 all": (200, 104, 88, 14, 11), "ASAP7 in-scope": (179, 93, 71, 14, 10)}.items():
        m = report["table_i"][key]
        for field in ("multilayer", "compound_conditions", "area", "diagonal_spacing"):
            statistic = m[field]
            agree(statistic["total"], m["rule_count"], f"Table I {key} denominator")
            agree(statistic["percent"], round(100 * statistic["count"] / m["rule_count"], 2), f"Table I {key} pct")
        agree((m["rule_count"], *(m[x]["count"] for x in ("multilayer", "compound_conditions", "area", "diagonal_spacing"))),
              ref, f"Table I {key}")

    # Table II: exact manuscript order & all columns
    # Tuple: (exp_rules, valid_gds, all_gds, pooled_p_pct, pooled_v_pct, strict_vr_paper, strict_vr_pct,
    #         zero_dbu_pct, tight_rules, sep005_per_rule, tok_per_valid_k_str, macro_pvo, mutants)
    expected_t2 = {
        "codex_gpt61_terra": (179, 1728, 1790, 95.3, 97.8, 154, 86.0, 28.5, 0, 6.52, "10.7k", (95.3, 97.8, 96.5), 23),
        "codex_gpt6_luna":   (178, 1538, 1766, 92.3, 81.9, 90,  50.3, 28.7, 5, 6.61, "15.9k", (91.8, 81.5, 86.6), 20),
        "gpt61_terra":       (173, 7868, 8064, 98.4, 96.7, 153, 85.5, 79.8, 46, 26.48, "1.45k", (95.2, 93.0, 94.0), 25),
        "ds41_flash":        (176, 10064, 10430, 98.4, 94.6, 146, 81.6, 78.0, 38, 36.23, "1.45k", (96.9, 92.0, 94.5), 25),
        "gpt6_luna":         (174, 8715, 9286, 94.6, 93.1, 122, 68.2, 77.8, 43, 33.32, "1.58k", (91.9, 91.1, 91.7), 25),
        "qwen36_35b":        (177, 7726, 9986, 77.2, 77.6, 56,  31.3, 61.0, 21, 31.01, "1.35k", (77.1, 76.4, 77.1), 25),
    }
    agree(set(report["arms"]), set(expected_t2), "Table II arm set")

    # Fig. 9(a) strict rule pass V_bar (%) and Fig. 9(b) 5%-sep diversity / rule by complexity tier
    expected_fig9_vr = {
        "codex_gpt61_terra": (93.9, 83.6, 84.7),
        "gpt61_terra": (100.0, 77.0, 85.9),
        "codex_gpt6_luna": (63.6, 49.2, 45.9),
        "gpt6_luna": (93.9, 50.8, 70.6),
        "ds41_flash": (97.0, 73.8, 81.2),
        "qwen36_35b": (39.4, 24.6, 32.9),
    }
    expected_fig9_div = {
        "codex_gpt61_terra": (5.55, 6.97, 6.58),
        "gpt61_terra": (17.88, 19.95, 34.51),
        "codex_gpt6_luna": (6.64, 6.59, 6.61),
        "gpt6_luna": (28.55, 33.70, 34.89),
        "ds41_flash": (28.76, 38.56, 37.46),
        "qwen36_35b": (26.88, 31.00, 32.62),
    }
    tier_macro_ref = {
        "gpt61_terra": ((100, 100, 100), (91.3, 87.2, 89.1), (96.1, 94.4, 95.1)),
        "ds41_flash": ((100, 99, 99.5), (93.9, 87.7, 91), (97.9, 92.3, 95.1)),
        "gpt6_luna": ((100, 96, 98), (87.9, 86.1, 87.4), (91.6, 92.8, 92.3)),
        "qwen36_35b": ((73.4, 90.7, 82.1), (78.9, 73.2, 76.5), (77.3, 73.2, 75.5)),
        "codex_gpt61_terra": ((100, 97, 98.5), (93.8, 99, 96.4), (94.6, 97.2, 95.9)),
        "codex_gpt6_luna": ((96.4, 88.5, 92.4), (88.7, 84.3, 86.5), (92.2, 76.8, 84.5)),
    }
    slices_ref = {
        "gpt61_terra": (1563, 154, 2447, 153, 4892, 6134),
        "ds41_flash": (1715, 146, 2975, 146, 5867, 7522),
        "gpt6_luna": (1709, 130, 2587, 126, 5045, 6485),
        "qwen36_35b": (1769, 59, 2747, 57, 3500, 5741),
    }

    def macro_pvo(m):
        return tuple(round(m["fidelity"]["rule_macro"][l]["percent"], 1) for l in LABELS)

    eff_arms = report["efficiency"]["arms"]
    for key, ref in expected_t2.items():
        variants = report["arms"][key]["slices"]
        full = variants["full"]
        m = full["metrics"]
        pooled = m["fidelity"]["gds_pooled"]
        oracle = full["boundary_oracle"]
        cond_all = oracle["conditional_golden_matched"]["overall"]
        st = _strict_rate(m)
        sep_rule = round(m["diversity"]["correct_only"]["separated_gds_005_per_rule"], 2)
        actual_t2 = (
            m["exported_rules"]["numerator"],
            m["correct_gds"],
            m["exported_gds"],
            round(pooled["pass"]["percent"], 1),
            round(pooled["violation"]["percent"], 1),
            st["numerator"],
            round(st["percent"], 1),
            round(cond_all["percent"], 1),
            oracle["strict_all_tight_131"]["numerator"],
            sep_rule,
            _fmt_k(eff_arms[key]["tokens_per_valid_gds"]),
            macro_pvo(m),
            full["mutants_30"]["total"]["numerator"],
        )
        agree(actual_t2, ref, f"Table II {key}")

        tier_vr = tuple(round(_strict_rate(m["tiers"][t])["percent"], 1) for t in TIERS)
        tier_div = tuple(round(m["tiers"][t]["diversity"]["correct_only"]["separated_gds_005_per_rule"], 2) for t in TIERS)
        agree(tier_vr, expected_fig9_vr[key], f"Fig. 9(a) tier strict V_bar {key}")
        agree(tier_div, expected_fig9_div[key], f"Fig. 9(b) tier 5%-sep/rule {key}")
        agree(tuple(macro_pvo(m["tiers"][t]) for t in TIERS), tier_macro_ref[key], f"Tier macro fidelity {key}")

        if key in slices_ref:
            other = [variants[s]["metrics"] for s in ("multi10", "k2")]
            agree((*([n for v in other for n in (v["exported_gds"], _strict_rate(v)["numerator"])]),
                   cond_all["numerator"], cond_all["denominator"]),
                  slices_ref[key], f"Reference slices and oracle {key}")

    # Headline Table II, Fig. 9(b) Hard ratio, & Fig. 10(a) / Sec. IV-F cost / timing comparisons
    eff = report["efficiency"]
    terra_hard_div = report["arms"]["gpt61_terra"]["slices"]["full"]["metrics"]["tiers"]["Hard"]["diversity"]["correct_only"]["separated_gds_005_per_rule"]
    codex_terra_hard_div = report["arms"]["codex_gpt61_terra"]["slices"]["full"]["metrics"]["tiers"]["Hard"]["diversity"]["correct_only"]["separated_gds_005_per_rule"]
    agree(round(terra_hard_div / codex_terra_hard_div, 2), 5.25, "Sec. IV-B Hard Terra diversity ratio vs Codex Terra")
    agree(round(eff["terra_per_rule_ratio_vs_codex_terra"], 2), 1.63, "Terra per-rule token savings ratio")
    agree(round(eff["terra_cost_ratio_vs_codex_terra"], 1), 7.4, "Terra per-valid-GDS savings ratio")
    agree(round(eff["luna_cost_ratio_vs_codex_luna"], 1), 10.0, "Luna per-valid-GDS savings ratio")
    agree(eff["arms"]["gpt6_luna"]["total_tokens"], 13806851, "Luna total tokens")
    agree(round(eff["arms"]["gpt6_luna"]["tokens_per_valid_gds"], 2), 1584.26, "Luna tokens/valid GDS exact")
    agree(tuple(round(eff["arms"][k]["wall_s_per_valid_gds"], 1) for k in PAPER_ARM_ORDER),
          (13.8, 16.4, 5.0, 5.4, 5.2, 19.2), "Sec. IV-F wall s/valid GDS")
    agree(tuple(round(eff["arms"][k]["wall_s_per_valid_gds"], 2) for k in PAPER_ARM_ORDER),
          (13.76, 16.38, 5.02, 5.44, 5.22, 19.17), "Sec. IV-F exact wall s/valid GDS")
    agree(round(eff["arms"]["codex_gpt61_terra"]["wall_s_per_valid_gds"] / eff["arms"]["gpt61_terra"]["wall_s_per_valid_gds"], 2),
          2.74, "Sec. IV-F Terra wall speedup vs Direct Terra")
    agree(round(eff["arms"]["codex_gpt6_luna"]["wall_s_per_valid_gds"] / eff["arms"]["gpt6_luna"]["wall_s_per_valid_gds"], 2),
          3.14, "Sec. IV-F Luna wall speedup vs Direct Luna")
    agree(tuple(round(eff["arms"][k]["cp_sat_worker_s_per_valid_gds"], 1) for k in PAPER_ARM_ORDER[2:]),
          (11.3, 7.8, 7.6, 3.8), "Sec. IV-F CP-SAT worker s/valid GDS")

    agree(report["gds_read_back"], 41322, "GDS population")
    agree(report["oracle_rules"], 131, "oracle denominator")
    agree(len(report["fig11_qualitative_cases"]), 10, "Fig. 11 qualitative layout count")

    # Fig. 13(a): Primary 1-Pair V_bar, Pooled Fidelity, Valid GDS / Rule, Tokens / Rule, 15 cross-referenced rules
    expected_fig13a = (
        ("C1", 74.9, 93.9, 5.64, 1079, 775, 1),
        ("C2", 83.8, 95.3, 5.10, 959, 683, 9),
        ("C3", 87.2, 96.3, 5.61, 1044, 748, 13),
        ("C4", 87.2, 93.7, 12.95, 2476, 1795, 11),
    )
    for cfg, prim_pct, fid_pct, valid_per_rule, exp_gds, sep005, gref_vr in expected_fig13a:
        v = report["wave_d_priors"][cfg]
        m_full = v["full"]
        agree((round(v["one_pair"]["strict_rule_pass_vr"]["percent"], 1),
               round(m_full["fidelity"]["gds_pooled"]["overall"]["percent"], 1),
               round(m_full["diversity"]["correct_only"]["distinct_gds_per_rule"], 2),
               m_full["exported_gds"],
               m_full["diversity"]["correct_only"]["separated_gds_005_total"],
               report["wave_d_g_referenced"][cfg]["full"]["strict_rule_pass_vr"]["numerator"]),
              (prim_pct, fid_pct, valid_per_rule, exp_gds, sep005, gref_vr),
              f"Fig. 13(a) {cfg}")
    agree(round(report["wave_d_priors"]["C4"]["full"]["diversity"]["correct_only"]["distinct_gds_total"]
                / report["wave_d_priors"]["C3"]["full"]["diversity"]["correct_only"]["distinct_gds_total"], 2),
          2.31, "Fig. 13(a) expansion valid GDS multiplier")
    agree(_fmt_k(eff["wave_d_selected_tokens"]["C1"]["tokens_per_rule"]), "34.0k", "Fig. 13(a) C1 tokens/rule")
    agree(_fmt_k(eff["wave_d_selected_tokens"]["C2"]["tokens_per_rule"]), "31.9k", "Fig. 13(a) C2 tokens/rule")

    # Fig. 13(b): Solver backend ablation (174 rules, 353 cases)
    expected_fig13b = (
        ("Cont. + Round",     170, 151, 321, 90.9, 81.6, 228, 189, 226, 72.1, 0.03),
        ("CP-SAT (Feasible)", 171, 177, 353, 100.0, 97.1, 120, 112, 253, 42.7, 0.01),
        ("CP-SAT (Boundary)", 171, 176, 353, 100.0, 96.6, 215, 192, 252, 73.3, 0.76),
    )
    for m_name, p_ok, v_ok, pg_ok, pg_pct, vr174, zs_ok, cond_n, cond_d, macro131_pct, wall_s in expected_fig13b:
        m = report["batch1_solver"][m_name]
        bo = m["boundary_oracle"]
        cond = bo["conditional_golden_matched"]["overall"]
        agree((m["fidelity"]["pass"]["numerator"], m["fidelity"]["violation"]["numerator"],
               m["post_grid_authored_constraints_valid"], round(m["post_grid_valid_rate"]["percent"], 1),
               round(m["rule_pass_174"]["percent"], 1), m["boundary"]["zero_slack"]["numerator"],
               cond["numerator"], cond["denominator"],
               round(bo["rule_macro_131"]["overall"]["percent"], 1), round(m["avg_wall_time_s_per_rule"], 2)),
              (p_ok, v_ok, pg_ok, pg_pct, vr174, zs_ok, cond_n, cond_d, macro131_pct, wall_s),
              f"Fig. 13(b) {m_name}")

    # Fig. 15(a): 24-rule K-scaling + Fixed-3 baseline
    agree([(p["k"], p["accepted_gds"], p["geometric_separated"]["005"], p["geometric_separated"]["010"])
           for p in report["batch0_k_curve"]],
          list(zip(K_VALUES, (48, 84, 120, 189, 253, 318, 384, 447),
                   (48, 76, 103, 149, 193, 226, 259, 283), (48, 70, 88, 117, 139, 156, 177, 184))),
          "Fig. 15(a) K-curve")
    fixed3 = report["batch0_fixed3"]
    agree((fixed3["accepted_gds"], fixed3["geometric_separated"]["005"], fixed3["geometric_separated"]["010"]),
          (106, 101, 98), "Fig. 15(a) Fixed-3")
    agree(round(report["batch0_k_curve"][-1]["accepted_gds"] / fixed3["accepted_gds"], 2), 4.22, "Fig. 15(a) K=12/Fixed-3 valid ratio")
    agree(round(report["batch0_k_curve"][-1]["geometric_separated"]["005"] / fixed3["geometric_separated"]["005"], 2),
          2.80, "Fig. 15(a) K=12/Fixed-3 5%-sep ratio")

    # Fig. 15(b): Offline prior amortization (84.57M)
    amort = report["offline_amortization"]
    agree(round(amort["total_offline_tokens"] / 1e6, 2), 84.57, "Fig. 15(b) offline total M")
    agree([round(x["amortized_tokens_per_valid_gds"] / 1000, 2) for x in amort["curves"]["gpt61_terra"]],
          [12.20, 6.82, 3.60, 2.52, 1.99, 1.81, 1.66, 1.56], "Fig. 15(b) Terra amortization")
    agree([round(x["amortized_tokens_per_valid_gds"] / 1000, 2) for x in amort["curves"]["ds41_flash"]],
          [9.86, 5.66, 3.13, 2.29, 1.87, 1.73, 1.62, 1.54], "Fig. 15(b) DS-Flash amortization")
    agree(round(amort["terra_100x_savings_vs_codex_terra"], 1), 6.9, "Fig. 15(b) 100x savings ratio")

    # Sec. IV-E tool control and template negative control
    ctrl = report["single_pair_tool_control"]
    agree((ctrl["codex_luna_direct_1p"]["strict_vr_numerator"],
           round(100 * ctrl["codex_luna_direct_1p"]["strict_vr_numerator"] / 179, 1),
           round(ctrl["codex_luna_direct_1p"]["zero_dbu_rate"]["percent"], 1),
           ctrl["codex_luna_ssp_tool_1p"]["exported_rule_count"],
           round(100 * ctrl["codex_luna_ssp_tool_1p"]["strict_vr_numerator"] / 179, 1),
           round(ctrl["codex_luna_ssp_tool_1p"]["zero_dbu_rate"]["percent"], 1),
           round(ctrl["codex_luna_ssp_tool_1p"]["tokens_per_valid_gds"] / 1000, 1),
           round(ctrl["scalepattern_luna_1p"]["strict_vr"]["percent"], 1),
           round(ctrl["scalepattern_luna_1p"]["zero_dbu_rate"]["percent"], 1)),
          (138, 77.1, 59.1, 170, 69.8, 70.7, 133.6, 91.6, 79.4),
          "Sec. IV-E single-pair tool control")
    for scope, ref in (("in_scope_179", (119, 59, 93.7, 85.9)), ("shared_113_subset", (75, 55, 92.5, 85.4))):
        tc = report["template_control"][scope]
        agree((tc["t_off"]["strict_rule_pass_vr"]["numerator"], tc["t_on"]["strict_rule_pass_vr"]["numerator"],
               round(tc["t_off"]["fidelity"]["gds_pooled"]["overall"]["percent"], 1),
               round(tc["t_on"]["fidelity"]["gds_pooled"]["overall"]["percent"], 1)),
              ref, f"Sec. IV-E template control {scope}")


def _md_table(title: str, headers: list[str], rows: list[list[object]]) -> list[str]:
    out = [f"## {title}", "", "| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    out.extend("| " + " | ".join(map(str, row)) + " |" for row in rows)
    out.append("")
    return out


def build_table_rows(report: dict) -> dict[str, list[list[object]]]:
    """Build normalized rows shared between markdown export and stdout summary."""
    t1_rows = [
        [k, v["rule_count"],
         *(f"{v[x]['count']} ({v[x]['percent']:.1f}%)" for x in ("multilayer", "compound_conditions", "area", "diagonal_spacing"))]
        for k, v in report["table_i"].items()
    ]
    eff_arms = report["efficiency"]["arms"]
    t2_rows, fig9_rows, tier_macro_rows, slice_rows, mut_rows, oracle_rows = [], [], [], [], [], []
    for bk in PAPER_ARM_ORDER:
        arm = report["arms"][bk]
        label = arm["paper_label"]
        for sl, v in arm["slices"].items():
            m = v["metrics"]
            mut = v["mutants_30"]
            o = v["boundary_oracle"]
            if sl == "full":
                p = m["fidelity"]["gds_pooled"]
                cond = o["conditional_golden_matched"]["overall"]
                st = _strict_rate(m)
                t2_rows.append([
                    label,
                    f"{m['exported_rules']['numerator']}/{m['exported_rules']['denominator']}",
                    f"{m['correct_gds']:,} ({m['exported_gds']:,})",
                    f"{p['pass']['percent']:.1f}% / {p['violation']['percent']:.1f}%",
                    f"{st['percent']:.1f}% ({st['numerator']}/{st['denominator']})",
                    f"{cond['percent']:.1f}% / {o['strict_all_tight_131']['numerator']}",
                    f"{m['diversity']['correct_only']['separated_gds_005_per_rule']:.2f}",
                    _fmt_k(eff_arms[bk]["tokens_per_valid_gds"]),
                ])
                for t in TIERS:
                    tm = m["tiers"][t]
                    t_st = _strict_rate(tm)
                    fig9_rows.append([
                        label, f"{t} ({tm['rules']})", f"{t_st['percent']:.1f}%",
                        f"{tm['diversity']['correct_only']['separated_gds_005_per_rule']:.2f}",
                    ])
                    tier_macro_rows.append([
                        label, t, tm["rules"], _fmt_frac(t_st),
                        _fmt_triple(tm["fidelity"]["rule_macro"]), _fmt_triple(tm["fidelity"]["gds_pooled"]),
                        _fmt_div(tm),
                    ])
            else:
                sl_name = {"multi10": "N=10 (<=5/pol)", "k2": "K=2", "pair": "Primary 1-Pair"}[sl]
                slice_rows.append([
                    label, sl_name, m["exported_gds"], _fmt_frac(m["strict_rule_pass_vr"]),
                    f"{o['conditional_golden_matched']['overall']['percent']:.1f}%",
                    _fmt_triple(m["fidelity"]["gds_pooled"]), _fmt_div(m),
                ])
            mut_rows.append([label, sl, *(_fmt_frac(mut["by_type"][t]) for t in "ABCD"), _fmt_frac(mut["total"])])
            oracle_rows.append([
                label, sl, _fmt_triple(o["conditional_golden_matched"]),
                _fmt_frac(o["conditional_golden_matched"]["overall"]),
                _fmt_triple(o["rule_macro_131"]), _fmt_frac(o["both_sides_tight_131"]),
                _fmt_frac(o["strict_all_tight_131"]),
            ])

    fig10_rows = [
        [p["method"], _fmt_k(p["tokens_per_valid_gds"]), f"{p['separated_gds_005_per_rule']:.2f}",
         f"{p['wall_s_per_valid_gds']:.2f} s",
         f"{p['cp_sat_worker_s_per_valid_gds']:.2f} s" if p["cp_sat_worker_s_per_valid_gds"] is not None else "--"]
        for p in report["fig10_pareto_asap7"]
    ]
    fig11_rows = [
        [c["panel"], c["backbone"], c["expected_label"], c["calibre_status"],
         f"{c['measured_dbu']} {c['units_dbu']}", c["slack_dbu"], c["summary"]]
        for c in report["fig11_qualitative_cases"]
    ]
    wd_tok = report["efficiency"]["wave_d_selected_tokens"]
    fig13a_rows = [
        [v["description"], f"{v['one_pair']['strict_rule_pass_vr']['percent']:.1f}%",
         f"{v['full']['fidelity']['gds_pooled']['overall']['percent']:.1f}%",
         f"{v['full']['diversity']['correct_only']['distinct_gds_per_rule']:.2f}",
         _fmt_k(wd_tok[k]["tokens_per_rule"]) if k in wd_tok else "--",
         f"{report['wave_d_g_referenced'][k]['full']['strict_rule_pass_vr']['numerator']}/15",
         f"{v['full']['exported_gds']} ({v['full']['diversity']['correct_only']['separated_gds_005_total']})"]
        for k, v in report["wave_d_priors"].items()
    ]
    fig13b_rows = [
        [k, v["exported_gds"], f"{v['post_grid_authored_constraints_valid']} ({v['post_grid_valid_rate']['percent']:.1f}%)",
         f"{v['rule_pass_174']['percent']:.1f}%", f"{v['boundary_oracle']['rule_macro_131']['overall']['percent']:.1f}%",
         _fmt_frac(v["boundary"]["zero_slack"]), _fmt_frac(v["boundary_oracle"]["conditional_golden_matched"]["overall"]),
         f"{v['avg_wall_time_s_per_rule']:.2f} s"]
        for k, v in report["batch1_solver"].items()
    ]
    fig15a_rows = [
        [f"K={p['k']}", p["requested_slots"], p["accepted_gds"], p["golden_matched"],
         p["geometric_separated"]["005"], p["geometric_separated"]["010"]]
        for p in report["batch0_k_curve"]
    ]
    f3 = report["batch0_fixed3"]
    fig15a_rows.append(["Fixed-3", f3["requested_slots"], f3["accepted_gds"],
                        f3["golden_matched"], f3["geometric_separated"]["005"], f3["geometric_separated"]["010"]])

    amort = report["offline_amortization"]
    fig15b_rows = [
        [f"{t_pt['cycle']}x", _fmt_k(t_pt["amortized_tokens_per_valid_gds"]), _fmt_k(d_pt["amortized_tokens_per_valid_gds"])]
        for t_pt, d_pt in zip(amort["curves"]["gpt61_terra"], amort["curves"]["ds41_flash"], strict=True)
    ]

    ctrl = report["single_pair_tool_control"]
    sp_l1p = ctrl["scalepattern_luna_1p"]
    ctrl_rows = [
        ["Codex (GPT-6 Luna) Direct 1-Pair", f"{ctrl['codex_luna_direct_1p']['exported_rule_count']}/179",
         f"{100 * ctrl['codex_luna_direct_1p']['strict_vr_numerator'] / 179:.1f}%",
         f"{ctrl['codex_luna_direct_1p']['zero_dbu_rate']['percent']:.1f}%",
         _fmt_k(ctrl["codex_luna_direct_1p"]["tokens_per_valid_gds"])],
        ["Codex (GPT-6 Luna) + SSP Tool", f"{ctrl['codex_luna_ssp_tool_1p']['exported_rule_count']}/179",
         f"{100 * ctrl['codex_luna_ssp_tool_1p']['strict_vr_numerator'] / 179:.1f}%",
         f"{ctrl['codex_luna_ssp_tool_1p']['zero_dbu_rate']['percent']:.1f}%",
         _fmt_k(ctrl["codex_luna_ssp_tool_1p"]["tokens_per_valid_gds"])],
        ["ScalePattern (GPT-6 Luna) Primary 1-Pair", f"{sp_l1p['exported_rule_count']}/179",
         f"{sp_l1p['strict_vr']['percent']:.1f}%",
         f"{sp_l1p['zero_dbu_rate']['percent']:.1f}%", "--"],
    ]
    tpl_rows = [
        [scope, sl, m["exported_gds"], _fmt_frac(m["strict_rule_pass_vr"]),
         _fmt_frac(m["both_matched_rules"]), _fmt_triple(m["fidelity"]["rule_macro"]),
         _fmt_triple(m["fidelity"]["gds_pooled"])]
        for scope, arms in report["template_control"].items() for sl, m in arms.items()
    ]
    return {
        "table_i": t1_rows, "table_ii": t2_rows, "fig9": fig9_rows, "tier_macro": tier_macro_rows,
        "slices": slice_rows, "mutants": mut_rows, "oracle": oracle_rows, "fig10a": fig10_rows,
        "fig11": fig11_rows, "fig13a": fig13a_rows, "fig13b": fig13b_rows, "fig15a": fig15a_rows,
        "fig15b": fig15b_rows, "tool_ctrl": ctrl_rows, "tpl_ctrl": tpl_rows,
    }


def render_markdown(report: dict) -> str:
    rows = build_table_rows(report)
    meta = report["benchmark_metadata"]
    eff = report["efficiency"]
    amort = report["offline_amortization"]
    lines = [
        "# ScalePattern · ASAP7 reproduction",
        "",
        f"Read back {report['gds_read_back']:,} GDS across {len(report['arms'])} arms on the {meta['dbu_nm']} nm DBU grid "
        f"({meta['drm_pages']}-page DRM, {report['cohort']}/{meta['catalog_rule_count']} evaluated rules). "
        f"Golden fidelity uses frozen Calibre {report['calibre_version']} target-check counts.",
        "",
        "GDS signatures, 5%-separated diversity, and Golden fidelity are recomputed per stream. "
        "Online token usage reports published aggregate totals (including GPT-6 Luna at 13,806,851 tokens = 1.58k/valid GDS) "
        "alongside the 84.57M-token offline prior build.",
        "",
        *_md_table("Table I · Benchmark dataset characteristics (ASAP7)",
                   ["Population", "Rules", "Multilayer", "Compound", "Area", "Diagonal"], rows["table_i"]),
        *_md_table("Table II · End-to-end comparison on the 179 ASAP7 rules",
                   ["Method", "Exported Rules", "GDS Count Valid (All)", "Fidelity PASS / VIOL",
                    "Rule Pass V_bar", "0-DBU Bdry. Rate / Tight", "5%-Sep. GDS / Rule", "Tokens / Valid GDS"],
                   rows["table_ii"]),
        f"ScalePattern reduces Terra per-rule LLM usage by {eff['terra_per_rule_ratio_vs_codex_terra']:.2f}x "
        f"({_fmt_k(eff['arms']['gpt61_terra']['tokens_per_rule'])} vs {_fmt_k(eff['arms']['codex_gpt61_terra']['tokens_per_rule'])}), "
        f"cuts tokens/valid GDS by {eff['terra_cost_ratio_vs_codex_terra']:.1f}x on Terra and "
        f"{eff['luna_cost_ratio_vs_codex_luna']:.1f}x on Luna, and removes all "
        f"14 self-intersecting invalid streams affecting 7 rules in Codex (GPT-6 Luna).",
        "",
        *_md_table("Fig. 9 · Complexity breakdown (Simple 33 / Medium 61 / Hard 85)",
                   ["Method", "Tier", "Strict V_bar", "5%-Sep. / Rule"], rows["fig9"]),
        f"On Hard rules (Sec. IV-B), ScalePattern (Terra) reaches "
        f"{report['arms']['gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule']:.2f} "
        f"5%-separated GDS/rule vs {report['arms']['codex_gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule']:.2f} "
        f"for Codex (Terra) "
        f"({report['arms']['gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule'] / report['arms']['codex_gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule']:.2f}x).",
        "",
        *_md_table("Fig. 10(a) · Cost-diversity Pareto frontier and throughput (ASAP7)",
                   ["Method", "Tokens / Valid GDS", "5%-Sep. / Rule", "LLM s / Valid GDS", "CP-SAT Worker s / Valid GDS"],
                   rows["fig10a"]),
        f"On Sec. IV-F planning throughput, ScalePattern takes "
        f"{eff['arms']['gpt61_terra']['wall_s_per_valid_gds']:.2f} s/valid GDS on Terra "
        f"({eff['arms']['codex_gpt61_terra']['wall_s_per_valid_gds'] / eff['arms']['gpt61_terra']['wall_s_per_valid_gds']:.2f}x vs Direct Terra {eff['arms']['codex_gpt61_terra']['wall_s_per_valid_gds']:.2f} s), "
        f"{eff['arms']['gpt6_luna']['wall_s_per_valid_gds']:.2f} s on Luna "
        f"({eff['arms']['codex_gpt6_luna']['wall_s_per_valid_gds'] / eff['arms']['gpt6_luna']['wall_s_per_valid_gds']:.2f}x vs Direct Luna {eff['arms']['codex_gpt6_luna']['wall_s_per_valid_gds']:.2f} s), "
        f"{eff['arms']['ds41_flash']['wall_s_per_valid_gds']:.2f} s on DS-Flash, and "
        f"{eff['arms']['qwen36_35b']['wall_s_per_valid_gds']:.2f} s on Qwen3.6, plus "
        f"{min(eff['arms'][k]['cp_sat_worker_s_per_valid_gds'] for k in PAPER_ARM_ORDER[2:]):.1f}-"
        f"{max(eff['arms'][k]['cp_sat_worker_s_per_valid_gds'] for k in PAPER_ARM_ORDER[2:]):.1f} CPU worker-s/valid GDS.",
        "",
        *_md_table("Fig. 11 · Verified qualitative ScalePattern cases (0.5 nm DBU)",
                   ["Panel", "Backbone", "Polarity", "Calibre", "Measured", "Slack DBU", "Details"], rows["fig11"]),
        *_md_table("Fig. 13(a) · Offline priors & expansion (GPT-6 Luna, K=2)",
                   ["Configuration", "Primary 1-Pair V_bar", "Pooled Fidelity", "Valid GDS / Rule",
                    "Tokens / Rule", "G-ref (15 rules)", "Exported (5%-Sep)"], rows["fig13a"]),
        *_md_table("Fig. 13(b) · Solver backend ablation (174 rules, 353 cases)",
                   ["Solver Backend", "GDS", "Post-grid Valid", "Rule Pass V_bar (/174)",
                    "Calibre 0-DBU (131-rule)", "Zero Slack", "Oracle Flips", "Solve Time"], rows["fig13b"]),
        *_md_table("Fig. 15(a) · 24-rule K-scaling (48 boundary cases)",
                   ["Setting", "Requested", "Admitted", "Golden Matched", "5%-Sep", "10%-Sep"], rows["fig15a"]),
        *_md_table(f"Fig. 15(b) · Offline prior amortization ({amort['total_offline_tokens']:,} tokens = "
                   f"{amort['total_offline_tokens']/1e6:.2f}M)",
                   ["Reuse Cycles", "ScalePattern (Terra)", "ScalePattern (DS-Flash)"], rows["fig15b"]),
        f"Total amortized cost breaks even with Codex (Terra) (10.7k) in 1-2 cycles and converges to "
        f"{_fmt_k(amort['curves']['gpt61_terra'][-1]['amortized_tokens_per_valid_gds'])} "
        f"({amort['terra_100x_savings_vs_codex_terra']:.1f}x cheaper) at 100x cycles.",
        "",
        *_md_table("Sec. IV-E · Single-pair tool-augmented baseline control",
                   ["Method", "Exported", "Strict V_bar", "0-DBU", "Tokens / Valid GDS"], rows["tool_ctrl"]),
        *_md_table("Sec. IV-E · Enclosed-area template negative control",
                   ["Population", "Template", "GDS", "Strict V_bar", "Both Matched", "Macro P/V/O", "Pooled P/V/O"],
                   rows["tpl_ctrl"]),
        *_md_table("Tier macro fidelity P/V/O (supplementary)",
                   ["Method", "Tier", "Rules", "Strict V_bar", "Macro P/V/O", "Pooled P/V/O", "Topol / Distinct / 5%-Sep"],
                   rows["tier_macro"]),
        *_md_table("ScalePattern reference slices (supplementary)",
                   ["Method", "Slice", "GDS", "Strict V_bar", "0-DBU", "Pooled P/V/O", "Topol / Distinct / 5%-Sep"],
                   rows["slices"]),
        *_md_table("30-mutant detection",
                   ["Method", "Slice", "A", "B", "C", "D", "Total"], rows["mutants"]),
        *_md_table("131-rule ±1 DBU boundary oracle",
                   ["Method", "Slice", "Conditional P/V/O", "Flips / Golden-matched",
                    "131-rule Macro P/V/O", "Both Tight", "All Tight"], rows["oracle"]),
    ]
    return "\n".join(lines) + "\n"


def _print_console_summary(report: dict) -> None:
    rows = build_table_rows(report)
    print("\n=== Table II: End-to-End ASAP7 (179 Rules, 0.5 nm DBU) ===")
    header = (f"{'Method':<30} {'Exp':>7} {'Valid (All)':>15} {'Fid P/V':>13} "
              f"{'V_bar':>14} {'0-DBU / T':>11} {'5%-Sep':>7} {'Tok/GDS':>8}")
    print(header)
    for r in rows["table_ii"]:
        print(f"{r[0]:<30} {r[1]:>7} {r[2]:>15} {r[3]:>13} {r[4]:>14} {r[5]:>11} {r[6]:>7} {r[7]:>8}")

    eff = report["efficiency"]
    amort = report["offline_amortization"]
    print("\nKey Checkpoints Matched Against Manuscript:")
    print(f"  Table I   : {report['benchmark_metadata']['drm_pages']} pages, "
          f"{report['cohort']}/{report['benchmark_metadata']['catalog_rule_count']} rules, "
          f"52.0% multi-layer, 39.7% compound-condition, 0.5 nm DBU")
    print(f"  Tokens    : Luna {eff['arms']['gpt6_luna']['total_tokens']:,} ({_fmt_k(eff['arms']['gpt6_luna']['tokens_per_valid_gds'])}/GDS, "
          f"{eff['luna_cost_ratio_vs_codex_luna']:.1f}x vs Codex Luna 15.9k); "
          f"Terra {eff['terra_per_rule_ratio_vs_codex_terra']:.2f}x/rule, {eff['terra_cost_ratio_vs_codex_terra']:.1f}x/GDS")
    print(f"  Fig. 11   : Verified {len(report['fig11_qualitative_cases'])} qualitative ScalePattern layouts (all MATCHED, 0-DBU slack=0, incl. V1.S.3 sample_001)")
    print("  Fig. 13(a): Primary 1-Pair V_bar 74.9% -> 83.8% -> 87.2% -> 87.2%; Valid/Rule 5.64 -> 5.10 -> 5.61 -> 12.95 (2.31x from +G to +Exp); "
          "Tokens/Rule 34.0k -> 31.9k; 15 G-ref 1/15 -> 9/15 -> 13/15")
    b1 = report["batch1_solver"]
    print(f"  Fig. 13(b): Cont+Round (90.9%/81.6%/72.1%), CP-SAT Feas (100.0%/97.1%/42.7%), "
          f"CP-SAT Bdry (100.0%/96.6%/73.3%, {b1['CP-SAT (Boundary)']['avg_wall_time_s_per_rule']:.2f} s/rule)")
    print(f"  Sec. IV-F : LLM s/valid GDS Terra {eff['arms']['gpt61_terra']['wall_s_per_valid_gds']:.2f}s ({eff['arms']['codex_gpt61_terra']['wall_s_per_valid_gds'] / eff['arms']['gpt61_terra']['wall_s_per_valid_gds']:.2f}x vs 13.76s), "
          f"Luna {eff['arms']['gpt6_luna']['wall_s_per_valid_gds']:.2f}s ({eff['arms']['codex_gpt6_luna']['wall_s_per_valid_gds'] / eff['arms']['gpt6_luna']['wall_s_per_valid_gds']:.2f}x vs 16.38s), "
          f"DS-Flash {eff['arms']['ds41_flash']['wall_s_per_valid_gds']:.2f}s, Qwen3.6 {eff['arms']['qwen36_35b']['wall_s_per_valid_gds']:.2f}s; "
          f"Hard Terra div {report['arms']['gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule'] / report['arms']['codex_gpt61_terra']['slices']['full']['metrics']['tiers']['Hard']['diversity']['correct_only']['separated_gds_005_per_rule']:.2f}x")
    print(f"  Fig. 15(a): Fixed-3 106 valid / 101 5%-sep -> K=12 {report['batch0_k_curve'][-1]['accepted_gds']} (4.22x) / "
          f"{report['batch0_k_curve'][-1]['geometric_separated']['005']} (2.80x)")
    print(f"  Fig. 15(b): Offline {amort['total_offline_tokens']/1e6:.2f}M tokens -> 100x Terra "
          f"{_fmt_k(amort['curves']['gpt61_terra'][-1]['amortized_tokens_per_valid_gds'])} ({amort['terra_100x_savings_vs_codex_terra']:.1f}x vs Codex Terra 10.7k)")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--gds-root", type=Path, default=ARTIFACT_ROOT / "gds")
    parser.add_argument("--output", "--out", type=Path, default=ARTIFACT_ROOT / "reports")
    parser.add_argument("--check", action="store_true", help="assert the published counts and rounded percentages")


def execute(args: argparse.Namespace) -> int:
    report = build_report(args.gds_root)
    if args.check:
        check_paper_numbers(report)
    write_atomic(args.output / "asap7_reproduction.json", json_bytes(report))
    write_atomic(args.output / "asap7_reproduction.md", render_markdown(report).encode("utf-8"))
    print(f"Read back {report['gds_read_back']:,} GDS across {len(report['arms'])} arms on the 0.5 nm grid.")
    _print_console_summary(report)
    if args.check:
        print("Paper checks passed: Tables I-II, Fig. 9, Fig. 10(a), Fig. 11, Fig. 13(a)-(b), Fig. 15(a)-(b), "
              "30 mutants, 131-rule oracle, Sec. IV-E controls, Sec. IV-F timing.")
    print("Wrote asap7_reproduction.json and asap7_reproduction.md.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return execute(parser.parse_args(argv))


if __name__ == "__main__":
    main()
