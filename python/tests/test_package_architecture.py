"""Executable package-boundary rules recovered in AVUI-PY-002/004/018."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys


PYTHON_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = PYTHON_ROOT / "avui"


def _module_name(path: Path) -> str:
    relative = path.relative_to(PYTHON_ROOT).with_suffix("")
    parts = relative.parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    package_parts = package.split(".")
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(package_parts) - (node.level - 1)
                base = package_parts[: max(keep, 0)]
                if node.module:
                    base.extend(node.module.split("."))
                imported.add(".".join(base))
            elif node.module:
                imported.add(node.module)
    return frozenset(imported)


def _production_modules() -> tuple[Path, ...]:
    return tuple(sorted(PACKAGE_ROOT.rglob("*.py")))


def test_geometry_and_text_are_leaf_packages() -> None:
    geometry_edges = {name for name in _imports(PACKAGE_ROOT / "geometry.py") if name.startswith("avui")}
    assert geometry_edges == set()

    for path in sorted((PACKAGE_ROOT / "text").rglob("*.py")):
        external_edges = {
            name
            for name in _imports(path)
            if name.startswith("avui.") and not name.startswith("avui.text")
        }
        assert external_edges == set(), f"{path.name}: {sorted(external_edges)}"


def test_only_curses_backend_imports_curses() -> None:
    owners = {
        path.relative_to(PACKAGE_ROOT).as_posix()
        for path in _production_modules()
        if any(name == "curses" or name.startswith("curses.") for name in _imports(path))
    }
    assert owners == {"backend/curses_backend.py"}


def test_core_and_backend_facade_import_without_curses() -> None:
    script = """
import builtins
real_import = builtins.__import__
def without_curses(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "curses" or name.startswith("curses."):
        raise ImportError("curses deliberately unavailable")
    return real_import(name, globals, locals, fromlist, level)
builtins.__import__ = without_curses
import avui
import avui.backend
import avui.core
import avui.geometry
import avui.render
import avui.text
import avui.widgets
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(PYTHON_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr


def test_render_widgets_and_test_support_do_not_cross_forbidden_edges() -> None:
    for path in sorted((PACKAGE_ROOT / "render").rglob("*.py")):
        assert not any(name.startswith("avui.widgets") for name in _imports(path))
    for path in sorted((PACKAGE_ROOT / "widgets").rglob("*.py")):
        assert not any(name == "curses" or name.startswith("curses.") for name in _imports(path))
    for path in sorted((PACKAGE_ROOT / "dom").rglob("*.py")):
        assert not any(name.startswith("avui.backend") for name in _imports(path))
    for path in _production_modules():
        if "testing" not in path.relative_to(PACKAGE_ROOT).parts:
            assert not any(name.startswith("avui.testing") for name in _imports(path))


def test_core_startup_does_not_import_optional_extension_packages() -> None:
    forbidden = ("avui.plugins", "avui.testing", "avui.mcp", "avui.ahp")
    for path in (PACKAGE_ROOT / "__init__.py", PACKAGE_ROOT / "core" / "__init__.py"):
        assert not any(name.startswith(forbidden) for name in _imports(path))


def test_public_typing_is_runtime_inert_and_testing_facade_is_complete() -> None:
    script = """
import sys
import avui.typing
assert not any(
    name == "avui.backend" or name.startswith("avui.backend.")
    for name in sys.modules
)
from avui.testing import (
    Event, HeadlessBackend, HeadlessConfig, HeadlessHarness, TestProvider,
    TestStep, TestStepKind, TrailingSpacePolicy, VirtualClock,
    assert_display_list, assert_frame_sequence, assert_plain_text,
)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(PYTHON_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr


def test_library_never_configures_process_logging() -> None:
    for path in _production_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert not (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "logging"
                    and node.func.attr == "basicConfig"
                ), path


def test_distribution_declares_pep_561_typing() -> None:
    assert (PACKAGE_ROOT / "py.typed").is_file()
