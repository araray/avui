"""Structured public error hierarchy and migrated boundary failures."""

from __future__ import annotations

import ast
from pathlib import Path
from types import MappingProxyType

import pytest

from avui import (
    AvuiError,
    BackendError,
    BindingError,
    CapabilityError,
    CommandError,
    ConfigurationError,
    DuplicateIdError,
    ErrorCategory,
    LayoutError,
    LifecycleError,
    PersistenceError,
    PluginError,
    ProviderError,
    RenderError,
    ValidationError,
    WidgetError,
    WidgetNotFoundError,
)
from avui.backend import BackendError as RuntimeBackendError
from avui.backend import BackendErrorKind
from avui.commands import CommandError as RuntimeCommandError
from avui.data import BindingError as RuntimeBindingError
from avui.data import ProviderError as RuntimeProviderError
from avui.layout import UnitError
from avui.render import PaintError
from avui.runtime import AppState
from avui.runtime import LifecycleError as RuntimeLifecycleError
from avui.widget import DuplicateIdError as RuntimeDuplicateIdError
from avui.widget import WidgetError as RuntimeWidgetError
from avui.tags import Provenance


PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "avui"


def test_public_hierarchy_is_complete_and_machine_readable() -> None:
    for error_type in (
        ConfigurationError,
        ValidationError,
        LifecycleError,
        WidgetError,
        WidgetNotFoundError,
        DuplicateIdError,
        LayoutError,
        RenderError,
        BackendError,
        ProviderError,
        BindingError,
        CommandError,
        PersistenceError,
        PluginError,
        CapabilityError,
    ):
        assert issubclass(error_type, AvuiError)

    error = CapabilityError(
        "adapter is unavailable",
        code="capability.missing_extra",
        retry_safe=True,
        context={"extra": "mcp", "attempt": 1},
        source="demo.yaml:4:2",
        remediation="Install avui[mcp], declare it, and retry.",
    )
    assert error.category is ErrorCategory.CAPABILITY
    assert error.retry_safe is True
    assert error.retryable is True
    assert isinstance(error.context, MappingProxyType)
    assert error.to_record() == {
        "code": "capability.missing_extra",
        "category": "capability",
        "retryable": True,
        "message": "adapter is unavailable",
        "context": {"attempt": 1, "extra": "mcp", "source": "demo.yaml:4:2"},
        "remediation": "Install avui[mcp], declare it, and retry.",
    }
    with pytest.raises(TypeError):
        error.context["extra"] = "ahp"  # type: ignore[index]


def test_context_and_identity_are_bounded_exact_json() -> None:
    with pytest.raises(ValueError, match="stable dotted or catalog identifier"):
        AvuiError("broken", code="NOT STABLE")
    with pytest.raises(ValueError, match="exact JSON"):
        AvuiError("broken", context={"bad": float("nan")})
    with pytest.raises(ValueError, match="exceeds"):
        AvuiError("broken", context={"large": "x" * (16 * 1024)})


def test_widget_lookup_carries_expected_and_actual_type_context() -> None:
    error = WidgetNotFoundError(
        "status",
        expected_type="Label",
        actual_type="Table",
        address="avui://app/demo/widget/status",
    )
    assert error.code == "runtime.widget_not_found"
    assert error.context == {
        "identifier": "status",
        "expected_type": "Label",
        "actual_type": "Table",
        "address": "avui://app/demo/widget/status",
    }
    assert "app.get()" in error.remediation


def test_existing_public_boundaries_raise_structured_subclasses() -> None:
    lifecycle = RuntimeLifecycleError(AppState.RUNNING, "start", "demo")
    assert isinstance(lifecycle, LifecycleError)
    assert lifecycle.code == "runtime.invalid_lifecycle_operation"
    assert lifecycle.context["current_state"] == "RUNNING"

    recoverable = RuntimeBackendError(
        BackendErrorKind.RECOVERABLE,
        "commit",
        "temporary output failure",
    )
    assert isinstance(recoverable, BackendError)
    assert recoverable.retry_safe is True
    assert recoverable.category is ErrorCategory.IO

    provider = RuntimeProviderError("READY", "start", "metrics")
    assert isinstance(provider, ProviderError)
    assert provider.code == "io.provider_invalid_state"
    assert provider.context["provider_id"] == "metrics"

    duplicate = RuntimeDuplicateIdError(
        "status",
        Provenance.CODE,
        Provenance.CONFIG,
    )
    assert isinstance(duplicate, DuplicateIdError)
    assert duplicate.context["duplicate_id"] == "status"

    assert RuntimeWidgetError is WidgetError
    assert RuntimeBindingError is BindingError
    assert RuntimeCommandError is CommandError
    assert issubclass(PaintError, RenderError)
    assert issubclass(UnitError, LayoutError)
    assert issubclass(RuntimeCommandError, ValueError)
    assert issubclass(RuntimeBindingError, ValueError)


def test_named_production_exceptions_do_not_bypass_the_structured_root() -> None:
    direct_builtins: set[tuple[str, str]] = set()
    for path in PACKAGE_ROOT.rglob("*.py"):
        if path.name == "errors.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
                continue
            bases = {
                base.id for base in node.bases if isinstance(base, ast.Name)
            }
            if bases and bases <= {"RuntimeError", "ValueError"}:
                direct_builtins.add(
                    (path.relative_to(PACKAGE_ROOT).as_posix(), node.name)
                )
    assert direct_builtins == {
        ("backend/windows_terminal.py", "WindowsApiError")
    }
