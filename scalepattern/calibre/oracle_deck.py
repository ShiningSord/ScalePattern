"""Generate calibrated one-step perturbations of a supplied ASAP7 rule deck."""

from __future__ import annotations

from decimal import Decimal
import hashlib
import math
from pathlib import Path
import re
from typing import Any

from scalepattern.artifact_io import read_json, write_atomic
from scalepattern.config.registry import ASAP7_DATA, REPO_ROOT

CHECK_BLOCK_RE = re.compile(r"^[ \t]*([A-Z][A-Z0-9_.]+)[ \t]*\{[ \t]*\r?\n(.*?)^[ \t]*\}", re.M | re.S)
ASSIGNMENT_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=(?!=)\s+.+$", re.M)

DBU_UM = Decimal("0.0005")
AREA_STEP_UM2 = Decimal("0.00000025")

# Complete 4-category partition of the 179 in-scope ASAP7 rules (102 + 14 + 15 + 48 = 179)
CAT3_HYBRID_RULES: tuple[str, ...] = (
    "ACTIVE.WELL.S.4", "SRAM.ACTIVE.WELL.S.5", "GCUT.GATE.S.2",
    "LIG.GATE.S.10", "V8.S.1",
)


CAT1_MAX_GT_RULES = frozenset({"M4.W.2", "M6.W.2"})
CAT1_LENGTH_FILTER_LAST_LT = frozenset({"M4.S.4", "M4.S.5", "M6.S.4", "M6.S.5"})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rule_taxonomy():
    evidence = read_json(ASAP7_DATA / "calibre_evidence/asap7_boundary_oracle_131.json")
    return evidence["oracle_taxonomy"]["rules"]


def _euclidean_lattice_bounds(theta_um: Decimal) -> dict[str, Any]:
    """Return exact 0.5 nm integer-DBU Euclidean neighbor levels around threshold theta_um."""
    t_nm = theta_um * Decimal(1000)
    t_dbu_dec = t_nm / Decimal("0.5")
    if t_dbu_dec != int(t_dbu_dec):
        raise ValueError(f"Expected multiple of 0.5 nm, got {theta_um}")
    t_dbu = int(t_dbu_dec)
    t2 = t_dbu * t_dbu

    limit = t_dbu + 5
    diag_sums: set[int] = set()
    for x in range(1, limit + 1):
        x2 = x * x
        for y in range(x, limit + 1):
            diag_sums.add(x2 + y * y)
    below = sorted(s for s in diag_sums if s < t2)
    at_or_above = sorted(s for s in diag_sums if s >= t2)
    v2, v1 = below[-2], below[-1]
    p1, p2 = at_or_above[0], at_or_above[1]

    # Convert to um (rounded safely to midpoints in 6-decimal format)
    def d_um(s: int) -> float:
        return math.sqrt(s) * 0.0005

    tight_exact_mid = (d_um(p1) + d_um(p2)) / 2.0
    loose_exact_mid = (d_um(v2) + d_um(v1)) / 2.0
    return {
        "theta_um": str(theta_um),
        "t_dbu": t_dbu,
        "t2": t2,
        "exact_diagonal_attained": (p1 == t2),
        "viol2_dbu2": v2,
        "viol1_dbu2": v1,
        "pass1_dbu2": p1,
        "pass2_dbu2": p2,
        "tight_exact_mid_um": f"{tight_exact_mid:.6f}",
        "loose_exact_mid_um": f"{loose_exact_mid:.6f}",
        "viol1_um": f"{d_um(v1):.6f}",
        "pass1_um": f"{d_um(p1):.6f}",
    }


def _fmt_decimal(d: Decimal, min_places: int = 6) -> str:
    s = format(d.normalize(), "f")
    if "." not in s:
        s += ".0"
    whole, frac = s.split(".")
    if len(frac) < min_places:
        frac = frac.ljust(min_places, "0")
    return f"{whole}.{frac}"


def _perturb_cat1_block(rule_id: str, body: str, direction: str, *, tighter_op: str = "le") -> tuple[str, dict[str, Any]]:
    """Perturb only the primary linear threshold of a Cat 1 block."""
    lines = body.splitlines(keepends=True)
    changed_indices: list[int] = []

    if rule_id == "V2.M2.EN.1":
        new_val = Decimal("0.0055") if direction == "tighter" else Decimal("0.0045")
        val_str = f"{new_val:.4f}"
        out_lines = []
        for ln in lines:
            if "GOOD 0 0.005 OPPOSITE 0 0.005 OPPOSITE" in ln:
                out_lines.append(ln.replace("0.005", val_str))
                changed_indices.append(len(out_lines) - 1)
            elif "ENCLOSURE V2_M2_EN1_RECT M2_NOSRAM < 0.005 " in ln:
                out_lines.append(ln.replace("< 0.005", f"< {val_str}", 1))
                changed_indices.append(len(out_lines) - 1)
            else:
                out_lines.append(ln)
        if not (len(changed_indices) == 2):
            raise ValueError("unexpected ASAP7 check form or inventory")
        return "".join(out_lines), {"mechanism": f"V2.M2.EN.1 triple threshold -> {val_str}"}

    if rule_id in CAT1_MAX_GT_RULES:
        out_lines = []
        detail = None
        for ln in lines:
            stripped = ln.strip()
            if stripped and not stripped.startswith("@") and not stripped.startswith("//"):
                m = re.search(r"(>)\s+(\d+\.\d+)", ln)
                if not (m is not None):
                    raise ValueError(f"{rule_id}: unexpected line {ln}")
                orig_val = Decimal(m.group(2))
                if direction == "tighter":
                    repl = f">= {m.group(2)}" if tighter_op == "le" else f"> {_fmt_decimal(orig_val - DBU_UM, 4)}"
                else:
                    repl = f"> {_fmt_decimal(orig_val + DBU_UM, 4)}"
                out_lines.append(ln[:m.start(1)] + repl + ln[m.end(2):])
                changed_indices.append(len(out_lines) - 1)
                detail = f"max_gt {m.group(0)} -> {repl}"
            else:
                out_lines.append(ln)
        if not (len(changed_indices) == 1):
            raise ValueError("unexpected ASAP7 check form or inventory")
        return "".join(out_lines), {"mechanism": detail}

    if rule_id in CAT1_LENGTH_FILTER_LAST_LT:
        out_lines = list(lines)
        target_idx = max(
            i for i, ln in enumerate(lines)
            if ln.strip() and not ln.strip().startswith("@") and not ln.strip().startswith("//")
        )
        m = re.search(r"(<)\s+(\d+\.\d+)", out_lines[target_idx])
        if not (m is not None and out_lines[target_idx].strip().startswith("LENGTH ")):
            raise ValueError("unexpected ASAP7 check form or inventory")
        orig_val = Decimal(m.group(2))
        if direction == "tighter":
            repl = f"<= {m.group(2)}" if tighter_op == "le" else f"< {_fmt_decimal(orig_val + DBU_UM, max(6, len(m.group(2).split('.')[1])))}"
        else:
            repl = f"< {_fmt_decimal(orig_val - DBU_UM, max(6, len(m.group(2).split('.')[1])))}"
        out_lines[target_idx] = out_lines[target_idx][:m.start(1)] + repl + out_lines[target_idx][m.end(2):]
        return "".join(out_lines), {"mechanism": f"length_tail {m.group(0)} -> {repl}"}

    # All remaining Cat 1 rules: every non-comment non-assignment check line has a single '< NUMBER'
    out_lines = []
    details = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("@") or s.startswith("//") or ASSIGNMENT_RE.match(ln) or s.startswith("NOT INTERACT "):
            out_lines.append(ln)
            continue
        matches = list(re.finditer(r"(<)\s+(\d+\.\d+)", ln))
        # Note: 'ABUT < 90' has integer 90 (no decimal point!), so '< \d+\.\d+' ONLY hits micron float threshold!
        if not (len(matches) == 1):
            raise ValueError(f"{rule_id}: expected exactly 1 float '< theta' in line: {ln}")
        m = matches[0]
        orig_val = Decimal(m.group(2))
        places = max(6, len(m.group(2).split(".")[1]))
        if direction == "tighter":
            repl = f"<= {m.group(2)}" if tighter_op == "le" else f"< {_fmt_decimal(orig_val + DBU_UM, places)}"
        else:
            looser_val = orig_val - DBU_UM
            if not (looser_val > Decimal("0")):
                raise ValueError(f"{rule_id}: looser value <= 0 ({looser_val})")
            repl = f"< {_fmt_decimal(looser_val, places)}"
        out_lines.append(ln[:m.start(1)] + repl + ln[m.end(2):])
        details.append(f"{m.group(0)} -> {repl}")
        changed_indices.append(len(out_lines) - 1)
    if not (changed_indices):
        raise ValueError(f"{rule_id}: no statement changed")
    return "".join(out_lines), {"mechanism": "; ".join(details), "statements_changed": len(changed_indices)}


def _perturb_cat2_block(body: str, direction: str, *, tighter_op: str = "le") -> tuple[str, dict[str, Any]]:
    lines = body.splitlines(keepends=True)
    out_lines = []
    details = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("AREA "):
            m = re.search(r"(<)\s+(\d+\.\d+)", ln)
            if not (m is not None):
                raise ValueError("unexpected ASAP7 check form or inventory")
            orig_val = Decimal(m.group(2))
            if direction == "tighter":
                repl = f"<= {m.group(2)}" if tighter_op == "le" else f"< {_fmt_decimal(orig_val + AREA_STEP_UM2, 8)}"
            else:
                looser_val = orig_val - AREA_STEP_UM2
                if not (looser_val > Decimal("0")):
                    raise ValueError("unexpected ASAP7 check form or inventory")
                repl = f"< {_fmt_decimal(looser_val, 8)}"
            out_lines.append(ln[:m.start(1)] + repl + ln[m.end(2):])
            details.append(f"area {m.group(0)} -> {repl}")
        else:
            out_lines.append(ln)
    if not (len(details) == 1):
        raise ValueError("unexpected ASAP7 check form or inventory")
    return "".join(out_lines), {"mechanism": details[0]}


def _perturb_cat3_block(
    rule_id: str,
    body: str,
    direction: str,
    *,
    cat3_mode: str = "exact_diag_midpoint",
) -> tuple[str, dict[str, Any]]:
    """Perturb Cat 3 Euclidean / hybrid spacing rules.

    cat3_mode:
      - 'exact_diag_midpoint': for tighter, '< tight_exact_mid' (or '<= theta' when T^2 is exact diagonal);
                               for looser, '< loose_exact_mid' (catches minimal integer diagonal VIOL1).
      - 'strict_le_for_exact_t2': uses '<= theta' when T^2 is representable, else '< tight_exact_mid'.
      - 'grid_half_nm': +/- 0.0005 um (0.5 nm DBU step).
    """
    lines = body.splitlines(keepends=True)
    out_lines = []
    details = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("@") or s.startswith("//"):
            out_lines.append(ln)
            continue
        matches = list(re.finditer(r"(<)\s+(\d+\.\d+)", ln))
        if not (len(matches) == 1):
            raise ValueError(f"{rule_id}: unexpected EXTERNAL line: {ln}")
        m = matches[0]
        orig_str = m.group(2)
        orig_val = Decimal(orig_str)
        bounds = _euclidean_lattice_bounds(orig_val)
        if direction == "tighter":
            if cat3_mode == "grid_half_nm":
                repl = f"< {_fmt_decimal(orig_val + DBU_UM, 6)}"
            elif cat3_mode == "strict_le_for_exact_t2" and bounds["exact_diagonal_attained"]:
                repl = f"<= {orig_str}"
            elif cat3_mode in {"exact_diag_midpoint", "strict_le_for_exact_t2"}:
                repl = f"< {bounds['tight_exact_mid_um']}"
            else:
                raise ValueError(cat3_mode)
        else:
            if cat3_mode == "grid_half_nm":
                repl = f"< {_fmt_decimal(orig_val - DBU_UM, 6)}"
            elif cat3_mode in {"exact_diag_midpoint", "strict_le_for_exact_t2"}:
                repl = f"< {bounds['loose_exact_mid_um']}"
            else:
                raise ValueError(cat3_mode)
        out_lines.append(ln[:m.start(1)] + repl + ln[m.end(2):])
        details.append({"before": m.group(0), "after": repl, **bounds})
    if not (len(details) == 1):
        raise ValueError("unexpected ASAP7 check form or inventory")
    return "".join(out_lines), {"mechanism": f"{details[0]['before']} -> {details[0]['after']}", "lattice": details[0]}


def verify_deck_isolation(golden_text: str, perturbed_text: str, modified_rules: set[str]) -> dict[str, Any]:
    """Prove exact 1-to-1 block containment and zero cross-block contamination."""
    g_matches = list(CHECK_BLOCK_RE.finditer(golden_text))
    p_matches = list(CHECK_BLOCK_RE.finditer(perturbed_text))
    g_names = [m[1] for m in g_matches]
    p_names = [m[1] for m in p_matches]
    if not g_names or g_names != p_names:
        raise ValueError("check inventory or ordering changed")
    if not (len(g_matches) == len(set(g_names))):
        raise ValueError("Duplicate check block name")

    # Reconstruct segments outside all check blocks and assert 100% byte equality
    def outside_segments(text: str, matches: list[re.Match[str]]) -> list[str]:
        segs = []
        cursor = 0
        for m in matches:
            segs.append(text[cursor:m.start(2)])
            cursor = m.end(2)
        segs.append(text[cursor:])
        return segs

    if outside_segments(golden_text, g_matches) != outside_segments(perturbed_text, p_matches):
        raise ValueError("Bytes outside check-block bodies changed!")

    g_bodies = {m[1]: m[2] for m in g_matches}
    p_bodies = {m[1]: m[2] for m in p_matches}
    actually_changed = {k for k in g_names if g_bodies[k] != p_bodies[k]}
    if actually_changed != modified_rules:
        raise ValueError(
            f"Changed block set mismatch: missing={sorted(modified_rules - actually_changed)}, "
            f"extra={sorted(actually_changed - modified_rules)}"
        )

    # Verify assignments inside every modified block were untouched and local symbols never leak
    for rid in sorted(actually_changed):
        gb = {m[1]: m[0].strip() for m in ASSIGNMENT_RE.finditer(g_bodies[rid])}
        pb = {m[1]: m[0].strip() for m in ASSIGNMENT_RE.finditer(p_bodies[rid])}
        if gb != pb:
            raise ValueError(f"{rid}: local assignment statement changed unexpectedly: {gb} vs {pb}")

    return {
        "total_checks": len(g_names),
        "modified_checks": len(actually_changed),
        "unmodified_checks": len(g_names) - len(actually_changed),
        "outside_bytes_identical": True,
        "local_assignments_unchanged": True,
    }


def build_perturbed_deck(
    deck: Path,
    direction: str,
    *,
    cat1_tighter_op: str = "lt_plus_step",
    cat3_mode: str = "exact_diag_midpoint",
    cat3_hybrid_looser_mode: str | None = "grid_half_nm",
) -> tuple[str, dict[str, Any]]:
    """Build either 'tighter' or 'looser' 1-step boundary deck over all 131 Cat 1-3 rules."""
    if not (direction in {"tighter", "looser"}):
        raise ValueError("unexpected ASAP7 check form or inventory")
    golden_bytes = deck.read_bytes()
    golden_text = golden_bytes.decode("utf-8")

    tax = rule_taxonomy()
    perturbable = {rid: meta for rid, meta in tax.items() if meta["perturbable"]}
    if len(perturbable) != 131:
        raise ValueError("frozen taxonomy must contain 131 perturbable rules")

    matches = list(CHECK_BLOCK_RE.finditer(golden_text))
    parts: list[str] = []
    cursor = 0
    rule_edits: dict[str, Any] = {}

    for m in matches:
        rid = m[1]
        parts.append(golden_text[cursor:m.start(2)])
        body = m[2]
        if rid in perturbable:
            cat = perturbable[rid]["category"]
            if cat == "Cat1_Linear":
                new_body, info = _perturb_cat1_block(rid, body, direction, tighter_op=cat1_tighter_op)
            elif cat == "Cat2_Area":
                new_body, info = _perturb_cat2_block(body, direction, tighter_op=cat1_tighter_op)
            elif cat == "Cat3_Euclidean":
                mode = cat3_mode
                if direction == "looser" and cat3_hybrid_looser_mode and rid in CAT3_HYBRID_RULES:
                    mode = cat3_hybrid_looser_mode
                new_body, info = _perturb_cat3_block(rid, body, direction, cat3_mode=mode)
            else:
                raise AssertionError(cat)
            rule_edits[rid] = {**perturbable[rid], **info}
            parts.append(new_body)
        else:
            parts.append(body)
        cursor = m.end(2)
    parts.append(golden_text[cursor:])
    perturbed_text = "".join(parts)

    if not rule_edits:
        raise ValueError("no eligible ASAP7 check blocks found in supplied deck")
    isolation = verify_deck_isolation(golden_text, perturbed_text, set(rule_edits))
    metadata = {
        "direction": direction,
        "golden_sha256": sha256_bytes(golden_bytes),
        "perturbed_sha256": sha256_bytes(perturbed_text.encode("utf-8")),
        "cat1_tighter_op": cat1_tighter_op,
        "cat3_mode": cat3_mode,
        "cat3_hybrid_looser_mode": cat3_hybrid_looser_mode or cat3_mode,
        "isolation": isolation,
        "edits": rule_edits,
    }
    return perturbed_text, metadata


def generate_oracle_decks(deck: Path, output: Path) -> dict:
    """Materialize both calibrated perturbations outside the release tree."""
    if output.resolve().is_relative_to(REPO_ROOT):
        raise ValueError("choose a deck output directory outside the release tree")
    variants = {}
    for direction in ("tighter", "looser"):
        path = output / f"{direction}_1step.svrf"
        if path.resolve() == deck.resolve():
            raise ValueError("oracle output would overwrite the input deck")
        text, metadata = build_perturbed_deck(deck, direction)
        variants[direction] = (path, text, metadata)
    reference = read_json(ASAP7_DATA / "calibre_evidence/asap7_boundary_oracle_131.json")["oracle_taxonomy"]
    for role, (_, _, metadata) in variants.items():
        if metadata["golden_sha256"] == reference["golden"]["deck_sha256"]:
            if metadata["perturbed_sha256"] != reference["decks"][role]["sha256"]:
                raise ValueError(f"{role}: perturbation differs from the calibrated release")
    for path, text, _ in variants.values():
        write_atomic(path, text.encode("utf-8"))
    return {role: {"path": path, **meta} for role, (path, _, meta) in variants.items()}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deck", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    for role, item in generate_oracle_decks(args.deck, args.output).items():
        print(f"{role}: {item['isolation']['modified_checks']} checks, {item['perturbed_sha256']}")


if __name__ == "__main__":
    main()
