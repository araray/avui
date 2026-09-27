"""Headless test-suite reference application tests (B07-R2).

One headless test per the reference-app acceptance contract: the
self-check mode (goldens), a deterministic record/replay round trip, and
determinism of the whole workload across independent runs.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
from pathlib import Path

REFERENCE = Path(__file__).resolve().parent
MODULE_PATH = REFERENCE / "python" / "headless_test_suite.py"


def load_module():
    spec = importlib.util.spec_from_file_location("headless_test_suite", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_self_check_goldens_stable() -> None:
    module = load_module()
    assert module.main([]) == 0


def test_recorded_session_replays_clean() -> None:
    module = load_module()
    with tempfile.TemporaryDirectory() as root:
        recording = Path(root) / "session.json"
        assert module.main(["--record", str(recording)]) == 0
        assert recording.is_file()
        document = json.loads(recording.read_text(encoding="utf-8"))
        assert document["$schema"] == "avui.record/v1"
        assert module.main(["--replay", str(recording)]) == 0


def test_workload_is_deterministic_across_processes() -> None:
    import subprocess
    import sys

    outputs = []
    for _ in range(2):
        completed = subprocess.run(
            [sys.executable, str(MODULE_PATH)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        outputs.append(completed.stdout)
    assert outputs[0] == outputs[1]


def test_golden_fixtures_are_regenerable() -> None:
    module = load_module()
    fixtures = module.FIXTURES
    before = {
        name: (fixtures / f"frame-{name}.display.txt").read_bytes()
        for name in module.GOLDEN_FRAMES
    }
    # Regeneration writes to the committed location; do it and compare.
    assert module.main(["--write-goldens"]) == 0
        after = {
            name: (fixtures / f"frame-{name}.display.txt").read_bytes()
            for name in module.GOLDEN_FRAMES
        }
        assert before == after
