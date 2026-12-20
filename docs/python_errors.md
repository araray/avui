# Structured Python errors

[![Closing a session safely](assets/diagrams/session.svg)](assets/diagrams/session.png)

AVUI/Python exposes one structured exception root:

```python
from avui import AvuiError

try:
    run_application()
except AvuiError as error:
    report(error.to_record())
```

Every structured error carries these stable fields:

| Field | Meaning |
|---|---|
| `code` | Machine-readable failure code. |
| `category` | One of `runtime`, `config`, `protocol`, `io`, or `capability`. |
| `retry_safe` / `retryable` | Whether retry is safe after the stated correction or recovery. |
| `context` | Immutable, bounded, exact-JSON metadata. It may include `address` or `source`. |
| `remediation` | Bounded operator/developer guidance. |

`to_record()` returns the language-neutral projection used at API and future
C-ABI boundaries. Context is copied through strict JSON validation, limited to
16 KiB, and exposed read-only so caller mutation cannot alter a retained
failure.

The curated hierarchy is `ConfigurationError`, `ValidationError`,
`ArgumentError`,
`LifecycleError`, `WidgetError`, `WidgetNotFoundError`, `DuplicateIdError`,
`LayoutError`, `RenderError`, `BackendError`, `ProviderError`, `BindingError`,
`CommandError`, `PersistenceError`, `PluginError`, and `CapabilityError`.
Domain modules may expose more specific subclasses while retaining these catch
boundaries. For example, `avui.backend.BackendError` is a concrete subclass of
the public `avui.BackendError`, and its retry flag is derived from the typed
backend failure kind.

Python itself still raises ordinary `TypeError` for an invalid call shape that
never enters an AVUI function (for example, a missing required positional
argument). Explicit validation inside the stable code-first surface raises
`ArgumentError`, which is an `AvuiError`/`ValidationError` and remains
catch-compatible with both `TypeError` and `ValueError`. It carries stable code
`validation.failed`, the rejected parameter, source provenance, retry safety,
and the canonical `avui://` address whenever an application or widget instance
already exists. Operational/configuration failures use their closest domain
subclass; private native API helpers are translated before they escape their
backend module.

The API-surface audit inspects the implementations behind every curated class
and function, including private methods on exported classes, and rejects bare
`RuntimeError` raises. Closed services, exhausted streams, invalid runtime
state, and internal model/binding invariants therefore retain stable structured
codes, bounded context, and remediation instead of leaking generic runtime
failures. A second source gate covers the stable code-first entry modules for
`Application`, `command`, `reactive`, `View`, `Container`, `Widget`, and the
complete stable data-model, provider-core, provider-manager, file-provider,
process-execution, concrete-provider, provider-registry, command-stream,
binding declaration/reference/endpoint, system-provider, streaming-adapter,
layout-container-policy, theme, snapshot-command-provider, `Table`, `Canvas`,
`AgentGraph`, `ListView`, `TextArea`, `TextBuffer`, `TextView`,
`AgentTranscript`, `AgentComposer`, choice-surface, agent-adapter, and
widget-container implementations, and rejects explicit bare `RuntimeError`,
`TypeError`, or `ValueError` raises there. The remaining curated implementation argument
boundaries are tracked with their exact current count in the implementation
progress matrix.

## Terminal-active standard streams

Interactive sessions temporarily guard both `sys.stdout` and `sys.stderr`,
including their binary buffers. Stray writes become sanitized, bounded
`stdio.stdout:` or `stdio.stderr:` diagnostics rather than corrupting the
terminal display. Direct applications retain them in
`Application.stdio_diagnostics`; declarative hosts retain them in their normal
diagnostic list; `RuntimeSession.stdio_diagnostics` exposes the low-level
records and counters.

Use `Application(strict_stdio=True)`,
`RuntimeSessionConfig(strict_stdio=True)`, or `avui run --strict-stdio` during
development to raise structured code `runtime.strict_stdio_write` on the first
write. Headless runs do not redirect streams. Managed suspension restores the
original streams for the external activity and guards them again only after
the terminal is reacquired.
