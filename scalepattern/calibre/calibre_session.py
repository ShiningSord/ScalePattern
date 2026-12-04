"""Stage identical, isolated Calibre shards locally or on an operator-selected SSH site."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile

import gdstk

from scalepattern.artifact_io import sha256_file
from .calibre_results import CalibreEvidenceError, parse_status, successful_cell_counts, target_polarity

WORKER = Path(__file__).with_name("calibre_worker.sh")
ROLE_CHECK = re.compile(r"[A-Za-z0-9_.-]+")
TOP_NAME = re.compile(r"[A-Za-z0-9_.$?-]+")
REMOTE_RUN = r'''
set -euo pipefail
export COPYFILE_DISABLE=1
job=$(mktemp -d)
trap 'rm -rf -- "$job"' EXIT
cd -- "$job"
tar -xf -
bash worker.sh "$job" "$1" "$2" >&2
tar -czf - cells status.tsv
'''


@dataclass(frozen=True)
class CalibreSite:
    binary: str = "calibre"
    ssh_host: str | None = None
    setup_script: str | None = None
    version: str | None = None

    def __post_init__(self):
        if self.ssh_host and not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.:-]*", self.ssh_host):
            raise ValueError("invalid SSH destination")


def stage_deck(deck: Path, ancestors=()) -> bytes:
    """Expand literal SVRF includes at their source locations for portable execution."""
    path = deck.resolve(strict=True)
    if path in ancestors:
        raise ValueError(f"recursive SVRF include in {path.name}")
    data = path.read_bytes()
    include = re.compile(rb'^[ \t]*INCLUDE[ \t]+(?:"([^"\r\n]+)"|([^\s"]+))[ \t]*(?://[^\r\n]*)?\r?$', re.I | re.M)

    def expand(match):
        child = (match[1] or match[2]).decode("utf-8")
        return stage_deck(path.parent / child, (*ancestors, path))

    return include.sub(expand, data)


def remote_run(job: Path, site: CalibreSite, names: set[str]) -> None:
    command = ["ssh", "-o", "BatchMode=yes", "--", site.ssh_host,
               shlex.join(["bash", "-c", REMOTE_RUN, "scalepattern", site.binary, site.setup_script or ""])]
    with TemporaryFile() as inputs, TemporaryFile() as outputs:
        with tarfile.open(fileobj=inputs, mode="w:gz") as archive:
            for name in ("worker.sh", "deck", "cases.tsv", "gds"):
                archive.add(job / name, arcname=name)
        inputs.seek(0)
        subprocess.run(command, stdin=inputs, stdout=outputs, check=True)
        outputs.seek(0)
        found = set()
        with tarfile.open(fileobj=outputs, mode="r:gz") as archive:
            for member in archive:
                if member.isdir():
                    continue
                if member.name not in names or member.name in found or not member.isfile():
                    raise CalibreEvidenceError(f"unexpected returned artifact {member.name}")
                found.add(member.name)
                path = job / member.name
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, path.open("xb") as dest:
                    shutil.copyfileobj(source, dest)


def run_shard(deck_bytes: bytes, cases: list[dict], root: Path, site: CalibreSite) -> list[dict]:
    with TemporaryDirectory(prefix="scalepattern-calibre-") as temp:
        job = Path(temp)
        (job / "deck").mkdir()
        (job / "deck/input.drc").write_bytes(deck_bytes)
        (job / "gds").mkdir()
        shutil.copyfile(WORKER, job / "worker.sh")
        lines, inventory = [], []
        names = {"status.tsv"}
        for i, row in enumerate(cases):
            key = f"{i:06d}"
            source = root / row["gds"]
            if sha256_file(source) != row["source_gds_sha256"]:
                raise ValueError(f"changed input GDS {row['gds']}")
            tops = gdstk.read_gds(str(source)).top_level()
            if len(tops) != 1 or not TOP_NAME.fullmatch(tops[0].name):
                raise ValueError(f"unexpected GDS top structure in {row['gds']}")
            top, check = tops[0].name, row.get("target_check", row["rule_id"])
            if row.get("top_cell", top) != top or not ROLE_CHECK.fullmatch(check):
                raise ValueError(f"invalid top cell or target check in {row['gds']}")
            shutil.copyfile(source, job / "gds" / f"{key}.gds")
            lines.append(f"{key}\t{top}\t{check}\n")
            inventory.append((key, top, check, row))
            names.update(f"cells/{key}/{name}" for name in ("run.drc", "drc.log", top+".OUT", top+".SUM"))
        (job / "cases.tsv").write_text("".join(lines), encoding="utf-8")
        if site.ssh_host:
            remote_run(job, site, names)
        else:
            subprocess.run(["bash", str(WORKER), str(job), site.binary, site.setup_script or ""], check=True)
        statuses = parse_status(job / "status.tsv", [i[0] for i in inventory])
        if len(statuses) != len(cases):
            raise CalibreEvidenceError("incomplete Calibre status ledger")
        observations = []
        for key, top, check, row in inventory:
            counts = successful_cell_counts(job / "cells" / key, top, statuses[key], [check],
                                            allow_not_executed=True, expected_version=site.version)
            observations.append({"gds": row["gds"], "rule_id": row["rule_id"], "target_check": check,
                                 "expected_label": row["expected_label"], "target_hits": counts[check],
                                 "observed_label": target_polarity(counts, check)})
        return observations


def run_deck(deck: Path, cases: list[dict], root: Path, site: CalibreSite, shard_size=100):
    contents = stage_deck(deck)
    result = []
    for start in range(0, len(cases), shard_size):
        result.extend(run_shard(contents, cases[start:start+shard_size], root, site))
    return result
