"""Search and invoke live commands, providers, and widgets from one palette."""

from __future__ import annotations

from typing import Any

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size
from avui.control import (
    ApprovalRegistry,
    ApprovalScope,
    ApprovalVerdict,
    AuditLog,
)
from avui.data import ProviderConfig, ProviderManager, StaticProvider
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Canvas, Painter
from avui.runtime import Application, Event, EventEmitter, VirtualClock
from avui.tags import Provenance
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    CommandPalette,
    Label,
    OperationsPaletteBinding,
    OperationsPaletteCatalog,
    OperationsPaletteCommandPolicy,
)


def print_projection(
    title: str,
    query: str,
    palette: CommandPalette,
    binding: OperationsPaletteBinding,
) -> None:
    """Run one shared-query filter and print its honest availability state."""

    palette.set_filter(query)
    projection = binding.last_projection
    print(f"\n{title}  query={query!r}  matches={len(projection.records)}")
    for row in projection.records:
        state = "ready"
        if row["disabled"]:
            state = f"disabled: {row['disabled_reason']}"
        elif row.get("capability_warning"):
            state = row["capability_warning"]
        print(f"  {row['kind']:8} {row['object_id']:20} {state}")


def arrange_popup(
    tree: WidgetTree,
    palette: CommandPalette,
    status: Label,
    viewport: Size,
) -> None:
    """Arrange the palette and its owned overlay for deterministic painting."""

    palette.measure(Size(34, 1))
    palette.arrange(Rect.from_xywh(2, 1, 34, 1))
    status.measure(Size(60, 1))
    status.arrange(Rect.from_xywh(2, viewport.height - 2, 60, 1))
    for root in tree.roots:
        if root is palette or root is status:
            continue
        root.measure(viewport)
        root.arrange(Rect(Point(), viewport))


def painted_rows(tree: WidgetTree, viewport: Size) -> list[str]:
    canvas = Canvas(viewport)
    painter = Painter(canvas, canvas.bounds)
    for root in tree.roots:
        root.paint(painter)
    rows = [
        "".join(
            canvas.cell(Point(column, row)).grapheme for column in range(viewport.width)
        ).rstrip()
        for row in range(viewport.height)
    ]
    return [row for row in rows if row]


def main() -> None:
    clock = VirtualClock()
    application = Application("operations-example", clock)
    emitter = EventEmitter(
        application.next_sequence,
        clock,
        "operations-example",
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)

    received: dict[str, Any] | None = None

    def deploy(context: CommandContext) -> CommandResult:
        nonlocal received
        received = dict(context.args)
        return CommandResult.completed({"deployment": "queued"})

    commands.register_command(
        "deploy.apply",
        "Deploy release",
        (
            ArgField("environment", ArgKind.STRING, required=True),
            ArgField("replicas", ArgKind.INTEGER, required=True),
            ArgField("dry_run", ArgKind.BOOLEAN),
            ArgField("token", ArgKind.STRING, sensitive=True),
        ),
        capabilities=("process.execute",),
        exposure=CommandExposure.safe(),
    )
    commands.add_handler(
        "deploy.apply",
        HandlerTier.APPLICATION,
        "",
        None,
        deploy,
    )
    commands.register_alias(
        "deploy-staging",
        "deploy.apply",
        {"environment": "staging"},
        title="Deploy to staging",
        description="Deployment shortcut with a fixed environment",
        exposure=CommandExposure.safe(),
    )
    commands.register_command(
        "service.restart", "Restart production service",
        exposure=CommandExposure.safe(),
    )
    commands.add_handler(
        "service.restart",
        HandlerTier.APPLICATION,
        "",
        lambda _context: False,
        lambda _context: CommandResult.completed(),
        lambda _context: "missing capability service.restart",
    )
    commands.register_command(
        "logs.open", "Open retained logs",
        exposure=CommandExposure.safe(),
    )
    commands.add_handler(
        "logs.open",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )

    providers = ProviderManager(application)
    providers.add(
        StaticProvider(
            ProviderConfig("deployment-health"),
            {"healthy": 12, "degraded": 1},
        )
    )
    providers.add(
        StaticProvider(
            ProviderConfig("release-candidates"),
            [{"version": "1.4.0-rc2"}, {"version": "1.3.9"}],
        )
    )
    providers.start_all()
    application.drain(4096)

    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            provider_manager=providers,
            address_prefix=("avui://app/operations-example/view/main/widget/"),
        )
    )
    palette = CommandPalette(WidgetConfig("operations"))
    status = Label(WidgetConfig("production-status"))
    status.set_text("Production status · one degraded deployment")
    status.assign_tag("user:critical", Provenance.CODE)
    tree.mount_root(palette)
    tree.mount_root(status)
    application.drain(4096)
    focus.push_scope(ScopeConfig("main", palette))
    focus.request_focus(palette, "example startup")

    audit = AuditLog()
    approvals = ApprovalRegistry(
        "avui://app/operations-example",
        application.scheduler,
        emitter,
        audit=audit,
        trusted=True,
    )
    command_policy = OperationsPaletteCommandPolicy(
        commands,
        "avui://app/operations-example",
        approvals,
        audit,
        session_id="operations-example-session",
    )
    catalog = OperationsPaletteCatalog(
        commands, providers, tree, command_policy=command_policy
    )
    binding = OperationsPaletteBinding(
        catalog,
        palette,
        lambda: CommandContext(
            target=palette,
            view_id="main",
            scope_id="main",
        ),
    )

    print_projection("Commands", "operation:command", palette, binding)
    print_projection("Providers", "operation:provider", palette, binding)
    print_projection("Critical widgets", "user:critical", palette, binding)

    # Select only the alias, open the ordinary palette overlay, and complete
    # the typed form. The fixed alias argument is already present.
    palette.set_filter("#deploy-staging")
    if not palette.open_popup() or not palette.choose_cursor():
        raise RuntimeError("typed deployment form did not open")
    if not palette.set_argument_value("replicas", "3"):
        raise RuntimeError("replica argument was not accepted")
    palette.set_argument_value("dry_run", "false")
    palette.set_argument_value("token", "")

    journal: list[Event] = []
    router.set_journal(journal.append)
    secret = "demo-token-that-must-never-render"
    router.dispatch_input(emitter.emit("input.text", {"text": secret}))
    if not journal or journal[-1].payload["text"] != "[REDACTED]":
        raise RuntimeError("sensitive palette input was not journal-redacted")

    viewport = Size(88, 15)
    application.drain(4096)
    arrange_popup(tree, palette, status, viewport)
    frame = painted_rows(tree, viewport)
    inspected = palette.inspect()
    if secret in "\n".join(frame) or secret in repr(inspected):
        raise RuntimeError("sensitive palette input escaped redaction")

    print("\nTyped deployment form (headless paint)")
    for row in frame:
        print(row)

    if not palette.submit_arguments():
        raise RuntimeError(f"deployment failed: {palette.argument_error}")
    pending = approvals.pending_identifiers
    if len(pending) != 1 or received is not None:
        raise RuntimeError("capability-gated deployment bypassed approval")
    approvals.present(pending[0])
    approvals.decide_operator(pending[0], ApprovalVerdict.ALLOW, ApprovalScope.ONCE)
    if received is None:
        raise RuntimeError("approved deployment did not execute")
    print(
        "\nInvocation"
        f"  environment={received['environment']}"
        f" replicas={received['replicas']}"
        f" dry_run={received['dry_run']}"
        " token=[REDACTED]"
    )
    print(f"Approval and audit  approval={pending[0]} records={audit.count}")

    palette.set_filter("")
    binding.refresh()
    recent = binding.last_projection.records[0]
    print(
        f"Recent action  {recent['object_id']} recent={str(recent['recent']).lower()}"
    )

    binding.close()
    catalog.close()
    command_policy.close()
    approvals.close()
    providers.stop_all()
    application.drain(4096)


if __name__ == "__main__":
    main()
