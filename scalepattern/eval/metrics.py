"""Golden polarity fidelity, boundary slack, and per-rule geometric diversity."""
from __future__ import annotations

from collections import defaultdict
import math
import statistics
from typing import Any

from scalepattern.gds.admission import separated_count

TIERS = ("Simple", "Medium", "Hard")
LABELS = ("pass", "violation", "overall")


def rate(n, d):
    return {"numerator": n, "denominator": d, "percent": 100 * n / d if d else None}


def boundary_slacks(constraints):
    values = {}
    for constraint in constraints:
        unit, slack = constraint["units_dbu"], constraint["slack_dbu"]
        if unit not in {"DBU", "DBU^2"} or type(slack) is not int or slack < 0:
            raise ValueError("expected nonnegative exact slack in DBU or DBU^2")
        values[unit] = max(values.get(unit, 0), slack)
    return values


def _diversity_block(by_rule: dict[str, list[dict[str, Any]]], rule_ids: list[str], *, correct_only: bool) -> dict[str, Any]:
    n_rules = len(rule_ids)
    total_topo = total_distinct = total_sep005 = 0
    rules_with_any = 0
    rules_multi_topo = 0
    rules_multi_distinct = 0
    for rid in rule_ids:
        rows = by_rule[rid]
        if correct_only:
            rows = [r for r in rows if r["calibre_status"] == "MATCHED"]
        if rows:
            rules_with_any += 1
        by_topology: dict[str, dict[str, tuple[int, ...]]] = defaultdict(dict)
        for row in sorted(rows, key=lambda r: r["gds"]):
            by_topology[row["topology_signature"]][row["gds_signature"]] = tuple(row["gds_gaps"])
        u_topo = len(by_topology)
        d_gds = sum(len(d) for d in by_topology.values())
        s_gds = sum(separated_count(list(d.values()), 0.05) for d in by_topology.values())
        total_topo += u_topo
        total_distinct += d_gds
        total_sep005 += s_gds
        if u_topo > 1:
            rules_multi_topo += 1
        if d_gds > 1:
            rules_multi_distinct += 1
    return {
        "rule_denominator": n_rules,
        "rules_with_layouts": rules_with_any,
        "rules_with_multiple_topologies": rules_multi_topo,
        "rules_with_multiple_distinct_gds": rules_multi_distinct,
        "unique_topologies_total": total_topo,
        "distinct_gds_total": total_distinct,
        "separated_gds_005_total": total_sep005,
        "unique_topologies_per_rule": total_topo / n_rules if n_rules else 0.0,
        "distinct_gds_per_rule": total_distinct / n_rules if n_rules else 0.0,
        "separated_gds_005_per_rule": total_sep005 / n_rules if n_rules else 0.0,
    }


def _zero_dbu_block(by_rule: dict[str, list[dict[str, Any]]], rule_ids: list[str], total_exported: int) -> dict[str, Any]:
    n_rules = len(rule_ids)
    measured_total = 0
    zero_total = 0
    measured_corr = 0
    zero_corr = 0
    rules_with_evidence = 0
    rule_zero_rates: list[float] = []
    unit_values: dict[str, list[int]] = {"DBU": [], "DBU^2": []}

    for rid in rule_ids:
        measured_r = 0
        zero_r = 0
        for row in by_rule[rid]:
            constraints = row.get("boundary_constraints") or []
            if not constraints:
                continue
            slacks = boundary_slacks(constraints)
            measured_r += 1
            is_zero = all(v == 0 for v in slacks.values())
            if is_zero:
                zero_r += 1
            if row.get("calibre_status") == "MATCHED":
                measured_corr += 1
                if is_zero:
                    zero_corr += 1
            for unit, val in slacks.items():
                unit_values[unit].append(val)
        if measured_r > 0:
            rules_with_evidence += 1
            measured_total += measured_r
            zero_total += zero_r
            rule_zero_rates.append(zero_r / measured_r)
        else:
            rule_zero_rates.append(0.0)

    if measured_total == 0:
        return {
            "has_boundary_evidence": False,
            "evidence_only": None,
            "correct_only_evidence_only": None,
            "all_exported": None,
            "rule_macro": None,
            "evidence_coverage": rate(0, total_exported),
            "rules_with_evidence": 0,
            "DBU": {"layouts": 0, "max_slack": None, "mean_max_slack": None, "median_max_slack": None},
            "DBU^2": {"layouts": 0, "max_slack": None, "mean_max_slack": None, "median_max_slack": None},
        }

    return {
        "has_boundary_evidence": True,
        "evidence_only": rate(zero_total, measured_total),
        "correct_only_evidence_only": rate(zero_corr, measured_corr) if measured_corr > 0 else None,
        "all_exported": rate(zero_total, total_exported),
        "rule_macro": rate(math.fsum(rule_zero_rates), n_rules),
        "evidence_coverage": rate(measured_total, total_exported),
        "rules_with_evidence": rules_with_evidence,
        "DBU": {
            "layouts": len(unit_values["DBU"]),
            "max_slack": max(unit_values["DBU"], default=None),
            "mean_max_slack": statistics.mean(unit_values["DBU"]) if unit_values["DBU"] else None,
            "median_max_slack": statistics.median(unit_values["DBU"]) if unit_values["DBU"] else None,
        },
        "DBU^2": {
            "layouts": len(unit_values["DBU^2"]),
            "max_slack": max(unit_values["DBU^2"], default=None),
            "mean_max_slack": statistics.mean(unit_values["DBU^2"]) if unit_values["DBU^2"] else None,
            "median_max_slack": statistics.median(unit_values["DBU^2"]) if unit_values["DBU^2"] else None,
        },
    }


def _strict_vr_count(by_rule: dict[str, list[dict[str, Any]]], rule_ids: list[str]) -> tuple[int, int]:
    """Return (strict_rule_pass_vr_count, all_exported_matched_nonempty_count).

    Strict V_r = 1 iff rule r has >=1 intended PASS, >=1 intended VIOLATION,
    and every exported layout in the evaluated slice matches signoff DRC (F_r = 1.0).
    """
    strict_vr = 0
    all_matched = 0
    for rid in rule_ids:
        rows = by_rule[rid]
        if not rows:
            continue
        if all(r["calibre_status"] == "MATCHED" for r in rows):
            all_matched += 1
            if {r["expected_label"] for r in rows} == {"pass", "violation"}:
                strict_vr += 1
    return strict_vr, all_matched


def _group_records_by_rule(records: list[dict[str, Any]], rule_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    rule_set = set(rule_ids)
    by_rule: dict[str, list[dict[str, Any]]] = {rid: [] for rid in rule_ids}
    for row in records:
        if row["rule_id"] in rule_set:
            by_rule[row["rule_id"]].append(row)
    return by_rule


def compute_layout_metrics(
    records: list[dict[str, Any]],
    rule_ids: list[str],
    *,
    tier_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute unified coverage, dual fidelity, strict V_r, triple 0-DBU, and dual diversity metrics.

    Expects each record to have:
      rule_id, gds, expected_label ('pass'|'violation'), calibre_status ('MATCHED'|'POLARITY_MISMATCH'|...),
      boundary_constraints (list), topology_signature, gds_signature, gds_gaps.
    """
    by_rule = _group_records_by_rule(records, rule_ids)

    n_rules = len(rule_ids)
    scoped_records = [row for rid in rule_ids for row in by_rule[rid]]
    exported_rules = sum(bool(by_rule[rid]) for rid in rule_ids)
    both_exported = sum(
        {r["expected_label"] for r in by_rule[rid]} == {"pass", "violation"}
        for rid in rule_ids
    )
    both_matched = sum(
        {r["expected_label"] for r in by_rule[rid] if r["calibre_status"] == "MATCHED"} == {"pass", "violation"}
        for rid in rule_ids
    )
    strict_vr, all_matched_nonempty = _strict_vr_count(by_rule, rule_ids)
    rules_pass_matched = sum(
        any(r["expected_label"] == "pass" and r["calibre_status"] == "MATCHED" for r in by_rule[rid])
        for rid in rule_ids
    )
    rules_viol_matched = sum(
        any(r["expected_label"] == "violation" and r["calibre_status"] == "MATCHED" for r in by_rule[rid])
        for rid in rule_ids
    )
    calibre_errors = sum(r["calibre_status"] == "CALIBRE_ERROR" for r in scoped_records)
    uncheckable_gds = sum(r["calibre_status"] == "UNCHECKABLE" for r in scoped_records)
    verified_gds = sum(r["calibre_status"] in {"MATCHED", "POLARITY_MISMATCH"} for r in scoped_records)
    correct_gds = sum(r["calibre_status"] == "MATCHED" for r in scoped_records)

    pooled = {}
    macro = {}
    for label in LABELS:
        p_num = p_den = 0
        macro_sum = 0.0
        for rid in rule_ids:
            sub = [r for r in by_rule[rid] if label == "overall" or r["expected_label"] == label]
            m = sum(r["calibre_status"] == "MATCHED" for r in sub)
            d = len(sub)
            p_num += m
            p_den += d
            if d > 0:
                macro_sum += m / d
        pooled[label] = rate(p_num, p_den)
        macro[label] = rate(macro_sum, n_rules)

    out: dict[str, Any] = {
        "rules": n_rules,
        "exported_rules": rate(exported_rules, n_rules),
        "both_polarities_exported_rules": rate(both_exported, n_rules),
        "both_matched_rules": rate(both_matched, n_rules),
        "strict_rule_pass_vr": rate(strict_vr, n_rules),
        "all_exported_matched_nonempty": rate(all_matched_nonempty, n_rules),
        "rules_with_correct_pass": rules_pass_matched,
        "rules_with_correct_violation": rules_viol_matched,
        "exported_gds": len(scoped_records),
        "exported_gds_by_label": {
            "pass": sum(r["expected_label"] == "pass" for r in scoped_records),
            "violation": sum(r["expected_label"] == "violation" for r in scoped_records),
        },
        "verified_gds": verified_gds,
        "correct_gds": correct_gds,
        "calibre_errors": calibre_errors,
        "uncheckable_gds": uncheckable_gds,
        "fidelity": {
            "gds_pooled": pooled,
            "rule_macro": macro,
        },
        "zero_dbu": _zero_dbu_block(by_rule, rule_ids, len(scoped_records)),
        "diversity": {
            "all_exported": _diversity_block(by_rule, rule_ids, correct_only=False),
            "correct_only": _diversity_block(by_rule, rule_ids, correct_only=True),
        },
    }

    if tier_map is not None:
        tiers_out = {}
        for tier in TIERS:
            tier_rules = [rid for rid in rule_ids if tier_map[rid] == tier]
            tier_records = [r for rid in tier_rules for r in by_rule[rid]]
            tiers_out[tier] = compute_layout_metrics(tier_records, tier_rules, tier_map=None)
        out["tiers"] = tiers_out

    return out


