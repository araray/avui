#!/usr/bin/env python3
"""Pin explicitly selected local AVUI package directories beside an application."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from avui.config._packages import _NAME, _metadata, _read
from avui.config.source import SourceLimits
from avui.plugins.semver import parse_semver


def pin(root: Path, folder: Path) -> tuple[str, dict[str, str]]:
    folder = folder.resolve(strict=True)
    relative = folder.relative_to(root)
    path = (folder / "avui.pkg.json").resolve()
    raw = _read(path, folder, 65536)
    manifest = _metadata(raw, path, "avui.pkg/v1", SourceLimits())
    name, version, entry = (manifest[k] for k in ("name", "version", "entry"))
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("invalid package name")
    parse_semver(version)
    if not isinstance(entry, str) or not entry or Path(entry).is_absolute():
        raise ValueError("manifest entry must be relative")
    data = _read((folder / entry).resolve(), folder, SourceLimits().max_bytes)
    return name, {
        "path": relative.as_posix(),
        "version": version,
        "digest": "sha256:" + sha256(raw + b"\n" + data).hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        root = args.app.resolve(strict=True).parent
        packages = {}
        for directory in args.directories:
            name, record = pin(root, directory)
            if name in packages:
                raise ValueError(f"multiple directories supplied for {name}")
            packages[name] = record
        data = (
            json.dumps(
                {"schema": "avui.lock/v1", "packages": packages},
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        lock = root / "avui.lock.json"
        if args.check:
            if lock.read_bytes() != data.encode():
                raise ValueError("selected package pins differ from avui.lock.json")
            return
        with NamedTemporaryFile(mode="wb", dir=root, delete=False) as stream:
            stream.write(data.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, lock)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
