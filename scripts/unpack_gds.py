#!/usr/bin/env python3
"""Verify the archives and every GDS against the frozen Golden SHA-256 inventory."""
import argparse
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scalepattern.artifact_io import golden_evidence, read_json, sha256_file
from scalepattern.config.registry import ARTIFACT_ROOT, ASAP7_DATA


def verify_tree(folder: Path, expected: dict[str, str]) -> None:
    seen = set()
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"symbolic link in bundle output: {path.name}")
        if path.is_dir():
            continue
        name = path.relative_to(folder).as_posix()
        if name not in expected or sha256_file(path) != expected[name]:
            raise ValueError(f"unexpected GDS or SHA-256 mismatch: {name}")
        seen.add(name)
    if missing := expected.keys() - seen:
        raise ValueError(f"missing GDS: {min(missing)}")


def unpack_gds(output: Path) -> int:
    bundles = read_json(ASAP7_DATA / "gds_bundles/bundle_checksums.json")["bundles"]
    total = 0
    seen = set()
    for group, backbone, _, arm in golden_evidence():
        key = f"{group}/{backbone}"
        info = bundles[key]
        seen.add(key)
        archive = ASAP7_DATA / Path(info["archive"]).relative_to("data/asap7")
        if info["extract_subdir"] != key or sha256_file(archive) != info["archive_sha256"]:
            raise ValueError(f"{key}: archive identity or SHA-256 mismatch")
        expected = {}
        for row in arm["layouts"]:
            name = PurePosixPath(row["gds"]).relative_to(key).as_posix()
            if ".." in Path(name).parts or name in expected or not name.endswith(".gds"):
                raise ValueError(f"{key}: invalid or duplicate stream path {name}")
            expected[name] = row["source_gds_sha256"]
        if len(expected) != info["gds_count"]:
            raise ValueError(f"{key}: Golden and archive populations disagree")
        folder = output / key
        if any(p.is_symlink() for p in (output, folder.parent, folder)):
            raise ValueError(f"{key}: symbolic link in output path")
        if folder.exists():
            verify_tree(folder, expected)
        else:
            folder.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=folder.parent, prefix=".unpack-") as tmp:
                staged = Path(tmp) / "gds"
                staged.mkdir()
                with tarfile.open(archive, "r:gz") as source:
                    for item in source:
                        if not item.isfile() or item.name not in expected:
                            raise ValueError(f"{key}: unexpected archive member {item.name}")
                        path = staged / item.name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with source.extractfile(item) as inp, path.open("xb") as out:
                            shutil.copyfileobj(inp, out)
                verify_tree(staged, expected)
                try:
                    staged.rename(folder)
                except OSError:
                    if not folder.is_dir():
                        raise
                    verify_tree(folder, expected)
        print(f"{key}: {len(expected):,} GDS verified")
        total += len(expected)
    if seen != set(bundles) or len(seen) != 6 or total != 41322:
        raise ValueError("unexpected release bundle population")
    actual = sum(1 for _ in output.rglob("*.gds"))
    if actual != total:
        raise ValueError(f"GDS root contains {actual} streams, expected {total}")
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", "--gds-root", type=Path, default=ARTIFACT_ROOT / "gds")
    args = parser.parse_args()
    count = unpack_gds(args.output)
    print(f"Verified 6 archive SHA-256s and {count:,} individual GDS SHA-256s.")


if __name__ == "__main__":
    main()
