#!/usr/bin/env bash
# Build the local Python distribution artifacts: sdist + py3-none-any wheel
# (AVUI-PY-027; B06-Y3). Pure-local evidence: no upload, no publish, no CI.
#
# Outputs land in python/dist/ (git-ignored build output):
#   avui-<version>.tar.gz        — the sdist
#   avui-<version>-py3-none-any.whl — the pure-Python wheel
#
# The committed SBOM (python/avui/avui.spdx.json, AVUI-SEC-020) is regenerated
# first so every build ships the SBOM projected from the current dependency
# registry; the regeneration is deterministic, so an unchanged registry and
# pyproject produce byte-identical artifacts and a no-op diff.
#
# With --refresh-lock, the pinned resolution wheels under python/.lockfiles/
# are re-fetched from the configured index first (the only network step, and
# an explicitly requested one), proving the recorded lock resolution is still
# red-reproducible; the lock manifest python/lock.toml records the strategy.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--refresh-lock" ]]; then
    mkdir -p python/.lockfiles
    rm -f python/.lockfiles/*.whl
    python3 -m pip download \
        --only-binary :all: \
        --python-version 311 --implementation cp --abi cp311 \
        --dest python/.lockfiles \
        "jsonschema>=4.20" "PyYAML>=6.0" "unicodedataplus==15.1.0" \
        >/dev/null
    echo "lock wheels refreshed into python/.lockfiles/"
fi

# The SBOM rides inside the distribution; regenerate deterministically.
python3 scripts/dependency_registry.py sbom --artifact python \
    --output python/avui/avui.spdx.json

rm -rf python/build python/dist
python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir python/dist ./python
python3 - <<'PY'
import pathlib
wheels = sorted(pathlib.Path("python/dist").glob("avui-*.whl"))
assert wheels, "no wheel built"
wheel = wheels[-1]
assert wheel.name.endswith("-py3-none-any.whl"), (
    f"wheel is not pure-Python py3-none-any: {wheel.name}"
)
print(f"built: {wheel.name}")
PY

# Build the sdist through the PEP 517 sdist hook in a scratch copy so the
# tree stays clean (`pip wheel` cannot emit sdists).
python3 - <<'PY'
import os
import pathlib
import shutil
import sys
import tempfile
from importlib import import_module

sys.path.insert(0, str(pathlib.Path("python").resolve()))
repo_root = pathlib.Path.cwd()
scratch_root = pathlib.Path(tempfile.mkdtemp(prefix="avui-sdist-"))
scratch = scratch_root / "python"
shutil.copytree(
    "python",
    scratch,
    ignore=shutil.ignore_patterns(
        ".venv", ".lockfiles", "build", "dist", "__pycache__",
        ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.egg-info",
    ),
)
os.chdir(scratch)
build = import_module("setuptools.build_meta")
build.build_sdist(str(scratch_root / "out"))
produced = sorted((scratch_root / "out").glob("avui-*.tar.gz"))
assert produced, "no sdist produced"
target = repo_root / "python" / "dist" / produced[0].name
target.parent.mkdir(parents=True, exist_ok=True)
shutil.move(str(produced[0]), target)
shutil.rmtree(scratch_root)
print(f"built: {target.name}")
PY

ls -1 python/dist
