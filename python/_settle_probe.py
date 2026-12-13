import asyncio

from avui.runtime.queue import Lane, Message
from avui.testing import HeadlessHarness
from avui.widgets import Label


async def probe_finished():
    harness = HeadlessHarness(Label("done"))
    await harness.start()
    await harness.stop()
    clock0 = harness.clock.now_ms
    await harness.settle()
    print("D2: clock delta", harness.clock.now_ms - clock0,
          "exit", harness.exit_code)


async def probe_panic():
    harness = HeadlessHarness(Label("boom"))
    queue = harness.application._runtime.queue

    def boom():
        raise RuntimeError("app panic")

    await harness.start()
    queue.post(Message(Lane.INTERNAL, boom))
    try:
        await harness.settle(timeout=1.0)
        print("D: NO RAISE ?!")
    except BaseException as error:
        print("D: type", type(error).__name__, repr(error))
    task = harness._task
    if task is not None and not task.done():
        await harness.stop()
    else:
        print("D: exit_code", harness.exit_code)


async def probe_validation():
    harness = HeadlessHarness(Label("arg"))
    await harness.start()
    for bad in (0, -1, "x"):
        try:
            await harness.settle(timeout=bad)
            print("val", repr(bad), "NO RAISE ?!")
        except BaseException as error:
            print("val", repr(bad), type(error).__name__,
                  getattr(error, "context", None))
    await harness.stop()


async def main():
    await probe_finished()
    await probe_panic()
    await probe_validation()


asyncio.run(main())
