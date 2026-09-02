"""Safely hand native-library callbacks from a worker thread to AVUI."""

from __future__ import annotations

import asyncio
from threading import Thread, get_ident

from avui import Application
from avui.backend import HeadlessBackend
from avui.runtime import AppState, PostResult
from avui.widgets import Label, Stack


async def main() -> None:
    backend = HeadlessBackend()
    app = Application(id="foreign-thread-example", backend=backend)
    status = Label("waiting for callback", id="status")
    detail = Label("", id="detail")
    app.set_root(Stack(status, detail, id="root"))

    running = asyncio.create_task(app.run_until_stopped())
    while app.state is AppState.CREATED:
        await asyncio.sleep(0)

    writer_thread = get_ident()
    post_results: list[PostResult] = []
    loop_results: list[asyncio.Future[tuple[int, str]]] = []

    def native_callback() -> None:
        post_results.append(
            app.post_to_ui(
                lambda widget: widget.set_text("callback delivered safely"),
                target=status,
            )
        )
        loop_results.append(
            app.call_in_loop(
                lambda widget: (get_ident(), widget.text),
                target=status,
            )
        )

    worker = Thread(target=native_callback, name="simulated-native-callback")
    worker.start()
    worker.join()

    delivered_thread, delivered_text = await loop_results[0]
    detail.set_text(
        f"writer={delivered_thread == writer_thread}; post={post_results[0].name}"
    )
    for _ in range(100):
        if "callback delivered safely" in backend.plain_text():
            break
        await asyncio.sleep(0.01)
    app.stop(reason="example complete")
    await running

    print(backend.plain_text().rstrip())
    print(f"Observed on writer: {delivered_text}")


if __name__ == "__main__":
    asyncio.run(main())
