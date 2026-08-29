"""Keep the checked-in consumer examples runnable and schema-current."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[2]
PYTHON_ROOT = ROOT / "python"
PYTHON_EXAMPLES = ROOT / "examples" / "python"
DECLARATIVE_EXAMPLES = ROOT / "examples" / "declarative"


def environment() -> dict[str, str]:
    result = dict(os.environ)
    result["PYTHONPATH"] = str(PYTHON_ROOT)
    return result


def run_python(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        (sys.executable, *arguments),
        cwd=ROOT,
        env=environment(),
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_public_packages_import_from_a_clean_interpreter() -> None:
    completed = run_python(
        "-c",
        "import avui.backend, avui.commands, avui.data, avui.tags; print('ok')",
    )
    assert completed.stdout.strip() == "ok"


def test_python_library_examples_run_as_standalone_consumers() -> None:
    scripts = sorted(PYTHON_EXAMPLES.glob("*.py"))
    assert len(scripts) >= 4
    for script in scripts:
        completed = run_python(str(script))
        assert completed.stdout.strip(), script.name


def test_declarative_gallery_has_distinct_commands_and_layouts() -> None:
    documents = []
    for path in sorted(DECLARATIVE_EXAMPLES.glob("*.yaml")):
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(loaded, dict)
        documents.append((path, loaded))
    assert len(documents) >= 5

    commands = {
        document["providers"][next(iter(document["providers"]))]["argv"][0]
        for _, document in documents
    }
    layouts = {
        document["views"]["main"]["children"][0]["type"]
        for _, document in documents
    }
    assert {"ps", "df", "git", "env", "getent", "python3"} <= commands
    assert {"grid", "dock", "stack", "flex", "split"} <= layouts


def test_declarative_gallery_passes_full_validation() -> None:
    for path in sorted(DECLARATIVE_EXAMPLES.glob("*.yaml")):
        completed = run_python(
            "-m",
            "avui",
            "validate",
            str(path),
            "--trust",
            "trusted",
            "--format",
            "json",
        )
        report = json.loads(completed.stdout)
        assert report["ok"] is True, path.name
