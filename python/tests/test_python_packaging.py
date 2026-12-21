"""B06-Y3 packaging contract: extras, lock metadata, SBOM, distributions.

Focused metadata tests plus a local sdist/wheel build proof. The heavier
clean-venv install proof lives in the Y3 report/verification run
(``scripts/build_python_dists.sh`` then ``avui`` installs per extra); these
tests keep the committed metadata truthful and drift-free.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

from avui._extras import GATES, require_extra

ROOT = Path(__file__).resolve().parents[2]
PYTHON_ROOT = ROOT / "python"
PYPROJECT = PYTHON_ROOT / "pyproject.toml"
LOCK = PYTHON_ROOT / "lock.toml"
SBOM = PYTHON_ROOT / "avui" / "avui.spdx.json"

DECLARED_EXTRAS = {"mcp", "ahp", "http", "devtools", "compat", "dev"}
GATED_EXTRAS = DECLARED_EXTRAS - {"dev"}


def _pyproject() -> dict[str, object]:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


# Covers AVUI-CTL-001: MCP/AHP adapters ship as the removable
# avui[mcp]/avui[ahp] extras, outside the core dependency set.
def test_extras_match_the_capability_truth_gates() -> None:
    extras = set(_pyproject()["project"]["optional-dependencies"])
    assert extras == DECLARED_EXTRAS
    assert set(GATES) == GATED_EXTRAS


# Covers AVUI-PY-025: an absent gated module surfaces as a structured
# CapabilityError naming the extra and the pip-install remediation,
# never a bare ImportError.
def test_extra_gate_reports_structured_missing_and_unimplemented() -> None:
    from avui.errors import CapabilityError

    with pytest.raises(CapabilityError) as missing:
        require_extra("devtools", importer=_refuse)
    assert missing.value.code == "capability.extra.missing"
    assert "pip install avui[devtools]" in (missing.value.remediation or "")

    with pytest.raises(CapabilityError) as unimplemented:
        require_extra("http")
    assert unimplemented.value.code == "capability.unavailable"

    with pytest.raises(CapabilityError) as unknown:
        require_extra("nope")
    assert unknown.value.code == "capability.extra.unknown"


def _refuse(_name: str) -> object:
    raise ImportError("gated module is absent in this environment")


def test_implemented_gates_import_real_modules() -> None:
    for gate in GATES.values():
        if gate.implemented:
            require_extra(gate.name)
            assert gate.modules


def test_lock_metadata_matches_pyproject() -> None:
    lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    assert lock["lock"]["schema"] == "avui.python-lock/v1"
    packages = lock["lock"]["package"]
    direct = {entry["name"].lower() for entry in packages}
    declared = {
        spec.split(">")[0].split("=")[0].split("[")[0].strip().lower()
        for spec in _pyproject()["project"]["dependencies"]
    }
    assert declared <= direct
    for entry in packages:
        assert entry["version"]
        assert entry["source"]
        assert len(entry["sha256"]) == 64


def test_sbom_is_committed_and_well_formed() -> None:
    document = json.loads(SBOM.read_text(encoding="utf-8"))
    assert document["spdxVersion"] == "SPDX-2.3"
    assert document["name"]
    assert document["packages"]
    assert any(
        package.get("name") == "avui" for package in document["packages"]
    )


# Covers AVUI-PY-010: the pure py3-none-any wheel is the local proof that
# the complete realization installs with no C++ core artifacts.
def test_local_distribution_build_produces_sdist_and_pure_wheel(
    tmp_path: Path,
) -> None:
    script = ROOT / "scripts" / "build_python_dists.sh"
    if not script.is_file():
        pytest.skip("distribution build script is absent")
    completed = subprocess.run(
        ["bash", str(script)],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
        env={"PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin"},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    dist = PYTHON_ROOT / "dist"
    wheels = sorted(dist.glob("avui-*-py3-none-any.whl"))
    sdists = sorted(dist.glob("avui-*.tar.gz"))
    assert wheels and sdists
    with zipfile.ZipFile(wheels[-1]) as wheel:
        (license_file,) = (n for n in wheel.namelist() if n.endswith("/LICENSE"))
        assert wheel.read(license_file) == (ROOT / "LICENSE").read_bytes()
        sbom = json.loads(wheel.read("avui/avui.spdx.json"))
        project = next(p for p in sbom["packages"] if p["name"] == "avui")
        assert project["licenseDeclared"] == "MIT"
