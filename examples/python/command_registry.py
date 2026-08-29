"""Register, validate, invoke, and observe semantic AVUI commands."""

from __future__ import annotations

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.runtime import EventEmitter, VirtualClock


def main() -> None:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    registry = CommandRegistry(EventEmitter(next_sequence, clock, "example"))
    registry.register_command(
        "report.generate",
        "Generate report",
        (
            ArgField("name", ArgKind.STRING, required=True),
            ArgField("rows", ArgKind.INTEGER),
        ),
    )
    registry.add_handler(
        "report.generate",
        HandlerTier.APPLICATION,
        "",
        lambda _context: True,
        lambda context: CommandResult.completed(
            {"report": context.args["name"], "rows": context.args.get("rows", 0)}
        ),
    )

    result = registry.invoke(
        "report.generate",
        {"name": "daily", "rows": 12},
        CommandContext(view_id="main", scope_id="example"),
    )
    print(f"status={result.status.value} correlation={result.correlation_id}")
    print(f"result={result.value}")


if __name__ == "__main__":
    main()
