"""Measure a one-step polarity flip for each eligible Golden-matched stream."""
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .calibre_session import run_deck, stage_deck
from .oracle_deck import generate_oracle_decks, rule_taxonomy
from scalepattern.eval.metrics import LABELS, rate


def evaluate_boundary(deck, cases, golden, root, site):
    taxonomy = rule_taxonomy()
    eligible = {rid for rid, row in taxonomy.items() if row["perturbable"]}
    observations = {row["gds"]: row for row in golden}
    results = []
    with TemporaryDirectory(prefix="scalepattern-oracle-") as temp:
        folder = Path(temp)
        source = folder / "golden.drc"
        source.write_bytes(stage_deck(deck))
        variants = generate_oracle_decks(source, folder)
        for role, label in (("tighter", "pass"), ("looser", "violation")):
            selected = [r for r in cases if r["rule_id"] in eligible and r["expected_label"] == label
                        and observations[r["gds"]]["observed_label"] == label]
            missing = {r["rule_id"] for r in selected} - variants[role]["edits"].keys()
            if missing:
                raise ValueError(f"supplied deck lacks eligible checks {sorted(missing)}")
            rows = run_deck(variants[role]["path"], selected, root, site)
            results.extend({**r, "deck_role": role, "boundary_tight": r["observed_label"] != label} for r in rows)
    return {"decks": {role: v["perturbed_sha256"] for role, v in variants.items()},
            **boundary_rates(cases, results, eligible), "layouts": results}


def boundary_rates(cases, results, eligible):
    """Score flips among matched streams and over the complete rule denominator."""
    conditional, macro = {}, {}
    by_rule = defaultdict(list)
    flips = {row["gds"] for row in results if row["boundary_tight"]}
    for row in cases:
        if row["rule_id"] in eligible:
            by_rule[row["rule_id"]].append(row)
    for label in LABELS:
        subset = [r for r in results if label == "overall" or r["expected_label"] == label]
        conditional[label] = rate(sum(r["boundary_tight"] for r in subset), len(subset))
        total = 0.0
        for rid in eligible:
            scoped = [r for r in by_rule[rid] if label == "overall" or r["expected_label"] == label]
            if scoped:
                total += sum(r["gds"] in flips for r in scoped) / len(scoped)
        macro[label] = rate(total, len(eligible))
    both = sum({r["expected_label"] for r in group if r["gds"] in flips} == {"pass", "violation"}
               for group in by_rule.values())
    strict = sum({r["expected_label"] for r in group} == {"pass", "violation"}
                 and all(r["gds"] in flips for r in group) for group in by_rule.values())
    return {"eligible_rules": len(eligible), "verified": len(results),
            "conditional_golden_matched": conditional, "rule_macro_131": macro,
            "both_sides_tight_131": rate(both, len(eligible)), "strict_all_tight_131": rate(strict, len(eligible))}


def compare_bundled_oracle(cases, result, *, whole_arms):
    """Compare whole-arm live flip counts with the frozen 131-rule experiment."""
    from scalepattern.artifact_io import read_json
    from scalepattern.config.registry import ASAP7_DATA

    oracle = read_json(ASAP7_DATA / "calibre_evidence/asap7_boundary_oracle_131.json")
    eligible = {rid for rid, v in oracle["oracle_taxonomy"]["rules"].items() if v["perturbable"]}
    calibrated = result["decks"] == oracle["k10_coverage"]["oracle_deck_sha256"]
    direct = {"codex_gpt61_terra": "wave_b3_terra_direct_multi10", "codex_gpt6_luna": "wave_a1_clean_multi10"}
    arms, outcomes = defaultdict(list), defaultdict(list)
    for row in cases:
        arms[row["gds"].split("/")[1]].append(row)
    for row in result["layouts"]:
        outcomes[row["gds"].split("/")[1]].append(row)
    result["arms"] = {}
    differences = []
    for name, group in arms.items():
        live = boundary_rates(group, outcomes[name], eligible)
        result["arms"][name] = live
        if whole_arms and calibrated:
            if name in direct:
                expected = oracle["historical_oracle_20261127"]["arms"][direct[name]]
            else:
                expected = oracle["k10_coverage"]["by_arm"][name]["full"]["scores"]
            for key in ("conditional_golden_matched", "both_sides_tight_131", "strict_all_tight_131"):
                if live[key] != expected[key]:
                    differences.append(f"{name}/{key}")
    result["compared_to_frozen_arms"] = whole_arms and calibrated
    result["frozen_differences"] = differences
    return differences
