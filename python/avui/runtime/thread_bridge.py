"""Bounded foreign-thread handoff onto the asyncio UI writer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
from threading import Lock, get_ident
from typing import Any, TypeVar, cast
import weakref

from avui.errors import LifecycleError

from .asyncio_runtime import WriterContext
from .queue import Lane, Message, PostResult, RuntimeQueue


_R = TypeVar("_R")
_TARGET_GONE = object()
TargetReady = Callable[[object], bool]


def _close_awaitable(value: object) -> None:
    close = getattr(value, "close", None)
    if callable(close):
        close()


def _make_delivery(
    callback: Callable[..., object],
    target: object | None,
    target_ready: TargetReady | None,
) -> Callable[[], object]:
    if target is None:
        return cast(Callable[[], object], callback)
    try:
        target_ref = weakref.ref(target)
    except TypeError as error:
        raise TypeError("UI callback target must support weak references") from error

    bound_to_target = inspect.ismethod(callback) and callback.__self__ is target
    weak_callback: weakref.WeakMethod[Any] | None = None
    strong_callback: Callable[..., object] | None = callback
    if bound_to_target:
        weak_callback = weakref.WeakMethod(callback)
        strong_callback = None

    def deliver() -> object:
        selected_target = target_ref()
        if selected_target is None or (
            target_ready is not None and not target_ready(selected_target)
        ):
            return _TARGET_GONE
        if weak_callback is not None:
            selected_callback = weak_callback()
            if selected_callback is None:
                return _TARGET_GONE
            return selected_callback()
        assert strong_callback is not None
        return strong_callback(selected_target)

    return deliver


class ForeignThreadBridge:
    """Thread-safe, queue-bounded callback and result handoff."""

    def __init__(self, queue: RuntimeQueue, writer: WriterContext) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("foreign-thread bridge requires a RuntimeQueue")
        if not isinstance(writer, WriterContext):
            raise TypeError("foreign-thread bridge requires a WriterContext")
        self._queue = queue
        self._writer = writer
        self._pending: set[asyncio.Future[Any]] = set()
        self._closed = False
        self._lock = Lock()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def _active_loop(self) -> asyncio.AbstractEventLoop:
        loop = self._writer.loop
        with self._lock:
            closed = self._closed
        if closed or loop is None or loop.is_closed():
            raise LifecycleError(
                "foreign-thread UI adapters require a running application",
                code="runtime.foreign_thread_adapter_not_running",
                retry_safe=True,
                remediation="Call the adapter only while the application is running.",
            )
        return loop

    def post_to_ui(
        self,
        callback: Callable[..., object],
        /,
        *,
        target: object | None = None,
        target_ready: TargetReady | None = None,
    ) -> PostResult:
        """Post one synchronous callback to the bounded internal queue lane."""

        if not callable(callback):
            raise TypeError("post_to_ui callback must be callable")
        if target_ready is not None and not callable(target_ready):
            raise TypeError("target readiness guard must be callable or None")
        self._active_loop()
        delivery = _make_delivery(callback, target, target_ready)

        def invoke() -> None:
            result = delivery()
            if result is _TARGET_GONE:
                return
            if inspect.isawaitable(result):
                _close_awaitable(result)
                raise TypeError("post_to_ui callback must return synchronously")

        return self._queue.post(Message(Lane.INTERNAL, invoke))

    def _discard(self, future: asyncio.Future[Any]) -> None:
        with self._lock:
            self._pending.discard(future)

    def _reject(self, future: asyncio.Future[Any]) -> None:
        self._discard(future)
        if not future.done():
            future.set_exception(
                LifecycleError(
                    "foreign-thread UI call was rejected by the runtime queue",
                    code="runtime.ui_post_rejected",
                    retry_safe=True,
                    remediation="Retry after pending UI work has drained.",
                )
            )

    def call_in_loop(
        self,
        callback: Callable[..., _R],
        /,
        *,
        target: object | None = None,
        target_ready: TargetReady | None = None,
    ) -> asyncio.Future[_R]:
        """Return a target-loop Future for one bounded synchronous UI call."""

        if not callable(callback):
            raise TypeError("call_in_loop callback must be callable")
        if target_ready is not None and not callable(target_ready):
            raise TypeError("target readiness guard must be callable or None")
        loop = self._active_loop()
        delivery = _make_delivery(
            cast(Callable[..., object], callback),
            target,
            target_ready,
        )
        future: asyncio.Future[_R] = asyncio.Future(loop=loop)
        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "foreign-thread UI adapters require a running application",
                    code="runtime.foreign_thread_adapter_not_running",
                    retry_safe=True,
                )
            self._pending.add(future)

        def invoke() -> None:
            if future.done():
                self._discard(future)
                return
            try:
                result = delivery()
                if result is _TARGET_GONE:
                    self._discard(future)
                    future.cancel()
                    return
                if inspect.isawaitable(result):
                    _close_awaitable(result)
                    raise TypeError("call_in_loop callback must return synchronously")
            except BaseException as error:
                self._discard(future)
                if not future.done():
                    future.set_exception(error)
                return
            self._discard(future)
            if not future.done():
                future.set_result(cast(_R, result))

        posted = self._queue.post(Message(Lane.INTERNAL, invoke))
        if posted is PostResult.REJECTED:
            if get_ident() == self._writer.thread_id:
                self._reject(future)
            else:
                try:
                    loop.call_soon_threadsafe(self._reject, future)
                except RuntimeError:
                    self._discard(future)
                    if not future.done():
                        future.cancel()
        return future

    def close(self) -> None:
        """Reject new handoffs and cancel result calls discarded by shutdown."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            pending = tuple(self._pending)
            self._pending.clear()
        for future in pending:
            if not future.done():
                future.cancel()


__all__ = ["ForeignThreadBridge", "TargetReady"]
