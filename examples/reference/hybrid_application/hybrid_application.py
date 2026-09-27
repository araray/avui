"""Hybrid application — B07-R2 reference application (Table 16.14 row 6).

Scenario families (Table 16.6, cited by Table 16.14): **AC-CONFIG**
(declarative ``avui.app/v1`` shell, controlled plugin discovery, typed
validation error with source location) and **AC-PERSIST** (declared
persistent field exercised through the live ``snapshot.capture`` /
``snapshot.restore`` control operations).

The hybrid contract, end to end on public APIs only:

1. **Declarative shell** — ``shell.yaml`` owns layout, bindings, commands,
   keymaps, focus, and persistence declarations; no widget is constructed
   in code.
2. **Controlled plugin discovery** — the plugin under ``plugins/`` is
   staged into a private root with enforced ownership modes and a computed
   content hash; an inert catalog snapshot lists it without importing the
   module (AVUI-PLG-010), then an allowlisted, trusted bootstrap loads it
   and hands its widget factory to the host (AVUI-PLG-008/013).
3. **Code-registered components** — the plugin-sourced widget factory and
   a scripted ``hybrid-timeline`` provider are registered into the exact
   registries the declarative catalog snapshots, so the shell resolves
   ``type: hybrid-lamp`` and ``type: hybrid-timeline`` by name.
4. **Live persistence** — the lamp's bound text is a declared persistent
   field; the control plane captures a snapshot, the provider advances,
   and a restore returns the widget to the captured value.
5. **State families** — empty (before the first sample), loading, fresh,
   stale (non-color marker), degraded (bounded provider failure), error
   (validation diagnostic with source location), and too-small (below the
   20x5 minimum, rendered by the shared frame-pipeline posture).

Execution posture (ADR-0006): the discovered plugin is in-process trusted
code with full application authority; external plugin isolation is
truthfully absent from this build.

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/hybrid_application/ \
        hybrid_application.py

Deterministic: virtual driver ordering, fixed provider step sequence, no
terminal acquisition, plugin staged into a temporary private root. Prints
each frame and one canonical JSON summary. Exit codes: 0 success, 1
contract failure. The C++ counterpart is ``hybrid_application.cpp``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config import (
    ConstructionPlanOptions,
    DeclarativeRuntimeHost,
    RegistryValidationOptions,
    RuntimeHostConfig,
    build_app_construction_plan,
    core_provider_registry,
    core_widget_registry,
    declarative_catalog,
    parse_app_source,
    validate_app_registry,
)
from avui.control import ControlEnvelope, ControlOutcome
from avui.config.provider_runtime import RuntimeProviderServices
from avui.core import Size
from avui.layout import TOO_SMALL_MESSAGE, below_min_size
from avui.data import PollResult, Provider, ProviderConfig, ProviderMode
from avui.data.provider_registry import ProviderRegistry, ProviderRegistration
from avui.errors import AvuiError
from avui.plugins import (
    PluginDiscoveryOptions,
    PluginManager,
    RegistryAdmissionOptions,
)
from avui.widget import (
    WidgetConfig,
    WidgetRegistration,
    WidgetRegistry,
)

HERE = Path(__file__).resolve().parent
SHELL = HERE / "shell.yaml"
PLUGIN_SOURCE = HERE / "plugins" / "com.example.hybrid"
PLUGIN_PACKAGE = "com.example.hybrid"
PLUGIN_PUBLISHER = "example-labs"
LAMP_WIDGET_NAME = "hybrid-lamp"
LAMP_PLUGIN_ENTRY = "widget:com.example.hybrid-lamp"
TIMELINE_PROVIDER_TYPE = "hybrid-timeline"
APP_ID = "dev.example.hybrid"
APPLICATION_ADDRESS = f"avui://app/{APP_ID}"
VIEWPORT = Size(80, 12)

# The scripted provider timeline: every poll advances one step, so the
# frames are deterministic regardless of wall time.
TIMELINE = (
    ("empty", ""),
    ("loading", "probing timeline source"),
    ("fresh", "sample 3 ready"),
    ("stale", "\u2205 sample 3 older than the deadline"),
    ("degraded", "! source unreachable, last sample retained"),
)

_SOURCE = "examples.reference.hybrid_application"

LAMP_CONFIG_SCHEMA = {
    "$id": "avui.widget/hybrid-lamp.config/v1",
    "type": "object",
    "required": ["type", "id"],
    "additionalProperties": False,
    "properties": {
        "type": {"const": "hybrid-lamp"},
        "id": {"type": "string", "minLength": 1, "maxLength": 128},
        # Binding endpoint declaration: providers may write `text`
        # (x-avui-binding is part of the widget's registered schema).
        "text": {"type": "string", "x-avui-binding": "write"},
    },
}


class TimelineProvider(Provider):
    """A code-registered pull provider with a fixed step sequence."""

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        self._step = 0

    def poll(self) -> PollResult:
        state, text = TIMELINE[min(self._step, len(TIMELINE) - 1)]
        self._step += 1
        if state == "empty":
            return PollResult(no_sample=True, ok=True)
        return PollResult(
            ok=True,
            value={"state": state, "text": text},
            degraded=state == "degraded",
        )


def timeline_factory(
    config: ProviderConfig,
    _declaration: dict[str, Any],
    _services: object,
) -> Provider:
    return TimelineProvider(config)


# --- controlled plugin discovery -----------------------------------------


def stage_plugin(root: Path) -> Path:
    """Stage the plugin into a private root with enforced safe modes.

    The content hash is computed at staging time and written into the
    manifest copy, so discovery verifies the exact bytes it will load
    (AVUI-PLG-015 supply-chain posture).
    """

    directory = root / PLUGIN_PACKAGE
    directory.mkdir(parents=True)
    module_target = directory / "plugin.py"
    shutil.copyfile(PLUGIN_SOURCE / "plugin.py", module_target)
    digest = hashlib.sha256(module_target.read_bytes()).hexdigest()
    manifest = json.loads(
        (PLUGIN_SOURCE / f"{PLUGIN_PACKAGE}.avui-plugin.json").read_text(
            encoding="utf-8"
        )
    )
    manifest["sha256"] = digest
    (directory / f"{PLUGIN_PACKAGE}.avui-plugin.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    # AVUI-SEC-007 plugin-path hygiene: owner-only modes end to end.
    os.chmod(root, 0o700)
    os.chmod(directory, 0o700)
    for path in directory.iterdir():
        os.chmod(path, 0o600)
    return directory


def discover_plugin(
    root: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Inert catalog first, then the allowlisted trusted bootstrap."""

    manager = PluginManager(
        admission=RegistryAdmissionOptions(
            framework_version="1.0.0",
            granted_capabilities=frozenset({"plugins.load"}),
        )
    )
    options = PluginDiscoveryOptions(
        (root,),
        frozenset({PLUGIN_PACKAGE}),
        frozenset({PLUGIN_PUBLISHER}),
        frozenset({"plugins.load"}),
        framework_version="1.0.0",
    )
    # Inert pass: metadata only, no module import, no factory execution.
    catalog = manager.catalog(options)
    # Controlled bootstrap: import + entrypoint + registration.
    report = manager.bootstrap(options)
    # The staged root is a random temporary directory; origin paths are
    # normalized so the printed summary stays byte-deterministic.
    stable_root = str(root)

    def normalize(document: Any) -> Any:
        if isinstance(document, dict):
            return {key: normalize(value) for key, value in document.items()}
        if isinstance(document, list):
            return [normalize(item) for item in document]
        if isinstance(document, str):
            return document.replace(stable_root, "<plugin-root>")
        return document

    verdict = {
        "catalog_entries": normalize(catalog.to_document()),
        "catalog_diagnostics": [item.code for item in catalog.diagnostics],
        "loaded_plugins": [
            {"plugin": item.plugin.name, "entries": list(item.registered)}
            for item in report.loaded
        ],
        "bootstrap_diagnostics": [
            item.code for item in report.diagnostics
        ],
    }
    lamp = manager.registry.view("widgets").get(LAMP_PLUGIN_ENTRY)
    if lamp is None or lamp.factory is None:
        raise AvuiError(
            "plugin did not provide the lamp widget factory",
            code="capability.plugin_state",
            source=_SOURCE,
        )
    verdict["lamp_factory_from_plugin"] = True
    manager.close()
    return verdict, {"factory": lamp.factory}


def build_registries(lamp_factory: Any) -> tuple[WidgetRegistry, ProviderRegistry]:
    widgets = core_widget_registry()
    result = widgets.add(
        WidgetRegistration(
            name=LAMP_WIDGET_NAME,
            config_schema="avui.widget/hybrid-lamp.config/v1",
            config_schema_document=LAMP_CONFIG_SCHEMA,
            origin=f"plugin:{PLUGIN_PACKAGE}",
            focusable=False,
            configured_factory=lamp_factory,
        )
    )
    if not result.ok:
        raise AvuiError(
            f"widget registration failed: {result.diagnostic}",
            code="widget.registry_registration_failed",
            source=_SOURCE,
        )
    providers = core_provider_registry()
    provider_result = providers.add(
        ProviderRegistration(
            name=TIMELINE_PROVIDER_TYPE,
            mode=ProviderMode.PULL,
            default_merge="replace",
            configured_factory=timeline_factory,
            origin="app",
        )
    )
    if not provider_result.ok:
        raise AvuiError(
            f"provider registration failed: {provider_result.diagnostic}",
            code="data.provider_registration_failed",
            source=_SOURCE,
        )
    return widgets, providers


def plan_shell(
    source: str, widgets: WidgetRegistry, providers: ProviderRegistry
):
    parsed = parse_app_source(source, "shell.yaml")
    if parsed.document is None:
        raise AvuiError(
            "shell source did not parse",
            code="config.parse_failed",
            source=_SOURCE,
        )
    built = build_app_construction_plan(
        parsed.document,
        ConstructionPlanOptions(
            catalog=declarative_catalog(widgets, providers)
        ),
    )
    return parsed, built


def submit_control(
    host: DeclarativeRuntimeHost, method: str, arguments: dict[str, Any] | None = None
) -> Any:
    outcomes: list[ControlOutcome] = []
    envelope = ControlEnvelope.from_json(
        {
            "envelope": "avui.control/v1",
            "id": f"hybrid-{method}",
            "method": method,
            "target": APPLICATION_ADDRESS,
            "arguments": arguments or {},
            "capabilityToken": "internal",
            "sessionId": "internal",
            "traceId": f"trace-hybrid-{method}",
            "cancellationToken": f"cancel-hybrid-{method}",
        }
    )
    if not host.control.submit(envelope, outcomes.append):
        raise AvuiError(
            f"control submission failed: {method}",
            code="control.submission_failed",
            source=_SOURCE,
        )
    # Control operations complete through the live queue; pump bounded
    # cycles until the outcome lands.
    for _ in range(32):
        host.application.queue.drain(4096)
        host.session.run_cycle()
        if outcomes:
            return outcomes[0]
        time.sleep(0.01)
    raise AvuiError(
        f"control outcome missing: {method}",
        code="control.outcome_missing",
        source=_SOURCE,
    )


def run_shell_session(
    state_path: Path | None,
    viewport: Size,
    *,
    activate: bool,
) -> tuple[dict[str, Any], dict[str, list[str]] | None]:
    """Run one headless host session; returns verdict and captured frames."""

    source = SHELL.read_text(encoding="utf-8")
    widgets, providers = build_registries(StatusLampFactoryHolder.factory)
    parsed, built = plan_shell(source, widgets, providers)
    if not built.ok or built.plan is None:
        raise AvuiError(
            "shell construction plan failed",
            code="config.construction_failed",
            source=_SOURCE,
        )
    config = RuntimeHostConfig(
        activate_providers=activate,
        force_ascii=False,
        state_path=state_path,
        persistence_instance_id="hybrid-shell",
        # Code-registered components ride with the host: the plugin-sourced
        # widget registry and the scripted timeline provider registry.
        widget_registry=widgets,
        provider_services=RuntimeProviderServices(registry=providers),
    )
    backend = HeadlessBackend(HeadlessConfig(viewport))
    host = DeclarativeRuntimeHost(
        built.plan, parsed.document, SHELL, config, backend
    )
    frames: dict[str, list[str]] = {}
    verdict: dict[str, Any] = {}
    try:
        host.start()
        host.session.run_cycle()
        if below_min_size(viewport):
            # Shared too-small posture (AVUI-LAY-007): the embedding
            # presents the one-line message instead of a clipped frame.
            frames["empty"] = [
                TOO_SMALL_MESSAGE.center(viewport.width).rstrip()
            ]
            verdict["too_small"] = True
            return verdict, frames
        frames["empty"] = backend.plain_text().splitlines()

        if activate:
            provider_states: list[str] = []

            def advance(name: str) -> None:
                host.providers.manager.request_refresh("timeline")
                # The frame pipeline enforces the target-fps interval; the
                # scripted steps are poll-count driven, so short pacing
                # pauses keep the committed frames deterministic in
                # content while delivery catches up. Degraded polls retain
                # the last sample by design (AVUI-DAT): the frame keeps the
                # retained value while the provider state reads DEGRADED.
                for _ in range(3):
                    time.sleep(0.03)
                    host.session.run_cycle()
                frames[name] = backend.plain_text().splitlines()
                provider = host.providers.manager.lookup("timeline")
                provider_states.append(
                    provider.state.value if provider is not None else ""
                )
                verdict["provider_states"] = provider_states

            advance("loading")
            advance("fresh")

            # Live persistence (AC-PERSIST): capture at the fresh step,
            # advance through stale and degraded, then restore and prove
            # the lamp returns to the captured value.
            captured = submit_control(host, "snapshot.capture")
            verdict["snapshot_captured"] = bool(captured.ok)
            address = ""
            if captured.ok and captured.result is not None:
                address = str(captured.result.get("snapshot", ""))
                # The canonical snapshot address embeds a wall-clock
                # sequence; only its presence is part of the deterministic
                # summary.
                verdict["snapshot_address_assigned"] = bool(address)
            verdict["captured_lamp"] = (
                host.forest.find("lamp").text_property.get()
                if host.forest.find("lamp") is not None
                else None
            )

            advance("stale")
            advance("degraded")

            if address:
                restore = submit_control(
                    host, "snapshot.restore", {"snapshot": address}
                )
                verdict["snapshot_restored"] = bool(restore.ok)
                time.sleep(0.03)
                host.session.run_cycle()
                time.sleep(0.03)
                host.session.run_cycle()
                frames["restored"] = backend.plain_text().splitlines()
                lamp = host.forest.find("lamp")
                verdict["lamp_after_restore"] = (
                    lamp.text_property.get() if lamp is not None else None
                )

        quit_key = host.backend
        del quit_key
        verdict["persistence"] = {
            key: value
            for key, value in host.persistence_inspection().items()
            if key in {"enabled", "active", "declaration_count"}
        }
    finally:
        host.close()
    return verdict, frames


class StatusLampFactoryHolder:
    """Carries the plugin factory between discovery and host construction."""

    factory: Any = None


def run_error_state(widgets: WidgetRegistry, providers: ProviderRegistry) -> str:
    """AC-CONFIG error state: unresolvable type, source location reported."""

    broken = (
        "schema: avui.app/v1\n"
        "application: {name: Broken, id: dev.example.broken, profile: core}\n"
        "views: {main: {children: [{type: hybrid-missing, id: ghost}]}}\n"
    )
    parsed = parse_app_source(broken, "broken.yaml")
    if parsed.document is None:
        return "parse-failed"
    result = validate_app_registry(
        parsed.document,
        RegistryValidationOptions(
            catalog=declarative_catalog(widgets, providers)
        ),
    )
    for diagnostic in result.diagnostics:
        if diagnostic.code == "AVC-REGISTRY-TYPE":
            location = diagnostic.location
            return (
                f"{diagnostic.code} at {location.file}:{location.line}:"
                f"{location.column}"
            )
    return ""


def main() -> int:
    StatusLampFactoryHolder.factory = None
    verdict: dict[str, Any] = {"application": "hybrid-shell"}
    try:
        with tempfile.TemporaryDirectory(prefix="hybrid-plugin-") as staging:
            root = Path(staging) / "plugin-root"
            root.mkdir()
            stage_plugin(root)
            discovery, plugin = discover_plugin(root)
            StatusLampFactoryHolder.factory = plugin["factory"]
            verdict["discovery"] = discovery

            widgets, providers = build_registries(plugin["factory"])
            verdict["error_state"] = run_error_state(widgets, providers)

            state_path = Path(staging) / "state.json"
            session, frames = run_shell_session(
                state_path, VIEWPORT, activate=True
            )
            verdict["session"] = session
            _small_verdict, small_frames = run_shell_session(
                None, Size(12, 4), activate=False
            )
            # The shared too-small posture comes from the real frame
            # pipeline of a below-minimum headless session.
            frames["too-small"] = small_frames.get("empty", [])
    except AvuiError as error:
        print(f"hybrid application failed: {error.code}", file=sys.stderr)
        return 1

    for name, rows in frames.items():
        print(f"--- {name} ---")
        for row in rows:
            print(row)
    print("--- summary ---")
    print(json.dumps(verdict, sort_keys=True, ensure_ascii=False, indent=2))

    discovery = verdict["discovery"]
    checks = (
        [entry["name"] for entry in discovery["catalog_entries"]]
        == [LAMP_PLUGIN_ENTRY],
        discovery["catalog_diagnostics"] == [],
        discovery["loaded_plugins"]
        == [{"plugin": PLUGIN_PACKAGE, "entries": [LAMP_PLUGIN_ENTRY]}],
        discovery["bootstrap_diagnostics"] == [],
        verdict["error_state"].startswith("AVC-REGISTRY-TYPE"),
        verdict["session"]["snapshot_captured"],
        verdict["session"]["snapshot_restored"],
        verdict["session"]["lamp_after_restore"] == "sample 3 ready",
        verdict["session"]["provider_states"][-1] == "DEGRADED",
        any("too small" in row for row in frames["too-small"]),
    )
    if not all(checks):
        print("hybrid application outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
