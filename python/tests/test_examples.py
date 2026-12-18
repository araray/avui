"""Keep the checked-in consumer examples runnable and schema-current.

Examples run as library consumers and via the CLI (AVUI-ARCH-002).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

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
    documents: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(DECLARATIVE_EXAMPLES.glob("*.yaml")):
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(loaded, dict)
        documents.append((path, loaded))
    assert len(documents) >= 6

    def widgets(node: dict[str, Any]) -> list[dict[str, Any]]:
        result = [node]
        for child in node.get("children", []):
            assert isinstance(child, dict)
            result.extend(widgets(child))
        return result

    commands: set[str] = set()
    gallery_widget_types: set[str] = set()
    for path, document in documents:
        providers = document["providers"]
        bindings = document["bindings"]
        root = document["views"]["main"]["children"][0]
        assert isinstance(providers, dict)
        assert isinstance(bindings, list)
        assert isinstance(root, dict)

        # A gallery dashboard is a composition, not a one-command mockup.
        assert len(providers) >= 3, path.name
        for provider_id, provider in providers.items():
            assert isinstance(provider, dict)
            assert provider["type"] in {"command", "command-stream"}
            assert isinstance(provider["argv"], list) and provider["argv"]
            assert provider.get("shell", False) is False
            assert provider.get("timeout", 0) > 0
            commands.add(provider["argv"][0])
            assert any(
                binding.get("source") == f"provider:{provider_id}"
                for binding in bindings
            ), f"{path.name}: provider {provider_id} is not displayed"

        all_widgets = widgets(root)
        widget_types = {str(widget["type"]) for widget in all_widgets}
        gallery_widget_types.update(widget_types)
        assert len(all_widgets) >= 10, path.name
        assert len(widget_types & {"table", "list-view", "tree-view", "text-view", "progress-bar"}) >= 2, path.name
        assert len(widget_types & {"dock", "flex", "grid", "split", "stack"}) >= 2, path.name

        provider_models = {
            str(binding["target"]).removeprefix("model:").split(".", 1)[0]
            for binding in bindings
            if str(binding.get("source", "")).startswith("provider:")
            and str(binding.get("target", "")).startswith("model:")
        }
        displayed_models = {
            str(widget[member]).removeprefix("model:")
            for widget in all_widgets
            for member in ("model", "items", "nodes")
            if member in widget and str(widget[member]).startswith("model:")
        }
        assert len(provider_models & displayed_models) >= 2, path.name

    assert {
        "df",
        "du",
        "env",
        "findmnt",
        "getent",
        "git",
        "locale",
        "ps",
        "python3",
        "uname",
        "who",
    } <= commands
    assert {
        "dock",
        "flex",
        "frame",
        "grid",
        "label",
        "list-view",
        "progress-bar",
        "split",
        "stack",
        "status-bar",
        "table",
        "text-view",
        "tree-view",
    } <= gallery_widget_types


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
