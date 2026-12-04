"""Strict, engine-specific Calibre evidence parsing (no remote execution)."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
import re
from typing import Iterable


class CalibreEvidenceError(ValueError):
    """A terminal cell cannot supply trustworthy Calibre counts."""


SUMMARY_ROW = re.compile(
    r"^RULECHECK\s+(\S+)\s+\.+\s+"
    r"TOTAL Result Count = (\d+)\s+\((\d+)\)\s*$"
)
STATUS_FIELDS = ("cell", "start_utc", "end_utc", "exit_code", "completed",
                 "rulechecks", "results", "artifacts_complete")


def parse_summary(path: Path, expected_checks: Iterable[str], *, allow_not_executed: bool = False) -> dict[str, int]:
    """Read global rows only, not repeated indented per-cell statistics."""
    expected = set(expected_checks)
    if not expected:
        raise CalibreEvidenceError("expected emitted-check inventory is empty")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise CalibreEvidenceError(f"unreadable Calibre summary: {path.name}") from exc
    counts = {}
    nonexecuted = set()
    if "--- RULECHECK RESULTS STATISTICS" not in text:
        raise CalibreEvidenceError("missing global rulecheck statistics section")
    for line in text.splitlines():
        if not line.startswith("RULECHECK"):
            continue
        skipped = re.fullmatch(r"RULECHECK\s+(\S+)\s+\.+\s+NOT EXECUTED\s*", line)
        if skipped and allow_not_executed:
            check = skipped[1]
            if check in expected or check in nonexecuted or check in counts:
                raise CalibreEvidenceError("selected, duplicated or conflicting NOT EXECUTED check: " + check)
            nonexecuted.add(check)
            continue
        match = SUMMARY_ROW.fullmatch(line)
        if match is None:
            raise CalibreEvidenceError(f"invalid global rulecheck count row: {line[:160]}")
        check, count, _original = match.groups()
        if check in counts or check in nonexecuted:
            raise CalibreEvidenceError(f"duplicate global rulecheck: {check}")
        counts[check] = int(count)
    if set(counts) != expected:
        raise CalibreEvidenceError(
            f"emitted inventory mismatch: missing={sorted(expected - set(counts))}, "
            f"unexpected={sorted(set(counts) - expected)}"
        )
    return dict(sorted(counts.items()))


def parse_status(path: Path, expected_cells: Iterable[str]) -> dict[str, dict]:
    expected = set(expected_cells)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise CalibreEvidenceError("missing or unreadable remote status ledger") from exc
    reader = csv.DictReader(lines, delimiter="\t")
    if tuple(reader.fieldnames or ()) != STATUS_FIELDS:
        raise CalibreEvidenceError("remote status ledger header mismatch")
    result = {}
    for row in reader:
        name = row["cell"]
        if name not in expected or name in result or None in row or None in row.values():
            raise CalibreEvidenceError("unknown, duplicated, or malformed remote status row")
        for field in ("exit_code", "rulechecks", "results"):
            if not re.fullmatch(r"\d+", row[field]):
                raise CalibreEvidenceError(f"invalid status {field} for {name}")
            row[field] = int(row[field])
        if row["completed"] not in {"yes", "no"} or row["artifacts_complete"] not in {"yes", "no"}:
            raise CalibreEvidenceError(f"invalid terminal flags for {name}")
        try:
            start = datetime.fromisoformat(row["start_utc"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(row["end_utc"].replace("Z", "+00:00"))
            elapsed = (end - start).total_seconds()
        except (TypeError, ValueError) as exc:
            raise CalibreEvidenceError(f"invalid status times for {name}") from exc
        if elapsed < 0 or start.tzinfo is None or end.tzinfo is None:
            raise CalibreEvidenceError(f"invalid status time range for {name}")
        result[name] = {**row, "elapsed_sec": elapsed}
    return result


def successful_cell_counts(cell_root: Path, top_cell: str, status: dict,
                           expected_checks: Iterable[str], *, allow_not_executed: bool = False,
                           expected_version: str | None = None) -> dict[str, int]:
    if status["exit_code"] != 0 or status["completed"] != "yes" or status["artifacts_complete"] != "yes":
        raise CalibreEvidenceError("Calibre cell has a terminal engine/artifact failure")
    for relative in ("run.drc", "drc.log", f"{top_cell}.OUT", f"{top_cell}.SUM"):
        path = cell_root / relative
        if not path.is_file() or path.is_symlink():
            raise CalibreEvidenceError(f"missing or linked cell artifact: {relative}")
    log = (cell_root / "drc.log").read_text(encoding="utf-8")
    if "CALIBRE::DRC-H COMPLETED" not in log:
        raise CalibreEvidenceError("Calibre completion marker is missing")
    if expected_version and not re.search(r"\bCalibre\s+" + re.escape(expected_version) + r"\b", log):
        raise CalibreEvidenceError("cell engine version differs from its pinned profile")
    counts = parse_summary(cell_root / f"{top_cell}.SUM", expected_checks, allow_not_executed=allow_not_executed)
    if status["rulechecks"] != len(counts) or status["results"] != sum(counts.values()):
        raise CalibreEvidenceError("Calibre summary disagrees with terminal status counts")
    return counts


def target_polarity(counts: dict[str, int], target: str) -> str:
    if target not in counts:
        raise CalibreEvidenceError(f"emitted target is missing: {target}")
    return "violation" if counts[target] > 0 else "pass"
