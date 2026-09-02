"""Isolated built-in registration for code-constructed applications."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from avui.data.provider_registry import ProviderRegistry
    from avui.data.transforms import TransformRegistry
    from avui.style.theme import CompiledTheme
    from avui.widget.registry import WidgetRegistry


@dataclass(frozen=True, slots=True)
class BootstrapState:
    """One application's pristine built-in registries."""

    widgets: WidgetRegistry
    providers: ProviderRegistry
    transforms: TransformRegistry
    default_theme: CompiledTheme


def bootstrap_builtins(state: BootstrapState | None = None) -> BootstrapState:
    """Return an idempotent, application-local built-in registry set.

    Passing an existing state is deliberately a no-op. Calling without one
    constructs a fresh registry graph, so tests and multiple applications do
    not share registration mutations.
    """

    if state is not None:
        if not isinstance(state, BootstrapState):
            raise TypeError("bootstrap state must be a BootstrapState or None")
        return state

    from avui.config.widget_runtime import core_widget_registry
    from avui.data.provider_registry import ProviderRegistry, register_native_providers
    from avui.data.transforms import TransformRegistry
    from avui.errors import ConfigurationError
    from avui.style.theme import Theme, compile_theme

    widgets = core_widget_registry()
    providers = ProviderRegistry()
    provider_result = register_native_providers(providers)
    if not provider_result.ok:
        raise ConfigurationError(
            provider_result.diagnostic,
            code="config.bootstrap_provider_registration",
        )
    transforms = TransformRegistry.with_builtins()
    compiled = compile_theme(Theme(name="default", version="1"))
    if not compiled.ok or compiled.theme is None:
        details = "; ".join(item.message for item in compiled.diagnostics)
        raise ConfigurationError(
            details or "default theme failed to compile",
            code="config.bootstrap_theme",
        )
    return BootstrapState(widgets, providers, transforms, compiled.theme)


__all__ = ["BootstrapState", "bootstrap_builtins"]
