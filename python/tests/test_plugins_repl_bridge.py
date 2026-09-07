"""REPL adapter migration: unified lifecycle services over the loader.

The bridge delegates loading to the existing exact-module loader (no
weakening), and adds operator status, audited overrides, and bounded owner
release on close.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.errors import ArgumentError, PluginError
from avui.plugins import RegistrationAuditRecord, ReplAdapterBridge
from avui.plugins.registry import PluginStatus
from avui.widgets import (
    ReplAdapterDescriptor,
    ReplAdapterDiscoveryOptions,
    ReplAdapterKind,
    ReplAdapterOrigin,
    ReplAdapterRegistration,
    ReplAdapterRegistry,
)

SOURCE = """
def avui_repl_adapter_plugin(api):
    api.register("example.line", lambda config: (lambda value: value))
    api.register("example.history", lambda config: (lambda: []))
"""


def _write_adapter_plugin(root: Path, *, source: str = SOURCE) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    directory = root / "com.example.repl"
    directory.mkdir(parents=True, mode=0o700)
    module = directory / "adapter.py"
    module.write_text(source, encoding="utf-8")
    module.chmod(0o600)
    manifest = {
        "schema": "avui.repl-adapter-plugin/v1",
        "name": "com.example.repl",
        "version": "1.2.3",
        "publisher": "com.example",
        "framework": ">=0.0.0 <1.0.0",
        "module": "adapter.py",
        "adapters": [
            {
                "name": "example.line",
                "kind": "line-editing",
                "schema": {"type": "object", "additionalProperties": False},
            },
            {
                "name": "example.history",
                "kind": "history-import",
                "schema": {"type": "object", "additionalProperties": False},
            },
        ],
    }
    path = directory / "com.example.repl.avui-repl-plugin.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    path.chmod(0o600)
    return path


def _options(root: Path) -> ReplAdapterDiscoveryOptions:
    return ReplAdapterDiscoveryOptions(
        (root,),
        frozenset({"com.example.repl"}),
        frozenset({"com.example"}),
        frozenset({"plugins.load"}),
    )


def _local_registration(version: str = "1.0.0") -> ReplAdapterRegistration:
    return ReplAdapterRegistration(
        ReplAdapterDescriptor(
            "local.adapter",
            ReplAdapterKind.LINE_EDITING,
            {"type": "object", "additionalProperties": False},
            version,
            (),
            ReplAdapterOrigin("local.tests", "local", "memory://tests"),
            "*",
        ),
        lambda config: (lambda value: value),
    )


def test_bridge_load_preserves_exact_module_discovery(tmp_path: Path) -> None:
    _write_adapter_plugin(tmp_path)
    adapters = ReplAdapterRegistry()
    bridge = ReplAdapterBridge(adapters)
    report = bridge.load(_options(tmp_path))
    assert report.loaded_plugins == ("com.example.repl",)
    assert report.loaded_adapters == ("example.line", "example.history")
    assert report.diagnostics == ()
    assert adapters.names == ("example.history", "example.line")
    bridge.set_status("example.line", PluginStatus.QUARANTINED)
    assert bridge.status("example.line") is PluginStatus.QUARANTINED
    assert bridge.status("example.history") is PluginStatus.ENABLED
    bridge.close()
    assert adapters.names == ()
    with pytest.raises(PluginError):
        bridge.load(_options(tmp_path))


def test_bridge_override_emits_audit_intent(tmp_path: Path) -> None:
    _write_adapter_plugin(tmp_path)
    adapters = ReplAdapterRegistry()
    audit: list[RegistrationAuditRecord] = []
    bridge = ReplAdapterBridge(adapters, audit_intent_sink=audit.append)
    bridge.load(_options(tmp_path))
    assert bridge.register(_local_registration()).ok
    assert bridge.register(_local_registration("1.1.0"), override=True).ok
    assert adapters.lookup("local.adapter").descriptor.version == "1.1.0"  # type: ignore[union-attr]
    assert adapters.lookup("example.line") is not None
    audit_document = audit[0].to_document()
    assert audit_document["event"] == "repl-adapter.override"
    assert audit_document["replaced"]["package"] == "local.tests"
    assert audit_document["replacing"]["version"] == "1.1.0"
    bridge.close()
    assert adapters.names == ()


def test_bridge_fail_closed_rollback_when_audit_sink_fails(tmp_path: Path) -> None:
    _write_adapter_plugin(tmp_path)
    adapters = ReplAdapterRegistry()
    bridge = ReplAdapterBridge(adapters)

    def broken_sink(_record: RegistrationAuditRecord) -> None:
        raise RuntimeError("audit sink down")

    broken_bridge = ReplAdapterBridge(adapters, audit_intent_sink=broken_sink)
    broken_bridge.load(_options(tmp_path))
    assert broken_bridge.register(_local_registration()).ok
    original = adapters.lookup("local.adapter")
    with pytest.raises(PluginError) as error:
        broken_bridge.register(_local_registration(), override=True)
    assert "rolled back" in str(error.value)
    # The original registration survived the failed audited override.
    assert adapters.lookup("local.adapter") is original
    bridge.close()
    broken_bridge.close()


def test_bridge_rejects_mistyped_inputs_and_unknown_names() -> None:
    adapters = ReplAdapterRegistry()
    bridge = ReplAdapterBridge(adapters)
    with pytest.raises(ArgumentError):
        bridge.load("not-options")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        ReplAdapterBridge(adapters, audit_intent_sink="audit")  # type: ignore[arg-type]
    with pytest.raises(PluginError):
        bridge.set_status("local.adapter", PluginStatus.DISABLED)
    with pytest.raises(PluginError):
        bridge.status("local.adapter")
    bridge.close()
    with pytest.raises(PluginError):
        bridge.set_status("local.adapter", PluginStatus.DISABLED)
