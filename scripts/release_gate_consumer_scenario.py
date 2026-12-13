#!/usr/bin/env python3
"""AGT-035 release-gate leg 4: the consumer scenario under one event loop.

DESIGN 20-next-extensions.md §D8, gate 4: "the consumer example under
an existing event loop — stream two batches, display a gap, queue an
approval, withdraw it, ignore a late answer, stop the app, all workers
joined; bounds asserted for a flood of foreign-thread updates including
stale widget targets."

Every claim is proven through the public API only: the frame-coalesced
``AgentTranscriptStream``/``AgentTranscriptModel`` pair, the real
``ApprovalRegistry`` FSM, the ``Application`` runtime with its blocking
worker pool, and the ``ForeignThreadBridge``/``RuntimeQueue`` bounds.
The run is headless and deterministic — no terminal is acquired, the
transcript clock is virtual, and the only real-time waits are bounded
joins. It runs identically from a source checkout (``PYTHONPATH``) and
from an installed wheel.

Exit codes: 0 = every claim held; 1 = a claim failed. A canonical JSON
summary is printed on stdout either way; human diagnostics on stderr.
"""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
import json
import sys
from threading import Thread
from typing import Any
import weakref

import avui
from avui import Application, LifecycleError
from avui.backend import HeadlessBackend
from avui.control import (
    ApprovalError,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalState,
    ApprovalVerdict,
    ApprovalVia,
    AuditLog,
)
from avui.runtime import (
    AppState,
    Application as RuntimeApplication,
    EventEmitter,
    Lane,
    PostResult,
    VirtualClock,
    lane_capacity,
)
from avui.widgets import (
    AgentTranscriptConfig,
    AgentTranscriptModel,
    AgentTranscriptStream,
    TranscriptRole,
    TranscriptStatus,
)

APP_ID = "release-gate-consumer"
APP_ADDRESS = f"avui://app/{APP_ID}"
FIXED_AUDIT_TIMESTAMP = "2026-01-01T00:00:00.000Z"


def _transcript_claims() -> dict[str, Any]:
    """Stream two coalesced batches, display a gap, cancel mid-stream.

    Virtual-clock schedule (frame_ms=33): chunks 0..3 at t=0 coalesce
    into batch one, which the gap marker for sequences 4..9 flushes at
    t=40; chunk 10/11 form batch two, flushed at t=80. The second
    stream is cancelled mid-flight and must keep its partial content.
    """

    clock = VirtualClock()
    model = AgentTranscriptModel(AgentTranscriptConfig())
    stream = AgentTranscriptStream(
        model, TranscriptRole.ASSISTANT, clock.now_ms, frame_ms=33
    )
    chunks_fed = 0
    for sequence, text in ((0, "edge "), (1, "auth "), (2, "billing "), (3, "worker ")):
        stream.feed(text, sequence, clock.now_ms)
        chunks_fed += 1
    clock.advance(40)
    stream.feed("connection lost", 10, clock.now_ms)
    stream.feed(" mid-retry", 11, clock.now_ms)
    chunks_fed += 2
    clock.advance(40)
    stream.flush_due(clock.now_ms)
    stream.finish(
        clock.now_ms, TranscriptStatus.FAILED, "provider: connection lost"
    )
    batches = stream.batches
    gap_blocks = [
        block
        for block in model.blocks
        if block.status is TranscriptStatus.INTERRUPTED_GAP
    ]
    failed_blocks = [
        block
        for block in model.blocks
        if block.status is TranscriptStatus.FAILED
    ]

    cancelled = AgentTranscriptStream(
        model, TranscriptRole.ASSISTANT, clock.now_ms, frame_ms=33
    )
    cancelled.feed("partial draft ", 0, clock.now_ms)
    cancelled.cancel(clock.now_ms)
    cancelled_blocks = [
        block
        for block in model.blocks
        if block.status is TranscriptStatus.CANCELLED
    ]
    return {
        "streaming_batches": batches,
        "chunks_fed": chunks_fed,
        "coalesced": batches < chunks_fed,
        "sequence_gaps": model.sequence_gaps,
        "missing_sequences": model.missing_sequences,
        "gap_markers": [block.gap_from for block in gap_blocks],
        "failed_digest": (
            failed_blocks[0].error_digest if failed_blocks else ""
        ),
        "cancelled_blocks": [block.id for block in cancelled_blocks],
        "cancelled_kept_content": all(
            block.content for block in cancelled_blocks
        ),
    }


def _approval_claims() -> dict[str, Any]:
    """Queue an approval, withdraw one, ignore a late answer."""

    clock = VirtualClock()
    application = RuntimeApplication(APP_ID, clock)
    emitter = EventEmitter(application.next_sequence, clock, APP_ID)
    audit = AuditLog(timestamp_factory=lambda: FIXED_AUDIT_TIMESTAMP)
    registry = ApprovalRegistry(
        APP_ADDRESS,
        application.scheduler,
        emitter,
        audit=audit,
        trusted=True,
    )

    def request(identifier: str, target: str) -> ApprovalRequest:
        origin = ApprovalOrigin(
            ApprovalOriginKind.EXTERNAL, "release-gate", "1.0"
        )
        return ApprovalRequest(
            identifier,
            "filesystem.write",
            "write-file",
            f"{APP_ADDRESS}/view/main/widget/{target}",
            {"path": "/tmp/avui-gate.txt", "token": "[REDACTED]"},
            origin,
            ApprovalRisk.HIGH,
            f"trace-{identifier}",
            f"Release-gate request {identifier}.",
        )

    # Queue an approval, present it, decide it once through the operator.
    created = registry.create(request("gate-write", "gate_write"))
    registry.present("gate-write")
    decided = registry.decide_operator("gate-write", ApprovalVerdict.ALLOW)

    # A second queued request is withdrawn; the late operator answer is
    # rejected by the FSM (only PRESENTED records decide) and ignored.
    registry.create(request("gate-withdraw", "gate_withdraw"))
    withdrawn = registry.withdraw("gate-withdraw")
    late_answer_rejected = False
    try:
        registry.decide_operator("gate-withdraw", ApprovalVerdict.ALLOW)
    except ApprovalError:
        late_answer_rejected = True

    audited = [
        record
        for record in audit.records
        if record.event.startswith("approval.")
    ]
    return {
        "queued_at_request": created.state is ApprovalState.REQUESTED,
        "allowed_once": (
            decided.state is ApprovalState.DECIDED
            and decided.verdict is ApprovalVerdict.ALLOW
            and decided.via is ApprovalVia.OPERATOR
        ),
        "withdrawn": (
            withdrawn.state is ApprovalState.WITHDRAWN
            and withdrawn.verdict is None
        ),
        "late_answer_ignored": late_answer_rejected,
        "no_pending": not registry.pending_identifiers,
        "audit_events": len(audited),
        "audit_correlated": all(
            record.approval_ref is not None
            and record.approval_ref.startswith(f"{APP_ADDRESS}/approval/")
            for record in audited
        ),
    }


async def _worker_claims() -> dict[str, Any]:
    """Stop the app; all workers joined before run_until_stopped returns."""

    from avui.widgets import Label, Stack

    application = Application(
        id="release-gate-workers",
        backend=HeadlessBackend(),
        blocking_workers=1,
    )
    application.set_root(Stack(Label("release gate"), id="root"))
    running = asyncio.create_task(application.run_until_stopped())
    while application.state is AppState.CREATED and not running.done():
        await asyncio.sleep(0)
    if running.done():
        # Surface a startup failure instead of spinning forever.
        running.result()
    assert application.state is AppState.RUNNING
    blocking_result = await application.workers.run_blocking(lambda: 6 * 7)
    application.stop(reason="release-gate consumer scenario complete")
    # run_until_stopped only returns after workers.shutdown() joins every
    # blocking worker, so an exit code of 0 is the all-workers-joined
    # proof.
    exit_code = await asyncio.wait_for(running, timeout=10)
    return {
        "blocking_roundtrip": blocking_result == 42,
        "stopped_exit_code": exit_code,
    }


async def _bounds_claims() -> dict[str, Any]:
    """Bounded queue under a foreign-thread flood; stale targets discarded."""

    # Runtime one: the stale-widget-target discard and the flood bound.
    runtime = RuntimeApplication("release-gate-flood")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)

    class ExplodingTarget:
        def invoke(self) -> None:
            raise AssertionError("stale widget target callback ran")

    target = ExplodingTarget()
    target_reference = weakref.ref(target)
    accepted_stale = (
        runtime.foreign_threads.post_to_ui(
            target.invoke,
            target=target,
            target_ready=lambda _candidate: True,
        )
        is PostResult.ACCEPTED
    )
    del target
    gc.collect()
    stale_target_dropped = target_reference() is None
    stale_drained = runtime.queue.drain() == 1

    # A genuine foreign thread floods the internal lane up to its exact
    # capacity; the queue is bounded, so the next post is REJECTED.
    capacity = lane_capacity(Lane.INTERNAL)
    flood_results: list[PostResult] = []

    def flood() -> None:
        for _ in range(capacity):
            flood_results.append(
                runtime.foreign_threads.post_to_ui(lambda: None)
            )

    flood_thread = Thread(target=flood, name="release-gate-flood")
    flood_thread.start()
    flood_thread.join(timeout=10)
    bounded = (
        not flood_thread.is_alive()
        and len(flood_results) == capacity
        and all(result is PostResult.ACCEPTED for result in flood_results)
        and runtime.foreign_threads.post_to_ui(lambda: None)
        is PostResult.REJECTED
    )

    # The cross-thread call that overflows the bounded lane is diagnosed
    # as a structured, retry-safe failure — never a silent drop.
    overflow_diagnosed = False
    rejected_call = runtime.foreign_threads.call_in_loop(lambda: "never")
    try:
        await rejected_call
    except LifecycleError as error:
        overflow_diagnosed = error.code == "runtime.ui_post_rejected"
    runtime.foreign_threads.close()
    runtime.writer_context.unbind()

    # Runtime two: a pending cross-thread call on a lane with room is
    # cancelled when the bridge closes — the scoped-cancellation claim.
    cancel_runtime = RuntimeApplication("release-gate-cancel")
    cancel_runtime.writer_context.bind(loop)
    pending = cancel_runtime.foreign_threads.call_in_loop(lambda: "never")
    pending_before_close = cancel_runtime.foreign_threads.pending == 1
    cancel_runtime.foreign_threads.close()
    cancel_runtime.writer_context.unbind()
    return {
        "stale_post_accepted": accepted_stale,
        "stale_target_dropped": stale_target_dropped,
        "stale_target_discarded": stale_drained,
        "lane_capacity": capacity,
        "flood_bounded": bounded,
        "overflow_call_diagnosed": overflow_diagnosed,
        "pending_before_close": pending_before_close,
        "pending_call_cancelled": pending.cancelled(),
    }


async def _scenario() -> dict[str, Any]:
    summary: dict[str, Any] = {
        "application": APP_ID,
        "avuiVersion": avui.__version__,
    }
    summary.update(_transcript_claims())
    summary.update(_approval_claims())
    summary.update(await _worker_claims())
    summary.update(await _bounds_claims())
    return summary


def _checks(summary: dict[str, Any]) -> dict[str, bool]:
    return {
        "two_batches_streamed": summary["streaming_batches"] >= 2,
        "batches_coalesced": summary["coalesced"],
        "gap_displayed": (
            summary["sequence_gaps"] >= 1
            and summary["missing_sequences"] >= 1
            and bool(summary["gap_markers"])
        ),
        "failed_digest_recorded": bool(summary["failed_digest"]),
        "cancelled_kept_content": (
            bool(summary["cancelled_blocks"])
            and summary["cancelled_kept_content"]
        ),
        "approval_queued_at_request": summary["queued_at_request"],
        "approval_allowed_once": summary["allowed_once"],
        "approval_withdrawn": summary["withdrawn"],
        "late_answer_ignored": summary["late_answer_ignored"],
        "no_pending_approvals": summary["no_pending"],
        "approval_audit_correlated": (
            summary["audit_events"] >= 4 and summary["audit_correlated"]
        ),
        "blocking_worker_roundtrip": summary["blocking_roundtrip"],
        "app_stopped_workers_joined": summary["stopped_exit_code"] == 0,
        "stale_target_discarded": (
            summary["stale_post_accepted"]
            and summary["stale_target_dropped"]
            and summary["stale_target_discarded"]
        ),
        "flood_bounds_held": summary["flood_bounded"],
        "overflow_call_diagnosed": summary["overflow_call_diagnosed"],
        "pending_call_cancelled": (
            summary["pending_before_close"]
            and summary["pending_call_cancelled"]
        ),
    }


def main() -> int:
    try:
        summary = asyncio.run(_scenario())
    except (avui.AvuiError, LifecycleError, AssertionError) as error:
        print(
            f"consumer scenario crashed: {type(error).__name__}: {error}",
            file=sys.stderr,
        )
        return 1
    checks = _checks(summary)
    summary["checks"] = checks
    summary["all_held"] = all(checks.values())
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    if not summary["all_held"]:
        failed = [name for name, held in checks.items() if not held]
        print(f"consumer scenario failed: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
