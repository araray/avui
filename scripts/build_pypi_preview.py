"""Prepare an AVUI Python release candidate from a tagged checkout, without uploading."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from io import BytesIO
from pathlib import Path

from build_fixture_wheel import (
    _profile_identity_from_source,
    _rewrite_placeholder_version,
    _tree_digest,
    _write_identity_artifact,
)

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def stage(tag: str, path: Path) -> str:
    match = re.fullmatch(r"v([1-9]\d*\.\d+\.\d+)-rc\.([1-9]\d*)", tag)
    if not match:
        raise ValueError("Expected an AVUI preview tag, for example v1.0.0-rc.1")
    version = f"{match[1]}rc{match[2]}"
    ref = f"refs/tags/{tag}"
    archive = git(
        "archive", ref, "python/avui", "python/LICENSE", "python/pyproject.toml"
    )
    with tarfile.open(fileobj=BytesIO(archive)) as src:
        for member in src:
            if member.isfile():
                dest = path / Path(member.name).relative_to("python")
                dest.parent.mkdir(parents=True, exist_ok=True)
                reader = src.extractfile(member)
                assert reader is not None
                dest.write_bytes(reader.read())

    _rewrite_placeholder_version(path, version)
    metadata = path / "pyproject.toml"
    text = metadata.read_text(encoding="utf-8")
    text = text.replace("setuptools>=68", "setuptools>=77.0.3")
    text = text.replace(
        'license = {file = "LICENSE"}',
        'license = "MIT"\nlicense-files = ["LICENSE"]\nreadme = "README.md"',
    )
    project = tomllib.loads(text)["project"]
    if (project["name"], project["version"], project["license"], project["readme"]) != (
        "avui",
        version,
        "MIT",
        "README.md",
    ):
        raise ValueError("Unexpected package metadata")
    metadata.write_text(text, encoding="utf-8")
    readme = (ROOT / "scripts" / "pypi-preview.md").read_text(encoding="utf-8")
    (path / "README.md").write_text(
        readme.replace("@VERSION@", version).replace("@TAG@", tag), encoding="utf-8"
    )

    for name in ("api_surface.json", "avui.spdx.json"):
        file = path / "avui" / name
        data = json.loads(file.read_text(encoding="utf-8"))
        if name == "api_surface.json":
            data["version"] = version
        else:
            data["name"] = f"avui-{version}"
            data["documentNamespace"] = f"https://spdx.org/spdxdocs/avui/{version}"
            (primary,) = (p for p in data["packages"] if p["name"] == "avui")
            primary["versionInfo"] = version
            primary["comment"] = f"AVUI Python distribution from {tag}."
        file.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    _write_identity_artifact(
        path, *_profile_identity_from_source(path), version, _tree_digest(path)
    )
    return git("log", "-1", "--format=%ct", ref).decode().strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("Choose an empty output directory")
    with tempfile.TemporaryDirectory() as scratch:
        epoch = stage(args.tag, Path(scratch))
        subprocess.run(
            [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(output)],
            cwd=scratch,
            env={**os.environ, "SOURCE_DATE_EPOCH": epoch},
            check=True,
        )
    subprocess.run(
        [sys.executable, "-m", "twine", "check", "--strict", *sorted(output.iterdir())],
        check=True,
    )


if __name__ == "__main__":
    main()
