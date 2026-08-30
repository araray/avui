"""Collect five native system snapshots and compose a headless dashboard."""

from __future__ import annotations

import sys
from typing import Any, cast

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data import ProviderConfig, SystemMetric, SystemProvider, SystemSpec
from avui.data.models import KeyedListModel
from avui.layout import (
    Axis,
    DockEdge,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
)
from avui.render import FramePipeline
from avui.runtime import Application, VirtualClock
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    ListSelectionMode,
    ListSortMode,
    ListView,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
)


def snapshot(metric: SystemMetric) -> dict[str, Any]:
    """Poll one typed provider and keep platform failures explicit."""

    provider = SystemProvider(
        ProviderConfig(f"system-{metric.value}"), SystemSpec(metric)
    )
    result = provider.poll()
    if not result.ok or type(result.value) is not dict:
        raise RuntimeError(f"{metric.value} snapshot failed: {result.error}")
    return cast(dict[str, Any], result.value)


def integer(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise RuntimeError(f"system snapshot has an invalid {name}")
    return value


def percentage(part: int, whole: int) -> float:
    return 0.0 if whole <= 0 else round(part * 100.0 / whole, 1)


def human_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024.0 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024.0
    raise AssertionError("unreachable byte unit")


def framed(identifier: str, title: str, child: Widget, footer: str) -> Frame:
    frame = Frame(WidgetConfig(identifier))
    frame.set_title(title)
    frame.set_footer(footer)
    frame.set_padding(1)
    frame.add_child(child)
    return frame


def progress_card(
    identifier: str,
    title: str,
    label: str,
    value: float,
    footer: str,
) -> Frame:
    progress = ProgressBar(WidgetConfig(f"{identifier}-bar"))
    progress.set_range(0, 100)
    progress.set_value(value)
    progress.set_label(label)
    return framed(identifier, title, progress, footer)


def main() -> None:
    cpu = snapshot(SystemMetric.CPU)
    memory = snapshot(SystemMetric.MEMORY)
    process = snapshot(SystemMetric.PROCESS)
    filesystem = snapshot(SystemMetric.FILESYSTEM)
    network = snapshot(SystemMetric.NETWORK)

    cpu_total = integer(cpu.get("total_ticks"), "CPU total")
    cpu_busy = sum(
        integer(cpu.get(field), f"CPU {field}")
        for field in ("user_ticks", "system_ticks", "other_ticks")
    )
    cpu_percent = percentage(cpu_busy, cpu_total)

    memory_total = integer(memory.get("total_bytes"), "memory total")
    memory_used = integer(memory.get("used_bytes"), "memory used")
    memory_percent = percentage(memory_used, memory_total)

    disk_total = integer(filesystem.get("total_bytes"), "filesystem total")
    disk_used = integer(filesystem.get("used_bytes"), "filesystem used")
    disk_percent = percentage(disk_used, disk_total)

    interface_records: list[dict[str, object]] = []
    raw_interfaces = network.get("interfaces")
    if not isinstance(raw_interfaces, list):
        raise RuntimeError("network snapshot omitted its interface list")
    for raw in raw_interfaces:
        if type(raw) is not dict or type(raw.get("name")) is not str:
            raise RuntimeError("network snapshot contains a malformed interface")
        name = cast(str, raw["name"])
        received = integer(raw.get("rx_bytes"), f"{name} receive bytes")
        transmitted = integer(raw.get("tx_bytes"), f"{name} transmit bytes")
        interface_records.append(
            {
                "name": name,
                "label": (
                    f"{name:<12} RX {human_bytes(received):>10}  "
                    f"TX {human_bytes(transmitted):>10}"
                ),
            }
        )

    clock = VirtualClock()
    application = Application("system-dashboard-example", clock)
    size = Size(118, 25)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    pipeline = FramePipeline(backend, clock)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix="avui://app/system-dashboard-example/view/main/widget/",
        )
    )

    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text("AVUI native system dashboard — five providers, one composed frame")
    title.set_align(LabelAlign.CENTER)

    cards = Stack(WidgetConfig("telemetry-cards"), Axis.VERTICAL)
    cards.set_tracks([Length.cells(5)] * 4)
    cards.add_child(
        progress_card(
            "cpu-card",
            "CPU",
            f"Cumulative busy {cpu_percent:.1f}%",
            cpu_percent,
            (
                f"{integer(cpu.get('logical_count'), 'logical CPU count')} logical CPUs"
                f" · {integer(cpu.get('tick_hz'), 'CPU tick frequency')} ticks/s"
            ),
        )
    )
    cards.add_child(
        progress_card(
            "memory-card",
            "Memory",
            f"Used {human_bytes(memory_used)} / {human_bytes(memory_total)}",
            memory_percent,
            (
                f"free {human_bytes(integer(memory.get('free_bytes'), 'free memory'))}"
                f" · cached {human_bytes(integer(memory.get('cached_bytes'), 'cached memory'))}"
            ),
        )
    )
    cards.add_child(
        progress_card(
            "filesystem-card",
            "Filesystem",
            f"Used {human_bytes(disk_used)} / {human_bytes(disk_total)}",
            disk_percent,
            (
                f"path {filesystem.get('path')}"
                f" · available {human_bytes(integer(filesystem.get('available_bytes'), 'available disk'))}"
            ),
        )
    )

    process_line = Label(WidgetConfig("process-summary"))
    process_line.set_text(
        f"PID {integer(process.get('pid'), 'process ID')}  "
        f"parent {integer(process.get('parent_pid'), 'parent process ID')}  "
        f"threads {integer(process.get('thread_count'), 'thread count')}  "
        f"RSS {human_bytes(integer(process.get('resident_bytes'), 'resident memory'))}  "
        f"CPU {integer(process.get('user_cpu_ms'), 'user CPU time') + integer(process.get('system_cpu_ms'), 'system CPU time')} ms"
    )
    cards.add_child(
        framed(
            "process-card",
            "Current AVUI process",
            process_line,
            f"virtual {human_bytes(integer(process.get('virtual_bytes'), 'virtual memory'))}",
        )
    )

    interface_model = KeyedListModel("network-interfaces", "name")
    interface_model.replace_all(interface_records)
    interface_list = ListView(WidgetConfig("interface-list"), interface_model)
    interface_list.set_selection_mode(ListSelectionMode.NONE)
    interface_list.set_sort_mode(ListSortMode.NATURAL)
    interface_list.set_show_count(True)
    interface_list.set_empty_text("No interfaces reported")
    network_frame = framed(
        "network-card",
        "Network interfaces",
        interface_list,
        (
            f"aggregate RX {human_bytes(integer(network.get('rx_bytes'), 'receive total'))}"
            f" · TX {human_bytes(integer(network.get('tx_bytes'), 'transmit total'))}"
        ),
    )

    workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
    workspace.set_weights([2, 1])
    workspace.set_minima([70, 32])
    workspace.add_child(cards)
    workspace.add_child(network_frame)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {
                "id": "sources",
                "text": "CPU + memory + process + filesystem + network",
                "width": "flex",
            },
            {
                "id": "platform",
                "text": sys.platform,
                "width": "auto",
                "align": "center",
            },
            {
                "id": "mode",
                "text": "headless transaction",
                "width": "auto",
                "align": "right",
            },
        ]
    )

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(workspace)
    root.add_child(status)

    tree.mount_root(root)
    application.drain(4096)
    frame = pipeline.render_frame()
    if frame is None or not frame.commit_succeeded:
        raise RuntimeError("system dashboard frame did not commit")

    print(backend.plain_text())
    print(
        "\nSnapshot summary: "
        f"providers=5 interfaces={len(interface_records)} "
        f"memory={memory_percent:.1f}% disk={disk_percent:.1f}%"
    )
    backend.shutdown()


if __name__ == "__main__":
    main()
