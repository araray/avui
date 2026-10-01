"""Controlled discovery, admission, bootstrap atomicity, and manager close.

Every load here is from a configured root through the exact-module loader:
no ambient import path exists, inert catalog snapshots never execute plugin
code, and plugin failures are contained with bounded, structured
diagnostics.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Any
import weakref

import pytest

from avui.errors import PluginError
from avui.plugins import (
    PluginDiscoveryOptions,
    PluginManager,
    PluginStatus,
    RegistryAdmissionOptions,
    UnifiedPluginRegistry,
)

PLUGIN_MODULE = """
calls = []
def avui_plugin(api):
    calls.append("entrypoint")
    api.register("widget:com.example.greeting", lambda config: "greeting")
    api.register("provider:com.example.echo", lambda config: "echo", )
"""

def make_dir_world_writable(path):
    """Put the root into the genuinely unsafe state on this platform.

    POSIX: mode 0o777. Windows: an explicit Everyone-write DACL grant
    (chmod write bits are ACL no-ops there).
    """

    import os

    if os.name != "nt":
        path.chmod(0o777)

        class _Posix:
            def cleanup(self) -> None:
                path.chmod(0o700)

        return _Posix()

    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    everyone = ctypes.c_void_p()
    advapi32.ConvertStringSidToSidW("S-1-1-0", ctypes.byref(everyone))

    class _Trustee(ctypes.Structure):
        _fields_ = [
            ("pMultipleTrustee", ctypes.c_void_p),
            ("MultipleTrusteeOperation", wintypes.DWORD),
            ("TrusteeForm", wintypes.DWORD),
            ("TrusteeType", wintypes.DWORD),
            ("ptstrName", ctypes.c_void_p),
        ]

    class _ExplicitAccess(ctypes.Structure):
        _fields_ = [
            ("grfAccessPermissions", wintypes.DWORD),
            ("grfAccessMode", wintypes.DWORD),
            ("grfInheritance", wintypes.DWORD),
            ("Trustee", _Trustee),
        ]

    # Directory write set (FILE_GENERIC_WRITE) + inheritance to children.
    FILE_GENERIC_WRITE = 0x40000000 | 0x10000000 | 0x2 | 0x4 | 0x20 | 0x40
    entry = _ExplicitAccess()
    entry.grfAccessPermissions = FILE_GENERIC_WRITE
    entry.grfAccessMode = 1  # GRANT_ACCESS
    entry.grfInheritance = 0x3  # SUB_CONTAINERS_AND_OBJECTS_INHERIT
    entry.Trustee.TrusteeForm = 0  # TRUSTEE_IS_SID
    entry.Trustee.TrusteeType = 5  # TRUSTEE_IS_WELL_KNOWN_GROUP
    entry.Trustee.ptstrName = ctypes.cast(everyone, ctypes.c_void_p)

    merged = ctypes.c_void_p()
    advapi32.SetEntriesInAclW(
        1, ctypes.byref(entry), None, ctypes.byref(merged)
    )
    advapi32.SetNamedSecurityInfoW(
        ctypes.c_wchar_p(str(path)),
        1,  # SE_FILE_OBJECT
        4,  # DACL_SECURITY_INFORMATION
        None, None, merged, None,
    )

    class _Windows:
        def cleanup(self) -> None:
            if merged.value:
                kernel32.LocalFree(ctypes.c_void_p(merged.value))
            if everyone.value:
                kernel32.LocalFree(ctypes.c_void_p(everyone.value))

    return _Windows()


INERT_MODULE = """
import json
from pathlib import Path
marker = Path(__file__).parent / "executed.marker"
marker.write_text("executed", encoding="utf-8")

def avui_plugin(api):
    raise AssertionError("entrypoint must not run during inert snapshots")
"""


def _write_plugin(
    root: Path,
    *,
    package: str = "com.example.plugins",
    publisher: str = "example-labs",
    framework: str = ">=0.0.0",
    capabilities: list[str] | None = None,
    sha256: str | None = None,
    entries: list[dict[str, Any]] | None = None,
    source: str = PLUGIN_MODULE,
    manifest_name: str = "",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    directory = root / package
    directory.mkdir(parents=True, mode=0o700)
    module = directory / "plugin.py"
    # newline="" keeps the bytes identical to the hashed source: text-mode
    # translation would write CRLF on Windows and break the SHA-256 check.
    module.write_text(source, encoding="utf-8", newline="")
    module.chmod(0o600)
    if entries is None:
        entries = [
            {
                "name": "widget:com.example.greeting",
                "kind": "widgets",
                "summary": "Example greeting widget.",
                "configSchema": "avui:empty",
            },
            {
                "name": "provider:com.example.echo",
                "kind": "providers",
                "summary": "Example echo provider.",
                "capabilities": ["network.http"],
            },
        ]
    manifest: dict[str, Any] = {
        "schema": "avui.plugin-manifest/v1",
        "name": package,
        "version": "1.2.3",
        "publisher": publisher,
        "framework": framework,
        "module": "plugin.py",
        "entries": entries,
    }
    if capabilities is not None:
        manifest["capabilities"] = capabilities
    if sha256 is None:
        sha256 = hashlib.sha256(source.encode("utf-8")).hexdigest()
    if sha256:
        manifest["sha256"] = sha256
    path = directory / (manifest_name or f"{package}.avui-plugin.json")
    path.write_text(json.dumps(manifest), encoding="utf-8")
    path.chmod(0o600)
    return path


def _options(
    root: Path,
    *,
    package: str = "com.example.plugins",
    publisher: str = "example-labs",
    grants: frozenset[str] = frozenset({"plugins.load", "network.http"}),
    hardened: bool = False,
    explicit: tuple[Path, ...] = (),
    framework_version: str = "1.0.0",
) -> PluginDiscoveryOptions:
    return PluginDiscoveryOptions(
        (root,),
        frozenset({package}),
        frozenset({publisher}),
        grants,
        hardened=hardened,
        explicit_manifests=explicit,
        framework_version=framework_version,
    )


def _admission(**overrides: Any) -> RegistryAdmissionOptions:
    values: dict[str, Any] = {
        "framework_version": "1.0.0",
        "granted_capabilities": frozenset({"plugins.load", "network.http"}),
    }
    values.update(overrides)
    return RegistryAdmissionOptions(**values)


def test_bootstrap_loads_exact_module_and_registers_all_entries(
    tmp_path: Path,
) -> None:
    _write_plugin(tmp_path)
    manager = PluginManager(admission=_admission())
    report = manager.bootstrap(_options(tmp_path))
    assert report.rolled_back_plugins == ()
    assert [record.plugin.name for record in report.loaded] == [
        "com.example.plugins"
    ]
    assert set(report.registered_entries) == {
        "widget:com.example.greeting",
        "provider:com.example.echo",
    }
    assert report.diagnostics == ()
    # Origin inspection is deterministic and names the exact manifest.
    inspection = manager.inspection()
    assert inspection[0]["manifest"].endswith("com.example.plugins.avui-plugin.json")
    assert inspection[0]["entries"] == [
        "widget:com.example.greeting",
        "provider:com.example.echo",
    ]
    entry = manager.registry.entry("widget:com.example.greeting")
    assert entry.origin.package == "com.example.plugins"
    assert callable(entry.factory)
    # The exact module is retained by the manager only, never in sys.modules.
    module = manager.module_owner("com.example.plugins")
    assert module is not None and getattr(module, "calls", None) == ["entrypoint"]
    assert not any(key.startswith("_avui_plugin_") for key in sys.modules)
    manager.close()


def test_hardened_mode_loads_only_explicit_manifests(tmp_path: Path) -> None:
    manifest = _write_plugin(tmp_path)
    manager = PluginManager(admission=_admission())
    report = manager.bootstrap(_options(tmp_path, hardened=True))
    assert report.loaded == ()
    assert manager.registry.documents()["widgets"] == {}
    explicit = manager.bootstrap(
        _options(tmp_path, hardened=True, explicit=(manifest,))
    )
    assert len(explicit.loaded) == 1
    assert explicit.registered_entries == (
        "widget:com.example.greeting",
        "provider:com.example.echo",
    )
    manager.close()


def test_inert_catalog_snapshot_never_imports_or_executes(tmp_path: Path) -> None:
    _write_plugin(tmp_path, source=INERT_MODULE)
    manager = PluginManager(admission=_admission())
    catalog = manager.catalog(_options(tmp_path))
    names = [entry.entry_name for entry in catalog.entries]
    assert names == [
        "widget:com.example.greeting",
        "provider:com.example.echo",
    ]
    marker = tmp_path / "com.example.plugins" / "executed.marker"
    assert not marker.exists()
    assert not any(key.startswith("_avui_plugin_") for key in sys.modules)
    # The inert catalog is still complete metadata for doctor/inspection.
    document = catalog.to_document()
    assert document[0]["origin"]["package"] == "com.example.plugins"
    assert manager.registry.documents()["widgets"] == {}
    manager.close()


def test_out_of_process_claim_is_listed_in_catalog_and_refused_at_load(
    tmp_path: Path,
) -> None:
    entries = [
        {
            "name": "provider:com.example.bridge",
            "kind": "providers",
            "summary": "Bridge qualified for the deferred boundary.",
            "trustIsolation": "out-of-process-isolated",
        }
    ]
    _write_plugin(tmp_path, entries=entries)
    manager = PluginManager(admission=_admission())
    catalog = manager.catalog(_options(tmp_path))
    assert catalog.entries[0].loadable is False
    assert "ADR-0006" in catalog.entries[0].reason
    report = manager.bootstrap(_options(tmp_path))
    assert report.loaded == ()
    assert len(report.diagnostics) == 1
    assert report.rolled_back_plugins == ("com.example.plugins",)
    assert manager.registry.documents()["providers"] == {}
    manager.close()


def test_untrusted_or_ungranted_or_incompatible_metadata_is_refused(
    tmp_path: Path,
) -> None:
    _write_plugin(tmp_path)
    cases: list[tuple[PluginDiscoveryOptions, str]] = [
        (
            PluginDiscoveryOptions(
                (tmp_path,),
                frozenset(),
                frozenset({"example-labs"}),
                frozenset({"plugins.load", "network.http"}),
            ),
            "allowlist",
        ),
        (
            PluginDiscoveryOptions(
                (tmp_path,),
                frozenset({"com.example.plugins"}),
                frozenset(),
                frozenset({"plugins.load", "network.http"}),
            ),
            "trust decision",
        ),
        (
            PluginDiscoveryOptions(
                (tmp_path,),
                frozenset({"com.example.plugins"}),
                frozenset({"example-labs"}),
                frozenset({"plugins.load"}),
            ),
            "network.http",
        ),
    ]
    for options, expected in cases:
        manager = PluginManager(admission=_admission())
        report = manager.bootstrap(options)
        assert manager.registry.documents()["widgets"] == {}
        assert any(expected in item.message for item in report.diagnostics)
        manager.close()
    incompatible = tmp_path / "incompatible"
    _write_plugin(
        incompatible,
        package="com.example.pinned",
        framework=">=1.0.0 <2.0.0",
    )
    manager = PluginManager(admission=_admission())
    report = manager.bootstrap(
        _options(incompatible, package="com.example.pinned", framework_version="2.0.0")
    )
    assert report.loaded == ()
    assert any("excludes" in item.message for item in report.diagnostics)
    manager.close()


def test_world_writable_root_is_rejected(tmp_path: Path) -> None:
    _write_plugin(tmp_path)
    unsafe = make_dir_world_writable(tmp_path)
    try:
        manager = PluginManager(admission=_admission())
        report = manager.bootstrap(_options(tmp_path))
        assert report.loaded == ()
        assert any(
            "group- or world-writable" in item.message
            for item in report.diagnostics
        )
        manager.close()
    finally:
        unsafe.cleanup()


def test_plugin_entrypoint_failure_is_contained_and_wrapped(tmp_path: Path) -> None:
    hostile = """
def avui_plugin(api):
    raise RuntimeError("plugin load exploded")
"""
    _write_plugin(tmp_path, source=hostile)
    manager = PluginManager(admission=_admission())
    report = manager.bootstrap(_options(tmp_path))
    assert manager.registry.documents()["widgets"] == {}
    assert report.rolled_back_plugins == ("com.example.plugins",)
    assert any(
        "plugin load exploded" in item.message for item in report.diagnostics
    )
    # Bounded diagnostics: raw multi-line exception text is collapsed.
    assert all("\n" not in item.message for item in report.diagnostics)
    manager.close()


def test_required_plugin_failure_rolls_back_the_whole_batch(tmp_path: Path) -> None:
    _write_plugin(tmp_path / "first", package="com.example.first")
    _write_plugin(
        tmp_path / "second",
        package="com.example.required",
        source="""
def avui_plugin(api):
    api.register("widget:com.example.half", lambda config: "half")
    raise RuntimeError("second plugin exploded after partial registration")
""",
        entries=[
            {
                "name": "widget:com.example.half",
                "kind": "widgets",
                "summary": "Partial registration probe.",
            },
            {
                "name": "widget:com.example.late",
                "kind": "widgets",
                "summary": "Never registered.",
            },
        ],
    )
    options = PluginDiscoveryOptions(
        (tmp_path / "first", tmp_path / "second"),
        frozenset({"com.example.first", "com.example.required"}),
        frozenset({"example-labs"}),
        frozenset({"plugins.load"}),
        required_plugins=frozenset({"com.example.required"}),
    )
    manager = PluginManager(
        admission=_admission(
            granted_capabilities=frozenset({"plugins.load", "network.http"})
        )
    )
    with pytest.raises(PluginError) as error:
        manager.bootstrap(options)
    assert error.value.__cause__ is not None
    assert error.value.context["origin"]["package"] == "com.example.required"
    # Whole-batch rollback: the earlier successful plugin left no entries.
    assert manager.registry.documents()["widgets"] == {}
    manager.close()


def test_duplicate_across_plugins_is_rejected_with_both_origins(
    tmp_path: Path,
) -> None:
    _write_plugin(tmp_path / "one", package="com.example.one")
    _write_plugin(
        tmp_path / "two",
        package="com.example.two",
        source="""
def avui_plugin(api):
    api.register("widget:com.example.greeting", lambda config: "conflict")
""",
        entries=[
            {
                "name": "widget:com.example.greeting",
                "kind": "widgets",
                "summary": "Conflicting duplicate.",
            }
        ],
    )
    options = PluginDiscoveryOptions(
        (tmp_path / "one", tmp_path / "two"),
        frozenset({"com.example.one", "com.example.two"}),
        frozenset({"example-labs"}),
        frozenset({"plugins.load", "network.http"}),
    )
    manager = PluginManager(
        admission=_admission(
            granted_capabilities=frozenset({"plugins.load", "network.http"})
        )
    )
    report = manager.bootstrap(options)
    rejection = next(
        item for item in report.diagnostics if item.code == "bootstrap.plugin"
    )
    context = rejection.context or {}
    assert context["existing_origin"]["package"] == "com.example.one"
    assert context["incoming_origin"]["package"] == "com.example.two"
    assert report.rolled_back_plugins == ("com.example.two",)
    entry = manager.registry.entry("widget:com.example.greeting")
    assert entry.origin.package == "com.example.one"
    manager.close()


def test_programmatic_registration_admission_and_capability_truth(
    tmp_path: Path,
) -> None:
    manager = PluginManager(admission=_admission(known_config_schemas=frozenset(
        {"avui.widget.greeting/v1"}
    )))
    document = {
        "schema": "avui.registry-entry/v1",
        "kind": "widgets",
        "name": "widget:host.greeting",
        "version": "1.0.0",
        "framework": ">=0.0.0",
        "capabilities": [],
        "origin": {"package": "host.app", "publisher": "Host", "path": "host"},
        "configSchema": "avui.widget.greeting/v1",
        "factoryStatus": "in-process",
        "apiStability": "stable",
        "trustIsolation": "in-process-trusted",
        "priority": 0,
        "summary": "Host greeting widget.",
        "status": "active",
    }
    result = manager.register_entry(document, lambda config: "greeting")
    assert result.outcome.value == "registered"
    unknown = {**document, "configSchema": "avui.widget.unknown/v1",
               "name": "widget:host.unknown"}
    with pytest.raises(PluginError) as error:
        manager.register_entry(unknown, lambda config: None)
    assert error.value.context["rule"] == "config-schema-known"
    # Capability truth: an in-process declaration without a factory refuses.
    with pytest.raises(PluginError):
        manager.register_entry({**document, "name": "widget:host.nofactory"})
    manager.close()


def test_close_releases_module_and_factory_owners(tmp_path: Path) -> None:
    _write_plugin(tmp_path)
    manager = PluginManager(admission=_admission())
    manager.bootstrap(_options(tmp_path))
    module = manager.module_owner("com.example.plugins")
    assert module is not None
    reference = weakref.ref(module)
    registry = manager.registry
    entry = registry.entry("widget:com.example.greeting")
    assert callable(entry.factory)
    manager.close()
    assert registry.entry("widget:com.example.greeting").factory is None
    del module
    import gc

    gc.collect()
    # The manager held the only module owner; closing released it.
    assert reference() is None
    with pytest.raises(PluginError):
        manager.bootstrap(_options(tmp_path))


def test_status_quarantine_is_visible_and_truthful(tmp_path: Path) -> None:
    _write_plugin(tmp_path)
    manager = PluginManager(admission=_admission())
    manager.bootstrap(_options(tmp_path))
    manager.set_status("widget:com.example.greeting", PluginStatus.QUARANTINED)
    assert manager.status("widget:com.example.greeting") is PluginStatus.QUARANTINED
    snapshot = manager.snapshot()
    assert snapshot["statuses"]["widget:com.example.greeting"] == "quarantined"
    assert "widget:com.example.greeting" in snapshot["documents"]["widgets"]
    with pytest.raises(PluginError):
        manager.set_status("widget:com.example.missing", PluginStatus.DISABLED)
    manager.close()


def test_module_sha256_mismatch_is_refused(tmp_path: Path) -> None:
    _write_plugin(tmp_path, sha256="0" * 64)
    manager = PluginManager(admission=_admission())
    report = manager.bootstrap(_options(tmp_path))
    assert report.loaded == ()
    assert any("SHA-256" in item.message for item in report.diagnostics)
    manager.close()


def test_unified_registry_default_constructs_without_globals() -> None:
    manager = PluginManager()
    assert isinstance(manager.registry, UnifiedPluginRegistry)
    manager.close()
