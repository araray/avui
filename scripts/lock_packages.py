#!/usr/bin/env python3
"""Pin explicitly selected local AVUI package directories beside an application."""

from __future__ import annotations

import argparse
from functools import cmp_to_key
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from avui.config._packages import _NAME, _metadata, _read, requirement, resolve_pin
from avui.config.composition import CompositionOptions, _Composer
from avui.config.source import SourceDocument, SourceLimits
from avui.plugins.semver import (
    compare_semver,
    framework_version_satisfies,
    parse_semver,
)

Pins = dict[str, dict[str, str]]
Catalog = dict[str, list[dict[str, str]]]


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


class _Trial(_Composer):
    """Try one in-memory lock using the runtime's bounded import traversal."""

    def __init__(self, app: Path, selected: Pins, catalog: Catalog) -> None:
        super().__init__(app, CompositionOptions())
        self.selected = selected
        self.catalog = catalog
        self.choices: list[Pins] = []

    def _resolve_package(
        self, declaration: dict[str, Any]
    ) -> tuple[Path, SourceDocument]:
        name, wanted = requirement(declaration)
        if name not in self.selected:
            if not self.choices:
                self.choices = [
                    {**self.selected, name: candidate}
                    for candidate in self.catalog.get(name, [])
                    if framework_version_satisfies(candidate["version"], wanted)
                ]
            raise ValueError(f"no compatible pin for {name}@{wanted}")
        return resolve_pin(
            self.root.parent, declaration, self.options.source_limits, self.selected
        )


def select(app: Path, directories: list[Path]) -> Pins:
    catalog: Catalog = {}
    # Sort by canonical path first to break ties between equal SemVer versions.
    for directory in sorted({path.resolve(strict=True) for path in directories}):
        name, record = pin(app.parent, directory)
        catalog.setdefault(name, []).append(record)
    order = cmp_to_key(compare_semver)
    for candidates in catalog.values():
        candidates.sort(key=lambda item: order(item["version"]), reverse=True)

    # Each trial extends one reachable import. A later conflicting constraint
    # or cycle discards the trial and restores the previous choice point.
    pending: list[Pins] = [{}]
    last_error = "invalid application"
    for _ in range(512):
        trial = _Trial(app, pending.pop(), catalog)
        document = trial.expand(app, (), 0)
        if document is not None and not trial.diagnostics:
            return trial.selected
        if trial.diagnostics:
            error = trial.diagnostics[0]
            at = error.location
            last_error = f"{at.file}:{at.line}:{at.column} {error.code} {error.message}"
        pending.extend(reversed(trial.choices))
        if not pending:
            raise ValueError(last_error)
    raise ValueError("package search exceeded 512 trials, narrow the candidate list")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        app = args.app.resolve(strict=True)
        root = app.parent
        packages = select(app, args.directories)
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
