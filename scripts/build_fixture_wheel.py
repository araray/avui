#!/usr/bin/env python3
"""Build a fixture-versioned avui wheel with reproducible build identity.

AGT-033 release tooling (DESIGN 20-next-extensions.md §D8, gate 1):
the committed ``python/pyproject.toml`` keeps the placeholder
``0.0.0`` on purpose — the placeholder must never promote — so every
release-gate proof runs against a *fixture* version stamped only into a
scratch build. This harness:

1. copies ``python/`` into a scratch tree (the
   ``build_python_dists.sh`` ignore list keeps caches, virtualenvs, and
   build output out);
2. rewrites the single ``[project] version = "0.0.0"`` line to the
   fixture version (``--version`` / ``AVUI_FIXTURE_VERSION``, default
   ``0.1.0``);
3. computes a deterministic content digest of the scratch tree (sorted
   relative paths + per-file SHA-256, excluding ``__pycache__`` and
   the identity artifact itself);
4. writes ``avui/agent-profile.v1.json`` — the shipped
   ``avui.agent-profile/v1`` manifest recording profile
   name/revision, the fixture distribution version, the
   ``sha256:<digest>`` build identity, and *references* into the
   existing catalogs (never a duplicated capability list);
5. builds the wheel with ``pip wheel --no-deps --no-build-isolation``
   under a fixed ``SOURCE_DATE_EPOCH`` and verifies reproducibility
   empirically: two independent builds must agree, either byte-for-byte
   or, failing that, on the unpacked content of the wheel.

Usage (run with a Python that has pip and setuptools importable, e.g. the
development virtualenv):

    python scripts/build_fixture_wheel.py [--version 0.1.0]
        [--output-dir python/dist/fixture] [--json]

Exit codes: 0 = wheel built and reproducibility held; 1 = failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON_ROOT = REPO_ROOT / "python"
DEFAULT_FIXTURE_VERSION = "0.1.0"
FIXTURE_ENV = "AVUI_FIXTURE_VERSION"
PLACEHOLDER_LINE = 'version = "0.0.0"'
IDENTITY_ARTIFACT = "avui.agent-profile.v1.json"
IDENTITY_RELATIVE = f"avui/{IDENTITY_ARTIFACT}"
SOURCE_DATE_EPOCH = "946684800"  # 2000-01-01T00:00:00Z, fixed forever

# The scratch-copytree ignore list of scripts/build_python_dists.sh.
SCRATCH_IGNORE = shutil.ignore_patterns(
    ".venv",
    ".lockfiles",
    "build",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "*.egg-info",
)

SOURCES_MAP = {
    "widgets": "avui.registry.core_widget_registrations",
    "commands": "avui.registry.builtin_command_registrations",
    "controlOperations": "avui.schemas/avui.control.operations.v1.json",
    "apiSurface": "avui/api_surface.json",
    "capabilityProfile": "avui.control.current_implementation_capability_profile",
    "extras": "avui._extras.GATES",
    "backends": "avui._agent_profile.BACKEND_AVAILABILITY",
}


def fixture_version(requested: str | None) -> str:
    """Resolve the fixture version: --version beats AVUI_FIXTURE_VERSION."""

    if requested:
        return requested
    from_env = os.environ.get(FIXTURE_ENV, "").strip()
    return from_env or DEFAULT_FIXTURE_VERSION


def _rewrite_placeholder_version(scratch: Path, version: str) -> None:
    """Stamp the fixture version into the scratch pyproject.toml."""

    pyproject = scratch / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    occurrences = text.count(PLACEHOLDER_LINE)
    if occurrences != 1:
        raise SystemExit(
            f"expected exactly one placeholder {PLACEHOLDER_LINE!r} line in "
            f"pyproject.toml, found {occurrences}"
        )
    pyproject.write_text(
        text.replace(PLACEHOLDER_LINE, f'version = "{version}"'),
        encoding="utf-8",
    )


def _profile_identity_from_source(scratch: Path) -> tuple[str, int]:
    """Read the profile name/revision the shipped code declares.

    The artifact must agree with the code it ships (avui._agent_profile
    raises on disagreement), so the builder reads the constants from the
    scratch copy instead of carrying a second truth here.
    """

    source = (scratch / "avui" / "_agent_profile.py").read_text(
        encoding="utf-8"
    )
    name_match = re.search(r'^AGENT_PROFILE_NAME = "([^"]+)"', source, re.M)
    revision_match = re.search(
        r"^AGENT_PROFILE_REVISION = (\d+)$", source, re.M
    )
    if name_match is None or revision_match is None:
        raise SystemExit(
            "could not read AGENT_PROFILE_NAME/AGENT_PROFILE_REVISION from "
            "the scratch avui/_agent_profile.py"
        )
    return name_match.group(1), int(revision_match.group(1))


def _tree_digest(scratch: Path) -> str:
    """Deterministic content digest of the scratch package tree.

    Every regular file contributes its sorted relative POSIX path and
    the SHA-256 of its bytes; compiled caches and the identity artifact
    itself are excluded (the artifact records the digest, so it cannot
    be part of it). File metadata never enters the digest.
    """

    entries: list[list[str]] = []
    for path in sorted(scratch.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(scratch).as_posix()
        if relative == IDENTITY_RELATIVE:
            continue
        if "__pycache__" in path.parts or relative.endswith(".pyc"):
            continue
        entries.append(
            [relative, hashlib.sha256(path.read_bytes()).hexdigest()]
        )
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _write_identity_artifact(
    scratch: Path,
    profile_name: str,
    profile_revision: int,
    version: str,
    build_identity: str,
) -> None:
    document = {
        "schema": "avui.agent-profile/v1",
        "profile": profile_name,
        "profileRevision": profile_revision,
        "distributionVersion": version,
        "buildIdentity": build_identity,
        "sources": SOURCES_MAP,
    }
    target = scratch / IDENTITY_RELATIVE
    target.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


def _build_wheel(scratch: Path, wheel_dir: Path) -> Path:
    """pip wheel from the scratch tree under a fixed epoch."""

    wheel_dir.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment["SOURCE_DATE_EPOCH"] = SOURCE_DATE_EPOCH
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(wheel_dir),
            str(scratch),
        ],
        cwd=str(scratch.parent),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if completed.returncode != 0:
        sys.stderr.write(completed.stdout)
        raise SystemExit("pip wheel failed for the fixture build")
    wheels = sorted(wheel_dir.glob("avui-*.whl"))
    if len(wheels) != 1:
        raise SystemExit(
            f"expected exactly one fixture wheel, found {wheels!r}"
        )
    return wheels[0]


def _wheel_content_digest(wheel: Path) -> str:
    """Digest of the unpacked wheel content (name + bytes per entry)."""

    import zipfile

    with zipfile.ZipFile(wheel) as archive:
        entries = [
            [
                name,
                hashlib.sha256(archive.read(name)).hexdigest(),
            ]
            for name in sorted(archive.namelist())
        ]
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_fixture_wheel(
    version: str, output_dir: Path
) -> dict[str, Any]:
    """Build the fixture wheel twice; return the reproducibility record.

    Each build runs in its own scratch tree, but the produced wheels are
    staged outside those trees — a scratch tree is removed as soon as its
    build finishes, and the two wheels must still exist for the
    byte/content comparison.
    """

    build_identity: str | None = None
    staging = Path(tempfile.mkdtemp(prefix="avui-fixture-out"))
    wheels: list[Path] = []
    try:
        for _attempt in (1, 2):
            scratch_root = Path(tempfile.mkdtemp(prefix="avui-fixture-"))
            scratch = scratch_root / "python"
            try:
                shutil.copytree(PYTHON_ROOT, scratch, ignore=SCRATCH_IGNORE)
                _rewrite_placeholder_version(scratch, version)
                profile_name, profile_revision = _profile_identity_from_source(
                    scratch
                )
                current_identity = _tree_digest(scratch)
                if build_identity is None:
                    build_identity = current_identity
                elif build_identity != current_identity:
                    raise SystemExit(
                        "the scratch tree digest is not stable across "
                        "builds; the fixture build is not reproducible"
                    )
                _write_identity_artifact(
                    scratch,
                    profile_name,
                    profile_revision,
                    version,
                    build_identity,
                )
                wheels.append(_build_wheel(scratch, staging / str(_attempt)))
            finally:
                shutil.rmtree(scratch_root, ignore_errors=True)

        first, second = wheels
        byte_reproducible = first.read_bytes() == second.read_bytes()
        content_first = _wheel_content_digest(first)
        content_second = _wheel_content_digest(second)
        content_reproducible = content_first == content_second
        if not content_reproducible:
            raise SystemExit(
                "two fixture builds disagree on wheel content; the fixture "
                "build is not reproducible"
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / second.name
        shutil.copyfile(second, target)
        return {
            "wheel": str(target),
            "wheelName": target.name,
            "distributionVersion": version,
            "buildIdentity": build_identity,
            "byteReproducible": byte_reproducible,
            "contentReproducible": content_reproducible,
            "contentDigest": content_first,
            "sourceDateEpoch": SOURCE_DATE_EPOCH,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--version",
        help="fixture version to stamp (default: AVUI_FIXTURE_VERSION "
        f"or {DEFAULT_FIXTURE_VERSION})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PYTHON_ROOT / "dist" / "fixture",
        help="where the fixture wheel lands (default: python/dist/fixture, "
        "git-ignored build output)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the build record as canonical JSON on stdout",
    )
    args = parser.parse_args(argv)
    version = fixture_version(args.version)
    record = build_fixture_wheel(version, args.output_dir)
    if args.json:
        print(json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2))
    else:
        print(f"fixture wheel: {record['wheel']}")
        print(f"distribution version: {record['distributionVersion']}")
        print(f"build identity: {record['buildIdentity']}")
        print(
            "reproducibility: bytes="
            f"{record['byteReproducible']} content={record['contentReproducible']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
