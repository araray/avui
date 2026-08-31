"""Consume declarative runtime events through lifecycle-scoped channels."""

from __future__ import annotations

import json
from pathlib import Path

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandStatus
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    RuntimeProviderServices,
    load_fully_validated_app,
)
from avui.core import Size
from avui.data import ProviderFactoryServices
from avui.events import ChannelHub
from avui.runtime import Event


APPLICATION = Path(__file__).parents[1] / "hello.yaml"


def main() -> None:
    loaded = load_fully_validated_app(APPLICATION)
    if not loaded.ok or loaded.plan is None or loaded.source.document is None:
        raise RuntimeError("the hello example did not pass validation")

    channels = ChannelHub()
    host = DeclarativeRuntimeHost(
        loaded.plan,
        loaded.source.document,
        APPLICATION,
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            provider_services=RuntimeProviderServices(
                factories=ProviderFactoryServices(channel_hub=channels)
            ),
        ),
        HeadlessBackend(HeadlessConfig(Size(80, 20))),
    )
    journal: list[Event] = []
    received: list[dict[str, object]] = []
    host.router.set_journal(journal.append)

    for selector in (
        "view.activated",
        "focus.in@#quit",
        "widget.activated@#root",
        "command.invoked",
    ):
        result = channels.subscribe(
            host.application.root_scope,
            selector,
            host.tags.types,
            lambda event, origin: received.append(
                {
                    "type": event.type,
                    "sequence": event.seq,
                    "origin": (
                        None if origin is None else origin.identifier
                    ),
                }
            ),
        )
        if not result.ok:
            raise RuntimeError(f"channel selector failed: {selector}")

    try:
        host.start()
        root = host.tree.find("root")
        if root is None or not root.emit_event(
            "widget.activated", {"source": "example"}
        ):
            raise RuntimeError("the mounted root could not emit its event")
        quit_result = host.commands.invoke(
            "app.quit",
            None,
            CommandContext(),
        )
        if quit_result.status is not CommandStatus.COMPLETED:
            raise RuntimeError("the application quit command failed")
        host.session.run_cycle()

        journal_sequences = {event.seq for event in journal}
        print(
            json.dumps(
                {
                    "events": received,
                    "all_events_share_the_host_journal": all(
                        int(event["sequence"]) in journal_sequences
                        for event in received
                    ),
                    "subscribers_after_scope_teardown": (
                        channels.subscriber_count
                    ),
                },
                indent=2,
            )
        )
    finally:
        host.close()


if __name__ == "__main__":
    main()
