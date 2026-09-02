from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from avui import ArgumentError
from avui.widget import WidgetConfig
from avui.widgets import (
    AgentCompletionRegistry,
    AgentComposer,
    ReplAdapterDescriptor,
    ReplAdapterDiscoveryOptions,
    ReplAdapterKind,
    ReplAdapterOrigin,
    ReplAdapterPluginLoader,
    ReplAdapterRegistration,
    ReplAdapterRegistry,
)


def _module() -> str:
    return """
def avui_repl_adapter_plugin(api):
    api.register("example.line", lambda config: (lambda value: value))
    api.register(
        "example.complete",
        lambda config: (lambda request, sink: None),
    )
    api.register(
        "example.history",
        lambda config: (lambda: [config.get("entry", "from-plugin")]),
    )
    api.register("example.events", lambda config: (lambda event: event))
"""


def _write_plugin(
    root: Path,
    *,
    package: str = "com.example.repl",
    publisher: str = "com.example",
    capabilities: list[str] | None = None,
    framework: str = ">=0.0.0 <1.0.0",
    source: str | None = None,
    sha256: str | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    directory = root / package
    directory.mkdir(parents=True, mode=0o700)
    module = directory / "adapter.py"
    module.write_text(source if source is not None else _module(), encoding="utf-8")
    module.chmod(0o600)
    adapters = [
        {
            "name": "example.line",
            "kind": "line-editing",
            "schema": {"type": "object", "additionalProperties": False},
        },
        {
            "name": "example.complete",
            "kind": "completion",
            "schema": {"type": "object", "additionalProperties": False},
        },
        {
            "name": "example.history",
            "kind": "history-import",
            "schema": {
                "type": "object",
                "properties": {"entry": {"type": "string"}},
                "additionalProperties": False,
            },
        },
        {
            "name": "example.events",
            "kind": "event-stream",
            "schema": {"type": "object", "additionalProperties": False},
        },
    ]
    manifest: dict[str, Any] = {
        "schema": "avui.repl-adapter-plugin/v1",
        "name": package,
        "version": "1.2.3",
        "publisher": publisher,
        "framework": framework,
        "module": "adapter.py",
        "adapters": adapters,
    }
    if capabilities is not None:
        manifest["capabilities"] = capabilities
    if sha256 is not None:
        manifest["sha256"] = sha256
    path = directory / f"{package}.avui-repl-plugin.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    path.chmod(0o600)
    return path


def _options(
    root: Path,
    *,
    package: str = "com.example.repl",
    publisher: str = "com.example",
    capabilities: frozenset[str] = frozenset({"plugins.load"}),
    hardened: bool = False,
    explicit: tuple[Path, ...] = (),
) -> ReplAdapterDiscoveryOptions:
    return ReplAdapterDiscoveryOptions(
        (root,),
        frozenset({package}),
        frozenset({publisher}),
        capabilities,
        hardened=hardened,
        explicit_manifests=explicit,
    )


def test_controlled_plugin_discovery_registers_all_four_optional_kinds(
    tmp_path: Path,
) -> None:
    manifest = _write_plugin(tmp_path)
    registry = ReplAdapterRegistry()
    report = ReplAdapterPluginLoader(registry).discover(_options(tmp_path))

    assert report.discovered_manifests == 1
    assert report.loaded_plugins == ("com.example.repl",)
    assert report.loaded_adapters == (
        "example.line",
        "example.complete",
        "example.history",
        "example.events",
    )
    assert report.diagnostics == ()
    assert registry.names == tuple(sorted(report.loaded_adapters))
    assert (
        registry.lookup("example.line").descriptor.kind is ReplAdapterKind.LINE_EDITING
    )  # type: ignore[union-attr]

    completions = AgentCompletionRegistry()
    registry.install_completion("example.complete", {}, completions)
    assert completions.lookup("example.complete") is not None

    composer = AgentComposer(WidgetConfig("composer"))
    diagnostics: list[str] = []
    assert (
        registry.import_history(
            "example.history", {"entry": "safe history"}, composer, diagnostics.append
        )
        == 1
    )
    assert composer.history == ("safe history",)
    assert diagnostics == []

    # Loaded code and its factory are bound to the registry. Removing the
    # manifest cannot create an ambient re-import path.
    manifest.unlink()
    assert callable(registry.create("example.events", {}))


def test_hardened_mode_loads_only_explicit_manifests(tmp_path: Path) -> None:
    manifest = _write_plugin(tmp_path)
    registry = ReplAdapterRegistry()
    loader = ReplAdapterPluginLoader(registry)

    report = loader.discover(_options(tmp_path, hardened=True))
    assert report.discovered_manifests == 0
    assert registry.names == ()

    report = loader.discover(_options(tmp_path, hardened=True, explicit=(manifest,)))
    assert report.loaded_plugins == ("com.example.repl",)
    assert len(registry.names) == 4


@pytest.mark.parametrize(
    ("allowlist", "trusted", "grants", "expected"),
    [
        (
            frozenset(),
            frozenset({"com.example"}),
            frozenset({"plugins.load"}),
            "allowlist",
        ),
        (
            frozenset({"com.example.repl"}),
            frozenset(),
            frozenset({"plugins.load"}),
            "trust decision",
        ),
        (
            frozenset({"com.example.repl"}),
            frozenset({"com.example"}),
            frozenset(),
            "plugins.load",
        ),
    ],
)
def test_discovery_requires_selection_trust_and_plugin_capability(
    tmp_path: Path,
    allowlist: frozenset[str],
    trusted: frozenset[str],
    grants: frozenset[str],
    expected: str,
) -> None:
    _write_plugin(tmp_path)
    options = ReplAdapterDiscoveryOptions((tmp_path,), allowlist, trusted, grants)
    registry = ReplAdapterRegistry()
    report = ReplAdapterPluginLoader(registry).discover(options)
    assert registry.names == ()
    assert len(report.diagnostics) == 1
    assert expected in report.diagnostics[0].message


def test_capability_version_hash_and_plugin_failures_are_transactional(
    tmp_path: Path,
) -> None:
    cases = [
        ("caps", {"capabilities": ["network.http"]}, None, "network.http"),
        ("version", {"framework": ">=2.0.0"}, None, "excludes"),
        ("hash", {"sha256": "0" * 64}, None, "SHA-256"),
        (
            "entrypoint",
            {},
            "def avui_repl_adapter_plugin(api):\n    raise RuntimeError('load exploded')\n",
            "load exploded",
        ),
    ]
    for case, overrides, source, expected in cases:
        root = tmp_path / case
        manifest = _write_plugin(
            root,
            capabilities=overrides.get("capabilities"),
            framework=overrides.get("framework", ">=0.0.0 <1.0.0"),
            source=source,
            sha256=overrides.get("sha256"),
        )
        assert manifest.exists()
        registry = ReplAdapterRegistry()
        report = ReplAdapterPluginLoader(registry).discover(_options(root))
        assert registry.names == ()
        assert len(report.diagnostics) == 1
        assert expected in report.diagnostics[0].message


def test_valid_content_hash_and_origin_or_name_allowlists_are_supported(
    tmp_path: Path,
) -> None:
    source = _module()
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    _write_plugin(tmp_path, source=source, sha256=digest)
    options = ReplAdapterDiscoveryOptions(
        (tmp_path,),
        frozenset({"com.example"}),
        frozenset({"com.example/com.example.repl"}),
        frozenset({"plugins.load"}),
    )
    registry = ReplAdapterRegistry()
    report = ReplAdapterPluginLoader(registry).discover(options)
    assert report.diagnostics == ()
    assert len(registry.names) == 4


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not authoritative")
def test_group_or_world_writable_root_is_rejected(tmp_path: Path) -> None:
    _write_plugin(tmp_path)
    tmp_path.chmod(0o777)
    try:
        registry = ReplAdapterRegistry()
        report = ReplAdapterPluginLoader(registry).discover(_options(tmp_path))
        assert registry.names == ()
        assert report.discovered_manifests == 0
        assert len(report.diagnostics) == 1
        assert "group- or world-writable" in report.diagnostics[0].message
    finally:
        tmp_path.chmod(0o700)


def test_history_adapter_failure_degrades_to_unassisted_editing() -> None:
    registry = ReplAdapterRegistry()
    descriptor = ReplAdapterDescriptor(
        "local.broken-history",
        ReplAdapterKind.HISTORY_IMPORT,
        {"type": "object", "additionalProperties": False},
        "1.0.0",
        (),
        ReplAdapterOrigin("local.tests", "local", "memory://tests"),
        "*",
    )

    def factory(_config: Any) -> Any:
        def source() -> Any:
            raise RuntimeError("history unavailable")

        return source

    assert registry.add(ReplAdapterRegistration(descriptor, factory)).ok
    composer = AgentComposer(WidgetConfig("composer"))
    diagnostics: list[str] = []
    assert (
        registry.import_history(
            "local.broken-history", {}, composer, diagnostics.append
        )
        == 0
    )
    assert diagnostics == ["agent-adapter.history: history unavailable"]
    assert composer.insert("editing still works")
    assert composer.value == "editing still works"


def test_registry_schema_duplicate_override_and_factory_contracts() -> None:
    origin = ReplAdapterOrigin("local.one", "local", "memory://one")
    descriptor = ReplAdapterDescriptor(
        "local.adapter",
        ReplAdapterKind.EVENT_STREAM,
        {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1}},
            "required": ["limit"],
            "additionalProperties": False,
        },
        "1.0.0",
        (),
        origin,
        "^0.0.0",
    )
    registration = ReplAdapterRegistration(
        descriptor, lambda config: lambda event: (config["limit"], event)
    )
    registry = ReplAdapterRegistry()
    assert registry.add(registration).ok
    duplicate = registry.add(registration)
    assert not duplicate.ok and "local.one" in duplicate.diagnostic
    override = registry.add(registration, override=True)
    assert override.ok and "override" in override.diagnostic
    with pytest.raises(ValueError, match="required"):
        registry.create("local.adapter", {})
    adapter = registry.create("local.adapter", {"limit": 2})
    assert callable(adapter)
    assert adapter("event") == (2, "event")


def test_public_adapter_validation_structures_implicit_python_failures() -> None:
    with pytest.raises(ArgumentError) as invalid_hash:
        ReplAdapterOrigin(
            "local.tests",
            "local",
            "memory://tests",
            object(),  # type: ignore[arg-type]
        )
    assert invalid_hash.value.context["parameter"] == "content_hash"

    origin = ReplAdapterOrigin("local.tests", "local", "memory://tests")
    with pytest.raises(ArgumentError) as unhashable_capability:
        ReplAdapterDescriptor(
            "local.adapter",
            ReplAdapterKind.EVENT_STREAM,
            {},
            "1.0.0",
            ([],),  # type: ignore[arg-type,list-item]
            origin,
            "*",
        )
    assert unhashable_capability.value.context["parameter"] == "capabilities"

    common = ((), frozenset(), frozenset(), frozenset())
    with pytest.raises(ArgumentError) as invalid_limit:
        ReplAdapterDiscoveryOptions(
            *common,
            max_manifests="many",  # type: ignore[arg-type]
        )
    assert invalid_limit.value.context["parameter"] == "max_manifests"

    with pytest.raises(ArgumentError) as malformed_selection:
        ReplAdapterDiscoveryOptions(
            *common,
            selected_versions=(("local.tests",),),  # type: ignore[arg-type]
        )
    assert malformed_selection.value.context["parameter"] == "selected_versions"
