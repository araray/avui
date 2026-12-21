# The AVUI/Python package

[![Python application ownership](../assets/diagrams/python.svg)](../assets/diagrams/python.png)

Use `python -m pip install "avui==1.0.0rc1"` in a virtual environment
to install the [PyPI candidate](https://pypi.org/project/avui/1.0.0rc1/).
Run `avui version` to confirm the installation. To work on a local
checkout use `python -m pip install ./python` from the repository root. The [API index](../reference/api-python.md)
lists exports and their stability. Python 3.11–3.14 are listed in the
package metadata. The Unicode data version is fixed so that C++ and Python
can agree on cell widths.

Optional extras include `mcp`, `ahp`, `devtools` and `compat`. Select the
ones your application uses, then check the runtime profile and consent
settings. The reserved `http` extra alone does not provide an HTTP client.

## Async-native with a sync wrapper

`avui.Application` is asyncio-native: `await app.run_until_stopped()`
inside a host loop, or `app.run()` which drives a private loop when the
calling thread has none (`run()` raises a structured lifecycle error if a
loop is already running).

The following example starts and stops a headless app. It needs no interactive terminal.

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

The distribution includes a `py.typed` marker for type checkers.
Catch `AvuiError` for structured error details including the error code,
category and remediation. [Python errors](../python_errors.md) describes
how to distinguish invalid arguments from runtime failures.

## Package data

The wheel includes the [API manifest](../../python/avui/api_surface.json),
configuration schemas, the software bill of materials (`avui.spdx.json`)
and message catalogs. To inspect the files in your environment, run
`python -m pip show -f avui`.

## What to read next

- [API index](../reference/api-python.md) — every curated export, classified
- [Getting started](getting-started.md) — first app in each style
- [CLI reference](cli.md) — the complete command surface
