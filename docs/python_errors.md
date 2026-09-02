# Structured Python errors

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
`LifecycleError`, `WidgetError`, `WidgetNotFoundError`, `DuplicateIdError`,
`LayoutError`, `RenderError`, `BackendError`, `ProviderError`, `BindingError`,
`CommandError`, `PersistenceError`, `PluginError`, and `CapabilityError`.
Domain modules may expose more specific subclasses while retaining these catch
boundaries. For example, `avui.backend.BackendError` is a concrete subclass of
the public `avui.BackendError`, and its retry flag is derived from the typed
backend failure kind.

Wrong Python call shapes may still use ordinary `TypeError` where the public
API follows normal Python argument semantics. Operational/configuration
failures that cross AVUI domain boundaries use `AvuiError` subclasses; private
native API helpers are translated before they escape their backend module.

The API-surface audit inspects the implementations behind every curated class
and function, including private methods on exported classes, and rejects bare
`RuntimeError` raises. Closed services, exhausted streams, invalid runtime
state, and internal model/binding invariants therefore retain stable structured
codes, bounded context, and remediation instead of leaking generic runtime
failures. The broader public argument/value audit remains tracked separately in
the implementation progress matrix.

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
