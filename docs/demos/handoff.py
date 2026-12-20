"""A deterministic writer handoff. No sleeps or external services."""

import asyncio
from threading import get_ident

from avui.core import Size
from avui.runtime import PostResult
from avui.testing import HeadlessHarness
from avui.widgets import Label


async def main() -> None:
    label = Label("Waiting at the pier", id="status")
    writer = get_ident()
    deliveries = []

    def apply(live: Label) -> None:
        deliveries.append(get_ident())
        live.set_text("Boarding at gate 2")

    async with HeadlessHarness(label, size=Size(48, 8)) as screen:
        await screen.wait_for_text("Waiting at the pier")
        result = await asyncio.to_thread(
            screen.application.post_to_ui, apply, target=label
        )
        assert result is PostResult.ACCEPTED, result
        await screen.wait_for_text("Boarding at gate 2")
        await screen.settle()
        assert deliveries == [writer]
        assert "Waiting at the pier" not in screen.plain_text
        print(screen.plain_text.strip())


if __name__ == "__main__":
    asyncio.run(main())
