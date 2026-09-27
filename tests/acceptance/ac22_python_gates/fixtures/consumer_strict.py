"""A strict-typed consumer fixture for the AC-22 typing gate.

Uses only the curated public surface; ``mypy --strict`` must accept it
against the installed package without errors or ignores.
"""

from __future__ import annotations

from avui.app import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.runtime import VirtualClock
from avui.widgets.label import Label


def build() -> Application:
    backend = HeadlessBackend(HeadlessConfig(size=Size(40, 6)))
    clock = VirtualClock()
    app = Application(id="consumer", backend=backend, clock=clock)
    app.set_root(Label("typed consumer"))
    return app


def main() -> int:
    app = build()
    app.stop(0, reason="consumer smoke")
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
