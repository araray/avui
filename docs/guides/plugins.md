# Plugins, registries, and dependency injection guide

[![Loading trusted extensions](../assets/diagrams/plugin.svg)](../assets/diagrams/plugin.png)

This guide documents AVUI's extensibility machinery: the nine typed
registries, the registry-entry contract, controlled discovery, plugin trust,
lifecycle hooks, and the dependency-injection container.

Companion guides: [persistence.md](persistence.md) for how widget
registrations declare persisted state, [security.md](security.md) for the
trust model that gates plugin loading, [migration.md](migration.md) for how
legacy serialized callables are handled (they never become plugins
automatically).

## The nine registry kinds

All extensibility flows through typed registries — one per extension kind.
The kind names and their entry-name prefixes (frozen in
`avui.plugins.entries.KINDS`):

| Registry kind | Entry-name prefix | Example entry name |
| --- | --- | --- |
| `widgets` | `widget:` | `widget:com.example.greeting` |
| `providers` | `provider:` | `provider:com.example.echo` |
| `commands` | `command:` | `command:com.example.batch` |
| `transforms` | `transform:` | `transform:com.example.ceil` |
| `themes` | `theme:` | `theme:com.example.dark` |
| `backends` | `backend:` | `backend:com.example.fb` |
| `serializers` | `serializer:` | `serializer:com.example.cbor` |
| `config-extensions` | `config-extension:` | `config-extension:com.example.shapes` |
| `dev-tools` | `devtool:` | `devtool:com.example.lint` |

Declarative documents reference registered names only. An unresolvable name
is a validation error carrying a source location, never an attempted import —
a YAML document can never cause code to load.

Names follow a reverse-domain convention so third parties can publish without
a central authority: framework built-ins use short names within the kind
namespace (origin `avui-core`); third-party entries qualify the name segment
(`widget:com.acme.sparkline`). Registries enforce uniqueness per Application
but accept any grammatical name; `doctor` lints non-conforming third-party
names as warnings.

## The registry-entry contract

Every registered entry conforms to one frozen document contract
(`avui.registry-entry/v1`). The closed member set (from the validator):

required: `schema`, `kind`, `name`, `version`, `framework`, `capabilities`,
`origin`, `configSchema`, `factoryStatus`, `apiStability`, `trustIsolation`,
`priority`, `summary`, `status`; optional: `overrideAcknowledged`,
`deprecation`. Members that would spell a serialized factory (`factory`,
`factoryRef`, `factoryModule`, `factoryFunction`) are rejected outright —
factory references are in-code callables carried on the Python/C++ objects
and are never serialized.

Key fields:

| Field | Meaning |
| --- | --- |
| `name` | Namespaced, unique per registry per Application, independent of implementation class names. |
| `version` | SemVer version of the entry itself; surfaced in diagnostics, `doctor`, and the SBOM. |
| `framework` | SemVer range of compatible framework versions, checked at load before terminal mode. |
| `capabilities` | Declared capability requirements (e.g. `network.http`, `process.execute`), checked against the active trust stance before instantiation. |
| `origin` | Supply-chain metadata: `{package, publisher, path-or-uri, hash?}`. Content hashes are optional (sha256); signature verification is intentionally outside core. |
| `configSchema` | Schema id validating the entry's declarative configuration fragment; entries with no configuration register `avui:empty`. |
| `factoryStatus` | `in-process` (carries a callable) or `inert` (metadata-only). |
| `apiStability` | `stable` / `provisional` / `internal`. |
| `trustIsolation` | `in-process-trusted` for real plugins. The value `out-of-process-isolated` is reserved by ADR-0006 and is a *qualification claim, not an executable capability*: loading an entry that claims it is a registration error naming the entry, its origin, and the reason. |
| `status` | Lifecycle status of the entry (`active`, `deprecated`, …). |

Widget registrations additionally carry the ADR-0004 persisted-state
metadata (`persisted_fields`, `state_version`, `minimum_state_version`,
`state_migrations`) consulted by snapshot capture, migration lookup, and
restore planning without executing factories.

## Registration rules

Registration is explicit and fail-fast:

- Registering a name already present fails with an error naming **both**
  origins (existing and incoming), unless the caller passes an explicit
  override.
- An override is never silent: it emits a diagnostic identifying the replaced
  and replacing entries (name, version, origin), and runtime overrides under
  the standalone runner are recorded in the operator audit log.
- Built-in framework entries are ordinary registry occupants (origin
  `avui-core`, registered at Application construction), so an application can
  deliberately replace a built-in through the same diagnosed override path.
- All registration, validation, and compatibility checking completes before
  the backend enters raw/alternate-screen mode, so a registration failure is
  reported on a pristine terminal.

## A complete plugin, built and loaded

A plugin is a directory containing one JSON manifest and one Python module.
The manifest names the package, its version and publisher, the framework
range, the module file, and the entries it intends to register:

`~/plugins/com.example.greet/com.example.greet.avui-plugin.json`

```json
{
  "schema": "avui.plugin-manifest/v1",
  "name": "com.example.greet",
  "version": "1.0.0",
  "publisher": "example-labs",
  "framework": ">=0.0.0",
  "module": "plugin.py",
  "entries": [
    {
      "name": "widget:com.example.greeting",
      "kind": "widgets",
      "summary": "Example greeting widget.",
      "configSchema": "avui:empty"
    }
  ]
}
```

`~/plugins/com.example.greet/plugin.py`

```python
def avui_plugin(api):
    api.register("widget:com.example.greeting", lambda options: None)
```

The entrypoint contract is `avui_plugin(api)`. The `api` object accepts
exactly the manifest-declared names, exactly once each, each with a callable
factory; anything else is a structured registration error naming the plugin
origin. The module is loaded only from the manifest-declared file (never via
ambient import paths) and is never registered in `sys.modules`.

Hygiene matters and is enforced: the manifest and module must be owner-
controlled. Verified failure with a world-writable artifact:

```
discovery.manifest | plugin artifact is group- or world-writable | …avui-plugin.json
```

After `chmod 700` on the directory and `chmod 600` on the files, loading
through the application-scoped manager succeeds (verified):

```python
from pathlib import Path
from avui.plugins import PluginManager, PluginDiscoveryOptions

manager = PluginManager()
report = manager.bootstrap(
    PluginDiscoveryOptions(
        roots=(Path.home() / "plugins",),
        allowlist=frozenset({"com.example.greet"}),
        trusted_plugins=frozenset({"com.example.greet"}),
    )
)
print([r.plugin.name for r in report.loaded])     # ['com.example.greet']
print(report.registered_entries)                  # ('widget:com.example.greeting',)
entry = manager.registry.view("widgets").get("widget:com.example.greeting")
print(entry.version, entry.factory_status.value)  # 1.0.0 in-process
manager.close()
```

`PluginManager.bootstrap` is one bounded batch: discovery, module load,
entrypoint invocation, admission, and registration. A plugin that fails to
load is rolled back and reported in `BootstrapReport.diagnostics`; if the
plugin was declared *required*, the whole batch rolls back with a structured
error and nothing from it remains registered.

## Controlled discovery

Discovery is allowlisted, never ambient (`avui.plugins.discovery`):

- Roots come only from `--plugin-path` (or application-declared roots).
  There is no scan of ambient search paths — the options object has no
  ambient-scan option by design.
- The allowlist filters by plugin name; `trusted_plugins` records the
  explicit trust decision per plugin; `granted_capabilities` admits the
  `plugins.load` capability (plus any capabilities the plugin's entries
  require, e.g. `network.http`).
- Hardened mode (`--hardened-plugins`) disables root discovery entirely:
  only programmatically registered entries and explicitly enumerated
  manifest files (`explicit_manifests`) load.
- Manifests are strict JSON with a closed member set
  (`schema, name, version, publisher, framework, module, entries`, optional
  `capabilities, sha256`), a byte bound, and safe-path checks (no symlink
  escape from the root, no world-writable directories or files in the chain).
- Reading a manifest performs no import. `PluginManager.catalog(options)`
  produces an inert listing (`CatalogSnapshot`) of what *would* load without
  executing anything.

`doctor --plugin-path DIR` is the quickest hygiene check. Verified output
with a healthy, owner-controlled directory:

```
$ avui doctor --plugin-path ~/plugins
[ok] plugins.hygiene: all configured plugin paths are hygienic
  details: {"paths":[{"directory":true,"exists":true,"group_or_world_writable":false,
            "healthy":true,"path":"/home/example/plugins","readable":true,"searchable":true}]}
```

and with no paths configured: `[not-configured] plugins.hygiene: no plugin
paths are configured`, remediation "pass --plugin-path only for
user-controlled plugin directories".

## Trust model

In-process plugins are **trusted code** executing with the full authority of
the application, exactly like application code. AVUI is a UI framework, not a
sandbox; the controls are front-loaded — discovery allowlists, hardened mode,
declared capabilities checked against the trust stance, version-range gating —
not runtime confinement. Loading a plugin requires an explicit trust decision
(the `trusted_plugins` set above, or the documented CLI trust posture; see
[security.md](security.md)).

Supply-chain metadata makes trust auditable: every entry records origin and
version, surfaced in `doctor` and inspection output; content hashes are
optional; signature verification is deliberately outside core. Released
artifacts ship an SBOM (SPDX 2.3 JSON — `python/avui/avui.spdx.json`) and the
dependency registry `dependencies.toml` (schema
`avui.dependency-registry/v1`, validated by
`python scripts/dependency_registry.py validate`) records purpose, version
range, license review, and security-update policy for every framework
dependency.

An external (out-of-process) plugin protocol is preserved as a design
constraint but its specification is deferred (ADR-0006): registry metadata is
already sufficient to route a factory through the framed-envelope/`avui-host`
machinery, so a future isolated-plugin capability needs no registry schema
change. Until then the reserved `out-of-process-isolated` classification is
refused at registration, and the capability profile advertises the absence.

## Lifecycle hooks

Plugins participate in the application lifecycle through hooks scoped to the
Application — not process-global — so coexisting Applications run independent
plugin lifecycles. The six hooks, in order (`avui.plugins.lifecycle`):

| Hook | Invoked when | On failure |
| --- | --- | --- |
| `on_register` | Entry added to a registry | Registration rejected; error names plugin origin. |
| `on_validate` | Configuration validated against the entry's schema | Accumulated as a validation error with source location. |
| `on_compat_check` | Framework-range check, before terminal mode | Load refused with diagnostic; terminal untouched. |
| `on_app_start` | Application startup, after tree construction | Plugin disabled with a diagnostic; application continues unless the plugin was declared required. |
| `on_reload` | Theme/style hot reload or a validated `config.reload` | Reload rejected for that plugin's contributions; prior state retained. |
| `on_app_stop` | Application shutdown, inside the graceful-shutdown budget | Logged; shutdown continues; the hook runs under the shutdown deadline. |

Ordinary hook failures are contained at this boundary; process-fatal
exceptions propagate untouched. The coordinator bounds targets (default 256)
and hook time (default 30 s) with a cancellation probe.

## Dependency injection

Framework dependencies are injectable services, not hard-wired singletons:
clock, diagnostics sink, scheduler, worker executors, filesystem, HTTP
client, secrets provider, and application-defined services. Every injectable
service has a test double, which is what makes headless determinism (fake
clock, virtual filesystem) and offline conformance possible without
monkey-patching.

Five scopes (`avui.plugins.container.ServiceScope`), widest to narrowest:
`process`, `application`, `view`, `widget`, `command`. Verified minimal
container:

```python
from avui.plugins.container import (
    ServiceContainer, ServiceKey, ServiceRegistration, ServiceScope,
)

class Clock:
    def now(self): return 42

root = ServiceContainer(ServiceScope.PROCESS, "process")
root.register(ServiceRegistration(
    key=ServiceKey("clock"),
    scope=ServiceScope.PROCESS,
    factory=lambda resolver: Clock(),
    disposer=lambda instance: print("disposed clock"),
    summary="process-wide clock",
))
app = root.create_child(ServiceScope.APPLICATION, "application")
print(app.resolve("clock").now())   # 42
app.close()
root.close()                        # prints: disposed clock
```

Two invariants keep the container predictable:

- **Disposal is deterministic.** When a scope closes, its services are
  disposed in exact reverse order of construction, so a service can rely on
  its dependencies still being alive during its own teardown. Child scopes
  close before the parents that constructed them (the example disposes on
  `root.close()` because the clock is process-scoped).
- **Cycles are construction errors.** The container builds the dependency
  graph at resolution time; a cycle fails with an error naming the full cycle
  path, never a deadlock or a partially constructed service.

Duplicate registration fails naming both summaries; `override=True` replaces
the registration deliberately and returns a `ServiceOverrideDiagnostic`
(never silent), applying to future constructions only. Containers can attach
their teardown to a runtime scope (`attach_to_scope`) so cleanup participates
in the application's aggregated shutdown.

## Stdio discipline

The renderer needs exclusive access to the terminal. A plugin that prints
a status line can overwrite a table, shift the cursor or leave the next
frame out of sync. Send diagnostics to an injected sink and avoid global
console logging handlers.

| Situation | What to use | What happens to a stray write |
|---|---|---|
| Develop a plugin | `avui run --strict-stdio CONFIG` or `avui-run run --strict-stdio CONFIG` | The session escalates the violation on the application writer and restores the terminal |
| Keep a live dashboard running | Ordinary Python or POSIX native interactive runner | The session captures a bounded diagnostic. The renderer continues to paint |
| Embed AVUI in a process with its own logging | Set `capture_stdio` explicitly on the session | Native library sessions default to off, Python sessions default to on. Strict mode implies capture |
| Write a plain frame to a pipe | Headless backend | Neither guard intercepts the payload |

### Inspect a write after restoration

With an existing application, backend and pipeline, a native host can
inspect the records after `run()` returns. Keep the sink short. An iostream
write may invoke it on the calling thread, while file descriptor writes
arrive on a reader thread. Use a thread-safe counter or post a message
to the application queue. Writing to a captured stream from the sink can
feed the output back into the guard.

```cpp
std::atomic<std::uint64_t> stderr_lines{0};
avui::RuntimeSessionConfig options;
options.capture_stdio = true;
options.stdio_diagnostic_sink = [&](const avui::runtime::StdioCaptureRecord& line) {
    if (line.stream == avui::runtime::StdioStream::Stderr) {
        ++stderr_lines;
    }
};
avui::RuntimeSession session(app, backend, pipeline, options);
session.run();
const auto records = session.stdio_diagnostics();
const auto dropped = session.stdio_diagnostics_dropped();
```

Include `<atomic>`, `<cstdint>` and `<avui/runtime/session.hpp>` for this
fragment. For the declarative C++ host, assign these options to
`RuntimeHostConfig::session` before constructing the host. Python exposes
`session.stdio_diagnostics`, `session.stdio_writes` and
`session.stdio_diagnostics_dropped` as properties.

Native records include a sequence, stream, origin, application ID and
sanitized text. The default guard retains up to 256 records of 4,096 bytes
each. A write can contain several lines and the descriptor reader may
combine writes. Terminate diagnostics with a newline for live delivery.
The descriptor reader flushes a short unterminated tail when the guard
releases the pipe. The write counter and line count can differ. Keep
credentials out of these streams. Removing terminal control sequences
does not redact application data.

During managed suspension AVUI releases the guard before handing over
the terminal. The guard resumes when the backend reacquires it. Use this
window for a child that intentionally needs the screen.

## REPL adapter plugins

The declarative `plugins:` section of a document selects *REPL/agent adapter*
plugins (a separate, narrower loader for the agent profile). A declaration
names the plugin, optionally pins a `version` and `capabilities`, and either
points at a manifest (`*.avui-repl-plugin.json`) or a root directory;
relative paths resolve against the including file. Selected adapters load
only under an explicit trusted stance; a selected-but-missing package is a
bounded diagnostic, and adapter failures never abort the run. See
`docs/repl_adapter_plugins.md` for the adapter-side contract.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Entry contract / kinds | `python/avui/plugins/entries.py` | `cpp/include/avui/plugins/` |
| Unified registry + overrides | `python/avui/plugins/registry.py` | same tree |
| Discovery / manifests | `python/avui/plugins/discovery.py` | same tree |
| Manager / entrypoint | `python/avui/plugins/manager.py` | same tree |
| Admission / trust | `python/avui/plugins/admission.py` | same tree |
| Lifecycle hooks | `python/avui/plugins/lifecycle.py` | same tree |
| DI container | `python/avui/plugins/container.py` | same tree |
| REPL adapter bridge | `python/avui/plugins/repl_bridge.py` | `cpp/include/avui/config/repl_adapter_plugins.hpp` |
