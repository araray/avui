# The AVUI/Python package

[![Python application ownership](../assets/diagrams/python.svg)](../assets/diagrams/python.png)

Topology, typing, and the async/sync duality of the Python realization.
The authoritative name/classification inventory is the generated
reference ([API index](../reference/api-python.md)), rendered from the manifest
shipped inside the wheel.

## Topology

From the checkout, `python -m pip install ./python` installs the curated package plus three runtime
dependencies (`jsonschema`, `PyYAML`, and the pinned `unicodedataplus`
15.1.0 — the exact UCD the C++ generated tables use). The console script
`avui` is the complete declarative CLI. Optional extras (`mcp`, `ahp`,
`http`, `devtools`, `compat`) carry no third-party requirements today;
importing a gated surface without its extra raises a structured
`CapabilityError`, never an import crash.

Verified locally by the AC-22 pack: minimal and all-extras installs from
the built wheel, `py.typed` marker present, package data (schemas, API
manifest, SBOM, i18n catalog) byte-identical to the committed copies.

## Async-native with a sync wrapper

`avui.Application` is asyncio-native: `await app.run_until_stopped()`
inside a host loop, or `app.run()` which drives a private loop when the
calling thread has none (`run()` raises a structured lifecycle error if a
loop is already running — pick the awaitable form there). The AC-22
parity scenario proves both driving styles render byte-identical frames.

```python
from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.widgets import Label

app = Application(id="demo", backend=HeadlessBackend(HeadlessConfig(size=Size(40, 6))))
app.set_root(Label("ready", id="state"))
app.stop(0, reason="smoke")
app.run()
```

## Typing

The distribution contains the PEP 561 `py.typed` marker. The consumer-facing
gate (AC-22) runs `mypy --strict --follow-imports=silent` over a typed
consumer fixture; the package's own internal baseline is tracked
separately by the project gates. Public failures are structured
`AvuiError` subclasses with code/category/retry/context/remediation —
argument validation raises catch-compatible `ArgumentError`
(`TypeError`/`ValueError` compatible), never bare builtins.

## Package data

[The API manifest](../../python/avui/api_surface.json) (see the
[generated inventory](../reference/api-python.md) for current counts and stability), `avui/schemas/*.json` (generated config schemas),
`avui/avui.spdx.json` (SBOM), and `avui/resources/i18n/` (the embedded
message catalog). The AC-22 drift scenario asserts installed copies match
the source tree byte-for-byte.

## Version window

Python 3.11–3.14 per the published classifiers and `avui.capability/v1`
(the floor is real: the pack fixes an import failure on 3.11 that the
matrix now records as fixed).

## What to read next

- [API index](../reference/api-python.md) — every curated export, classified
- `docs/guides/getting-started.md` — first app in each style
- `docs/guides/cli.md` — the complete command surface
