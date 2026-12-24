#!/usr/bin/env python3
"""Restore the CSV assets from the Anihosts CSV snapshot release.

Download every asset from csv-snapshot-2026-12-24 into one directory, then run:
    python catalog-pipeline/scripts/tools/restore_csv_snapshot.py ASSET_DIR --destination .

The script validates all sizes and SHA-256 hashes before writing anything. It
refuses to overwrite existing files and rejects paths that escape destination.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path, PurePosixPath


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checked_relative_path(value: str) -> PurePosixPath:
    relative = PurePosixPath(value)
    if relative.is_absolute() or not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
        raise ValueError(f"Unsafe manifest path: {value!r}")
    if relative.parts[0].endswith(":"):
        raise ValueError(f"Unsafe manifest path: {value!r}")
    return relative


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path, help="directory containing csv-manifest.json and CSV assets")
    parser.add_argument("--destination", type=Path, default=Path.cwd(), help="matching checkout to restore into")
    args = parser.parse_args()

    asset_dir = args.assets.resolve()
    destination = args.destination.resolve()
    manifest_path = asset_dir / "csv-manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"Missing manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), list):
        raise SystemExit("Unsupported or malformed CSV manifest")

    seen_paths: set[str] = set()
    seen_assets: set[str] = set()
    entries: list[tuple[dict, Path, Path]] = []
    for item in manifest["files"]:
        relative = checked_relative_path(item["path"])
        asset_name = item["asset"]
        if Path(asset_name).name != asset_name or asset_name in ("", ".", ".."):
            raise SystemExit(f"Unsafe asset name in manifest: {asset_name!r}")
        key = relative.as_posix().casefold()
        if key in seen_paths or asset_name in seen_assets:
            raise SystemExit("Duplicate path or asset name in manifest")
        seen_paths.add(key)
        seen_assets.add(asset_name)

        asset = (asset_dir / asset_name).resolve()
        target = (destination / Path(*relative.parts)).resolve()
        if not asset.is_relative_to(asset_dir) or not target.is_relative_to(destination):
            raise SystemExit("Manifest path escaped its allowed directory")
        if not asset.is_file():
            raise SystemExit(f"Missing release asset: {asset_name}")
        if target.exists():
            raise SystemExit(f"Refusing to overwrite existing file: {target}")
        if asset.stat().st_size != item["published_bytes"]:
            raise SystemExit(f"Size mismatch: {asset_name}")
        if sha256(asset) != item["sha256"]:
            raise SystemExit(f"SHA-256 mismatch: {asset_name}")
        entries.append((item, asset, target))

    for item, asset, target in entries:
        target.parent.mkdir(parents=True, exist_ok=True)
        with asset.open("rb") as source, target.open("xb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
        note = " (credential-like text redacted in public copy)" if item.get("redacted_sensitive_text") else ""
        print(f"Restored {item['path']}{note}")

    print(f"Restored {len(entries)} CSV files into {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

