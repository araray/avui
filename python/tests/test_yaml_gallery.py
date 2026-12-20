"""Run the published YAML gallery without authorizing any external command."""

from pathlib import Path

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandStatus, KeyContext
from avui.config import load_fully_validated_app
from avui.config.layout_explanation import build_layout_explanation
from avui.config.plain_render import render_plain_frame
from avui.config.runtime_host import DeclarativeRuntimeHost, RuntimeHostConfig
from avui.core import Size
from avui.input import parse_key_chord
from avui.registry import core_widget_registrations
from avui.widgets import Checkbox

ROOT = Path(__file__).resolve().parents[2]
GALLERY = ROOT / "examples" / "declarative"


def test_yaml_gallery_manual_matches_registered_widgets() -> None:
    directory = ROOT / "docs" / "demos" / "yaml"
    assert {p.stem for p in directory.glob("*.yaml")} == {
        item.name for item in core_widget_registrations()
    }
    for path in sorted(directory.glob("*.yaml")):
        loaded = load_fully_validated_app(path)
        assert loaded.ok and loaded.plan and loaded.source.document, path
        assert not loaded.plan.value["provider_order"]
        report = build_layout_explanation(loaded.plan, path, ".sample")
        assert report["roots"][0]["selected"], path
        render_plain_frame(loaded.plan, loaded.source.document, path)


@pytest.mark.parametrize(
    ("file", "selector", "expected"),
    [
        (
            "farol",
            "Frame.instrument ProgressBar.meter",
            {"cpu-bar", "ram-bar", "disk-bar"},
        ),
        ("farol", ".meter.lago", {"ram-bar"}),
        ("farol", "#state-table", {"state-table"}),
        ("studio/travessia", "Button.ticket.gate", {"embarcar"}),
        ("studio/disco", "#editor .switch", {"shuffle", "fade"}),
    ],
)
def test_yaml_gallery_selection_and_theme(
    file: str, selector: str, expected: set[str]
) -> None:
    path = GALLERY / f"{file}.yaml"
    loaded = load_fully_validated_app(path)
    assert loaded.ok and loaded.plan and loaded.source.document
    report = build_layout_explanation(loaded.plan, path, selector)
    nodes = list(report["roots"])
    selected = set()
    while nodes:
        node = nodes.pop()
        if node["selected"]:
            selected.add(node["id"])
        nodes.extend(node["children"])
    assert selected == expected
    text = render_plain_frame(
        loaded.plan, loaded.source.document, path, theme="sul", viewport=Size(100, 28)
    )
    assert text.strip()
    if file == "farol":
        assert "waiting for /proc/stat" in text and "sampling CPU" in text


def test_yaml_gallery_focus_query_and_explicit_widget_target() -> None:
    path = GALLERY / "studio/travessia.yaml"
    loaded = load_fully_validated_app(path)
    assert loaded.ok and loaded.plan and loaded.source.document
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        path,
        RuntimeHostConfig(
            activate_providers=False, theme="sul", persistence_enabled=False
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    try:
        host.start()
        gate = host.tree.find("embarcar")
        bike = host.tree.find("bike")
        assert gate and isinstance(bike, Checkbox) and host.focus.focused is gate
        cross = parse_key_chord("Ctrl+G")
        keymap = host.router.keymap
        active = keymap.effective(cross, KeyContext(focused=gate))
        assert active and active.command == "cross"
        assert keymap.effective(cross, KeyContext(focused=bike)) is None
        result = host.commands.invoke("bicycle", None, CommandContext(target=gate))
        assert result.status is CommandStatus.COMPLETED
        assert bike.checked
        for view in ("return", "main"):
            result = host.commands.invoke(
                "cross", None, CommandContext(target=host.focus.focused)
            )
            assert result.status is CommandStatus.COMPLETED and host.view.id == view
        assert bike.checked
    finally:
        host.close()
