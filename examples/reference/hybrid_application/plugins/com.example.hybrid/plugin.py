"""The plugin consumed by the hybrid application (in-process, trusted code).

The manifest ``com.example.hybrid.avui-plugin.json`` declares exactly one
widget entry; this module's ``avui_plugin`` entrypoint registers its
factory. Nothing here executes during discovery metadata passes, inert
catalog snapshots, or validation (AVUI-PLG-010; ADR-0004 §8) — the module
is imported only when the host explicitly bootstraps it from a configured
root through the allowlist (AVUI-PLG-008).

Per ADR-0006 this is an in-process plugin: trusted code executing with the
full authority of the application. It is not sandboxed, and no
out-of-process isolation boundary exists in this build.
"""

from __future__ import annotations

from avui.core import PersistenceField, Point, Sensitivity, Size
from avui.layout import LayoutContext
from avui.render import Painter
from avui.widget import Property, PropertyDeclaration, Widget, WidgetConfig

_LAMP_SOURCE = "com.example.hybrid.plugin"


class StatusLamp(Widget):
    """A one-row indicator lamp painting its bound text inside brackets.

    The ``text`` property is config-eligible so the declarative binding
    engine can write it (``target: widget:lamp.text``); the marker prefix
    keeps the state distinguishable without color (mono/ASCII parity).
    """

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self._text = Property(
            self.properties,
            "text",
            PropertyDeclaration(str, "", config_eligible=True),
        )
        # Declared persistent field (AVUI-WID-006/SER-002): the shell's
        # `persistence.fields` entry `lamp.text` binds to this declaration.
        self.declare_persistence_field(
            PersistenceField("text", "string", "", Sensitivity.PUBLIC)
        )

    @property
    def text_property(self) -> Property[str]:
        return self._text

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        del _context
        return Size(min(72, available.width), 1)

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        painter.write_text(
            Point(content.origin.x, content.origin.y),
            f"[lamp {self._text.get()}]",
            self.resolved_style(),
        )


def avui_plugin(api: object) -> None:
    """The plugin entrypoint: register the declared widget factory."""

    api.register("widget:com.example.hybrid-lamp", StatusLamp)
