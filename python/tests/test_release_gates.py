"""Release-gate runner tests (AVUI-AGT-035; DESIGN 20-next §D8 legs 1–8).

The scenario scripts must pass standalone, a leg subset must auto-run its
wheel/environment prerequisites, and the failure-injection path must hold
the default Wairu backend switch while the explicit local preview stays
usable (leg 7).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
GATES_PATH = ROOT / "scripts" / "release_gates.py"
CONSUMER_PATH = ROOT / "scripts" / "release_gate_consumer_scenario.py"
PTY_PATH = ROOT / "scripts" / "release_gate_pty_case.py"

HERMETIC_ENV_EXCLUDE = (
    "PYTHONPATH",
    "AVUI_DISTRIBUTION_VERSION",
    "AVUI_FIXTURE_VERSION",
)


def _load_module(name: str, path: Path) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def _child_environment() -> dict[str, str]:
    return {
        name: value
        for name, value in os.environ.items()
        if name not in HERMETIC_ENV_EXCLUDE
    }


def test_consumer_scenario_passes_standalone() -> None:
    module = _load_module("_avui_gate_consumer_scenario", CONSUMER_PATH)
    assert module.main() == 0


@pytest.mark.skipif(os.name == "nt", reason="the pty case is POSIX-only")
def test_pty_case_passes_standalone() -> None:
    module = _load_module("_avui_gate_pty_case", PTY_PATH)
    assert module.main() == 0


def test_leg_subset_expands_its_prerequisites() -> None:
    gates = _load_module("_avui_release_gates_runner", GATES_PATH)
    run, added = gates._expand_prerequisites(["consumer-scenario"])
    assert run == [
        "fixture-build",
        "clean-install-probe",
        "consumer-scenario",
    ]
    assert added == ["fixture-build", "clean-install-probe"]
    run, added = gates._expand_prerequisites(["pty-mode-restoration"])
    assert run == [
        "fixture-build",
        "clean-install-probe",
        "pty-mode-restoration",
    ]
    assert added == ["fixture-build", "clean-install-probe"]
    run, added = gates._expand_prerequisites(list(gates.LEG_ORDER))
    assert run == list(gates.LEG_ORDER)
    assert added == []


def test_matrix_leg_gates_green(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(GATES_PATH),
            "--legs",
            "host-python-matrix",
            "--report",
            str(report_path),
        ],
        env=_child_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=300,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema"] == "avui.release-gates/v1"
    assert report["verdict"] == {
        "status": "green",
        "defaultBackendSwitch": "clear-to-proceed",
    }
    assert report["legs"]["host-python-matrix"]["status"] == "passed"
    assert report["legSelection"] == ["host-python-matrix"]
    assert report["localPreview"]["status"] == "passed"


def test_injected_failure_holds_the_backend_switch(tmp_path: Path) -> None:
    """D8 leg 7 end to end: a red leg blocks the switch, not the preview."""

    report_path = tmp_path / "blocked.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(GATES_PATH),
            "--inject-failure",
            "consumer-scenario",
            "--report",
            str(report_path),
        ],
        env=_child_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=900,
        check=False,
    )
    assert completed.returncode == 1, completed.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema"] == "avui.release-gates/v1"
    assert report["fixtureVersion"] == "0.1.0"
    assert report["injectedFailure"] == "consumer-scenario"
    assert report["verdict"] == {
        "status": "blocked",
        "defaultBackendSwitch": "held",
    }
    leg = report["legs"]["consumer-scenario"]
    assert leg["status"] == "failed"
    assert leg["detail"] == {
        "injected": True,
        "verdictBeforeInjection": "passed",
    }
    # The prerequisites ran for real: the gate evidence is a built wheel.
    assert report["buildRecord"]["distributionVersion"] == "0.1.0"
    assert report["buildRecord"]["byteReproducible"] is True
    assert report["buildRecord"]["contentReproducible"] is True
    # The explicit local preview (source checkout, never the wheel) works.
    assert report["localPreview"]["status"] == "passed"
    assert "default Wairu backend switch held" in completed.stdout
