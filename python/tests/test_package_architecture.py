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
    geometry_edges = {
        name
        for name in _imports(PACKAGE_ROOT / "geometry.py")
        if name.startswith("avui")
    }
    assert geometry_edges == set()

    for path in sorted((PACKAGE_ROOT / "text").rglob("*.py")):
        external_edges = {
            name
            for name in _imports(path)
            if name.startswith("avui.") and not name.startswith("avui.text")
        }
        assert external_edges == set(), f"{path.name}: {sorted(external_edges)}"


# Covers AVUI-PY-018: curses_backend is the sole curses importer and the
# core stays importable with curses absent (next test).
# Covers AVUI-BCK-005: only the curses backend may import curses, so
# widgets, layout, and style resolution stay free of terminal APIs.
def test_only_curses_backend_imports_curses() -> None:
    owners = {
        path.relative_to(PACKAGE_ROOT).as_posix()
        for path in _production_modules()
        if any(
            name == "curses" or name.startswith("curses.") for name in _imports(path)
        )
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
        assert not any(
            name == "curses" or name.startswith("curses.") for name in _imports(path)
        )
    for path in sorted((PACKAGE_ROOT / "dom").rglob("*.py")):
        assert not any(name.startswith("avui.backend") for name in _imports(path))
    for path in _production_modules():
        if "testing" not in path.relative_to(PACKAGE_ROOT).parts:
            assert not any(name.startswith("avui.testing") for name in _imports(path))


def test_core_startup_does_not_import_optional_extension_packages() -> None:
    forbidden = (
        "avui.plugins",
        "avui.testing",
        "avui.mcp",
        "avui.ahp",
        "avui.tools",
        "avui.observability",
    )
    for path in (PACKAGE_ROOT / "__init__.py", PACKAGE_ROOT / "core" / "__init__.py"):
        assert not any(name.startswith(forbidden) for name in _imports(path))


# Runtime-wiring submodules of ``avui.config`` that bind concrete widget
# catalogs, backends, control adapters, persistence, or theme/theme-file
# machinery (which itself reaches the backend capability profile). These are
# resolved through the package-level __getattr__ on first attribute access;
# the eager package import must stay narrow (AVUI-PY-002).
CONFIG_LAZY_RUNTIME_MODULES = frozenset(
    {
        "binding_runtime",
        "command_runtime",
        "layout_explanation",
        "persistence_runtime",
        "plain_render",
        "runtime_host",
        "theme_runtime",
        "widget_runtime",
    }
)


def test_config_package_import_stays_below_the_extension_tier() -> None:
    script = """
import sys
import avui.config
forbidden = {
    "ahp", "backend", "cli", "control", "mcp", "observability",
    "persistence", "plugins", "testing", "tools", "widgets",
}
loaded = {name.split(".")[1] for name in sys.modules
          if name.startswith("avui.") and len(name.split(".")) > 1}
assert not loaded & forbidden, sorted(loaded & forbidden)

# Lazy names resolve on first use and stay the compatibility surface.
from avui.config import (  # noqa: E402
    AgentSessionRestore, BindingConstructionError, CommandConstructionError,
    DeclarativeRuntimeHost, LayoutContentError, PlainRenderError,
    RuntimeConstructionError, RuntimeHostConfig, RuntimeView,
    RuntimeWidgetForest, THEME_STRUCTURE_CODE, ThemeFileWatcher,
    compile_initial_theme, core_widget_registry, instantiate_widget_forest,
    layout_explanation_text, make_terminal_backend, prepare_runtime_restore,
    render_plain_frame, resolve_persistence_declarations,
)
import avui.config.runtime_host  # noqa: E402,F401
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


def test_config_lazy_tier_is_the_only_concrete_extension_importer() -> None:
    forbidden = ("avui.widgets", "avui.backend", "avui.control", "avui.persistence")
    for path in sorted((PACKAGE_ROOT / "config").rglob("*.py")):
        module = path.name.removesuffix(".py")
        edges = {name for name in _imports(path) if name.startswith(forbidden)}
        if module in CONFIG_LAZY_RUNTIME_MODULES or path.name == "__init__.py":
            continue
        assert not edges, f"{path}: {sorted(edges)}"
    init_text = (PACKAGE_ROOT / "config" / "__init__.py").read_text(encoding="utf-8")
    assert "def __getattr__" in init_text, "config lazy tier must be explicit"


def test_specified_packages_exist_with_provisional_contract() -> None:
    for package in ("plugins", "tools"):
        init = PACKAGE_ROOT / package / "__init__.py"
        assert init.is_file(), f"avui.{package} must be a package"
        doc = init.read_text(encoding="utf-8")
        assert "__all__" in doc, f"avui.{package} must declare an explicit surface"


def test_tools_package_depends_on_public_introspection_only() -> None:
    forbidden = (
        "avui.ahp",
        "avui.cli",
        "avui.mcp",
        "avui.plugins",
        "avui.testing",
    )
    for path in sorted((PACKAGE_ROOT / "tools").rglob("*.py")):
        edges = {
            name
            for name in _imports(path)
            if any(
                name == banned or name.startswith(banned + ".")
                for banned in forbidden
            )
        }
        assert not edges, f"{path}: {sorted(edges)}"


def test_doctor_facade_tracks_the_tools_module() -> None:
    facade_text = (PACKAGE_ROOT / "doctor.py").read_text(encoding="utf-8")
    tree = ast.parse(facade_text)
    # The facade is a re-export shim only: no function or class definitions,
    # no executable statements beyond imports and __all__.
    for node in tree.body:
        if isinstance(node, ast.Expr):
            assert isinstance(node.value, ast.Constant), node
        else:
            assert isinstance(
                node, (ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign)
            ), node

    script = """
import avui.doctor as facade
import avui.tools.doctor as impl
assert facade.__all__ == impl.__all__
for name in impl.__all__:
    assert getattr(facade, name) is getattr(impl, name), name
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


def test_plugin_and_tool_packages_import_without_side_effects() -> None:
    script = """
import os
import sys
import threading

threads_before = frozenset(threading.enumerate())
path_before = list(sys.path)
environ_before = dict(os.environ)

import avui.plugins
import avui.tools

assert frozenset(threading.enumerate()) - threads_before == set(), "import started threads"
assert sys.path == path_before, "import mutated sys.path"
assert dict(os.environ) == environ_before, "import mutated the environment"
assert not any(thread.name.startswith("avui") for thread in threading.enumerate())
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


def test_plugins_package_never_imports_plugin_modules_ambiently() -> None:
    # Discovery is controlled, never ambient (AVUI-PLG-013): plugin module
    # loading may happen only inside the explicit PluginManager bootstrap,
    # and no other plugins module touches importlib at all.
    for path in sorted((PACKAGE_ROOT / "plugins").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        if path.name == "manager.py":
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    value = node.func.value
                    if isinstance(value, ast.Attribute) and value.attr == "util":
                        assert _enclosing_function(node, tree) is not None, (
                            f"{path}: importlib call outside a function body"
                        )
        else:
            assert "importlib" not in source, path


def _enclosing_function(node: ast.AST, tree: ast.AST) -> ast.FunctionDef | None:
    parents: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    current: ast.AST | None = node
    while current is not None:
        current = parents.get(id(current))
        if isinstance(current, ast.FunctionDef):
            return current
    return None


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
