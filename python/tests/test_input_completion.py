"""Shared completion service contracts (WID-060) and the adversarial
staleness/deadline corpus replay shared with the C++ runtime."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui import ArgumentError
from avui.input.completion import (
    DEADLINE_CODE,
    DEFAULT_COMPLETION_BUDGET_MS,
    DEFAULT_COMPLETION_LIMIT,
    MAX_COMPLETION_BUDGET_MS,
    MAX_COMPLETION_DETAIL_BYTES,
    MAX_COMPLETION_LIMIT,
    MAX_COMPLETION_QUERY_BYTES,
    MAX_COMPLETION_REQUEST_ID,
    MAX_COMPLETION_RESULT_CANDIDATES,
    MAX_COMPLETION_TEXT_BYTES,
    PROVIDER_FAILED_CODE,
    CompletionCandidate,
    CompletionOutcome,
    CompletionRegistration,
    CompletionRegistry,
    CompletionRequest,
    CompletionResult,
    CompletionService,
    CompletionSession,
)
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.text import sanitize, ControlPolicy, SanitizeOptions

CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "input"
    / "completion_staleness_corpus.json"
)


def _registry_with(
    name: str, provider_id: str, adapter: Any
) -> CompletionRegistry:
    registry = CompletionRegistry()
    registry.add(CompletionRegistration(name, provider_id, adapter))
    return registry


def _sink_capture(
    request: CompletionRequest, sink: Any
) -> Any:
    return None


class _Capture:
    """Adapter that captures (request, sink) for later scripted delivery."""

    def __init__(self) -> None:
        self.calls: list[tuple[CompletionRequest, Any]] = []

    def __call__(self, request: CompletionRequest, sink: Any) -> None:
        self.calls.append((request, sink))
        return None


class _Raise:
    def __call__(self, request: CompletionRequest, sink: Any) -> None:
        raise RuntimeError("corpus provider exploded")


class _Hang:
    def __call__(self, request: CompletionRequest, sink: Any) -> None:
        return None


# --- byte-bounded candidates and budgeted requests -------------------------


def test_candidate_bounds_reject_over_bound_inputs() -> None:
    with pytest.raises(ArgumentError, match="text") as text_failure:
        CompletionCandidate("x" * (MAX_COMPLETION_TEXT_BYTES + 1))
    assert (
        text_failure.value.context["maximum_bytes"] == MAX_COMPLETION_TEXT_BYTES
    )
    with pytest.raises(ArgumentError, match="detail") as detail_failure:
        CompletionCandidate("ok", "d" * (MAX_COMPLETION_DETAIL_BYTES + 1))
    assert (
        detail_failure.value.context["maximum_bytes"]
        == MAX_COMPLETION_DETAIL_BYTES
    )
    with pytest.raises(ArgumentError, match="strings"):
        CompletionCandidate(b"bytes")  # type: ignore[arg-type]
    assert CompletionCandidate("hello", "detail").text == "hello"


def test_request_bounds_reject_out_of_range_values() -> None:
    for bad_id in (0, -1, MAX_COMPLETION_REQUEST_ID + 1, 1.5, "1"):
        with pytest.raises(ArgumentError, match="request id"):
            CompletionRequest(bad_id, "query")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="query"):
        CompletionRequest(1, "q" * (MAX_COMPLETION_QUERY_BYTES + 1))
    with pytest.raises(ArgumentError, match="budget_ms"):
        CompletionRequest(1, "q", 0)
    with pytest.raises(ArgumentError, match="budget_ms"):
        CompletionRequest(1, "q", MAX_COMPLETION_BUDGET_MS + 1)
    with pytest.raises(ArgumentError, match="limit"):
        CompletionRequest(1, "q", 200, 0)
    with pytest.raises(ArgumentError, match="limit"):
        CompletionRequest(1, "q", 200, MAX_COMPLETION_LIMIT + 1)
    bounded = CompletionRequest(7, "q")
    assert bounded.budget_ms == DEFAULT_COMPLETION_BUDGET_MS
    assert bounded.limit == DEFAULT_COMPLETION_LIMIT


def test_result_status_is_exclusive_and_bounded() -> None:
    good = CompletionResult.success((CompletionCandidate("a"),))
    assert good.ok and good.candidates and not good.error
    with pytest.raises(ArgumentError, match="successful"):
        CompletionResult(True, (), "error")
    with pytest.raises(ArgumentError, match="failed"):
        CompletionResult(False, (), "")
    with pytest.raises(ArgumentError, match="failed"):
        CompletionResult(
            False, (CompletionCandidate("a"),), "error"
        )
    with pytest.raises(ArgumentError, match="sequence"):
        CompletionResult.success("nope")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="bounded tuple"):
        CompletionResult(
            True,
            tuple(
                CompletionCandidate("a")
                for _ in range(MAX_COMPLETION_RESULT_CANDIDATES + 1)
            ),
        )


def test_registry_rejects_duplicates_and_untyped_names() -> None:
    registry = CompletionRegistry()
    registry.add(CompletionRegistration("provider.a", "p1", _Hang()))
    with pytest.raises(ArgumentError, match="duplicate"):
        registry.add(CompletionRegistration("provider.a", "p1", _Hang()))
    with pytest.raises(ArgumentError, match="stable name"):
        CompletionRegistration("bad name", "p1", _Hang())
    with pytest.raises(ArgumentError, match="provider ID"):
        CompletionRegistration("provider.b", "", _Hang())
    with pytest.raises(ArgumentError, match="provider ID"):
        CompletionRegistration("provider.b", "p" * 257, _Hang())
    with pytest.raises(ArgumentError, match="callable"):
        CompletionRegistration("provider.c", "p1", "nope")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="string"):
        registry.remove(1)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="string"):
        registry.lookup(1)  # type: ignore[arg-type]
    registry.add(CompletionRegistration("provider.z", "p2", _Hang()))
    assert registry.names == ("provider.a", "provider.z")
    assert registry.remove("provider.z")
    assert registry.lookup("provider.a") is not None
    assert registry.lookup("missing") is None


# --- session machine --------------------------------------------------------


def _session(
    registry: CompletionRegistry,
    outcomes: list[CompletionOutcome],
    **kwargs: Any,
) -> tuple[CompletionSession, Scheduler, RuntimeQueue, VirtualClock]:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    service = CompletionService(registry)
    session = service.create_session(
        "test-consumer",
        scheduler=scheduler,
        queue=queue,
        on_result=outcomes.append,
        **kwargs,
    )
    return session, scheduler, queue, clock


def test_session_is_at_most_one_in_flight_and_supersedes() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, scheduler, queue, clock = _session(registry, outcomes)
    cancelled: list[str] = []

    def adapter(request: CompletionRequest, sink: Any) -> Any:
        capture.calls.append((request, sink))
        return lambda: cancelled.append(f"cancel:{request.request_id}")

    registry.add(CompletionRegistration("corpus.cancel", "c.provider", adapter))
    assert session.request("first", adapter_name="corpus.cancel")
    first_id = session.pending_request_id
    assert first_id == 1
    assert session.request("second", adapter_name="corpus.cancel")
    assert session.pending_request_id == 2
    assert first_id is not None and first_id < session.pending_request_id
    # The superseded request's cancellation ran before the new one issued.
    assert cancelled == ["cancel:1"]
    # At most one in flight at any moment.
    assert session.request("third", adapter_name="corpus.cancel")
    assert session.pending_request_id == 3
    assert cancelled == ["cancel:1", "cancel:2"]
    session.cancel()
    assert session.pending_request_id is None
    assert cancelled == ["cancel:1", "cancel:2", "cancel:3"]


def test_unknown_adapter_is_not_a_request() -> None:
    registry = CompletionRegistry()
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, _queue, _clock = _session(registry, outcomes)
    assert not session.request("q", adapter_name="missing")
    assert session.pending_request_id is None
    assert outcomes == []


def test_deliver_reports_stale_drop_ordering() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, queue, _clock = _session(registry, outcomes)
    assert session.request("a", adapter_name="corpus.capture")
    assert session.request("b", adapter_name="corpus.capture")
    late = CompletionResult.success((CompletionCandidate("late"),))
    fresh = CompletionResult.success((CompletionCandidate("fresh"),))
    assert session.deliver(1, late) is False
    assert outcomes == []
    assert session.deliver(2, fresh) is True
    assert len(outcomes) == 1
    assert outcomes[0].request_id == 2
    assert outcomes[0].candidates == (CompletionCandidate("fresh"),)
    queue.drain()
    assert len(outcomes) == 1


def test_deadline_expiry_yields_structured_deadline_failure() -> None:
    registry = _registry_with("corpus.hang", "corpus.hang.provider", _Hang())
    outcomes: list[CompletionOutcome] = []
    session, scheduler, queue, clock = _session(registry, outcomes)
    assert session.request("prompt", adapter_name="corpus.hang", budget_ms=50)
    pending = session.pending_request_id
    assert pending == 1
    clock.advance_ms(60)
    scheduler.run_due()
    queue.drain()
    assert session.pending_request_id is None
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.ok is False
    assert outcome.candidates == ()
    assert outcome.failure is not None
    assert outcome.failure.code == DEADLINE_CODE
    assert outcome.failure.context["provider_id"] == "corpus.hang.provider"
    assert outcome.failure.context["budget_ms"] == 50
    assert outcome.failure.context["request_id"] == 1
    record = outcome.failure.to_error_record()
    assert record["code"] == DEADLINE_CODE


def test_provider_exception_yields_provider_attributed_failure() -> None:
    registry = _registry_with("corpus.raise", "corpus.raise.provider", _Raise())
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, _queue, _clock = _session(registry, outcomes)
    assert session.request("prompt", adapter_name="corpus.raise") is False
    assert session.pending_request_id is None
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.ok is False
    assert outcome.failure is not None
    assert outcome.failure.code == PROVIDER_FAILED_CODE
    assert outcome.failure.context["provider_id"] == "corpus.raise.provider"


def test_over_bound_candidates_are_rejected_not_truncated() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, _queue, _clock = _session(registry, outcomes)
    assert session.request("prompt", adapter_name="corpus.capture")
    hostile = CompletionCandidate("\x07\x08\x0b")
    result = CompletionResult.success(
        (
            CompletionCandidate("kept"),
            hostile,
            CompletionCandidate("also kept"),
        )
    )
    assert session.deliver(1, result) is True
    assert session.rejected_candidates == 1
    assert len(outcomes) == 1
    assert outcomes[0].candidates == (
        CompletionCandidate("kept"),
        CompletionCandidate("also kept"),
    )
    # The over-bound candidate itself still carries its full stored bytes.
    assert hostile.text == "\x07\x08\x0b"


def test_budget_limit_enforced_on_delivery() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, _queue, _clock = _session(registry, outcomes)
    assert session.request(
        "prompt", adapter_name="corpus.capture", limit=3
    )
    result = CompletionResult.success(
        tuple(
            CompletionCandidate(text) for text in ("one", "two", "three", "four")
        )
    )
    assert session.deliver(1, result) is True
    assert outcomes[0].candidates == tuple(
        CompletionCandidate(text) for text in ("one", "two", "three")
    )


def test_closed_admission_counts_dropped_results() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, queue, _clock = _session(registry, outcomes)
    assert session.request("prompt", adapter_name="corpus.capture")
    request, sink = capture.calls[-1]
    queue.set_shutdown_admission(True)
    sink(CompletionResult.success((CompletionCandidate("unseen"),)))
    assert session.dropped_results == 1
    assert outcomes == []
    assert session.pending_request_id == 1
    queue.set_shutdown_admission(False)
    session.cancel()


def test_sink_posts_coalesce_to_latest_result() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, queue, _clock = _session(registry, outcomes)
    assert session.request("prompt", adapter_name="corpus.capture")
    _request, sink = capture.calls[-1]
    sink(CompletionResult.success((CompletionCandidate("early"),)))
    sink(CompletionResult.success((CompletionCandidate("latest"),)))
    queue.drain()
    assert len(outcomes) == 1
    assert outcomes[0].candidates == (CompletionCandidate("latest"),)


def test_close_rejects_further_requests() -> None:
    capture = _Capture()
    registry = _registry_with("corpus.capture", "cap.provider", capture)
    outcomes: list[CompletionOutcome] = []
    session, _scheduler, _queue, _clock = _session(registry, outcomes)
    session.close()
    assert session.closed
    assert not session.request("late", adapter_name="corpus.capture")


def test_service_session_requires_typed_runtime_pieces() -> None:
    service = CompletionService()
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    with pytest.raises(ArgumentError, match="Scheduler"):
        service.create_session(
            "owner", scheduler=object(), queue=queue  # type: ignore[arg-type]
        )
    with pytest.raises(ArgumentError, match="RuntimeQueue"):
        service.create_session(
            "owner", scheduler=scheduler, queue=object()  # type: ignore[arg-type]
        )
    with pytest.raises(ArgumentError, match="owner"):
        service.create_session(
            "", scheduler=scheduler, queue=queue
        )


# --- adversarial corpus replay (shared with the C++ runtime) ----------------


class _CorpusDriver:
    def __init__(self) -> None:
        self.capture = _Capture()
        self.adapters = {
            "corpus.hang": _Hang(),
            "corpus.raise": _Raise(),
            "corpus.capture": self.capture,
        }
        self.registry = CompletionRegistry()
        for name, adapter in self.adapters.items():
            self.registry.add(
                CompletionRegistration(
                    name, f"{name}.provider", adapter
                )
            )
        self.outcomes: list[CompletionOutcome] = []
        self.clock = VirtualClock()
        self.queue = RuntimeQueue()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.service = CompletionService(self.registry)
        self.session = self.service.create_session(
            "corpus-driver",
            scheduler=self.scheduler,
            queue=self.queue,
            on_result=self.outcomes.append,
        )
        self.deliver_accepted: bool | None = None

    def run_step(self, step: dict[str, Any]) -> None:
        op = step["op"]
        if op == "request":
            issued = self.session.request(
                step["query"],
                adapter_name=step["adapter"],
                budget_ms=step.get("budget_ms"),
                limit=step.get("limit"),
            )
            expected_issued = step.get("issued", True)
            assert issued is expected_issued, f"case step {step} issuance"
        elif op == "sink":
            selected = next(
                (
                    pair
                    for pair in reversed(self.capture.calls)
                    if pair[0].request_id == step["request_id"]
                ),
                None,
            )
            assert selected is not None, f"no captured sink for {step}"
            result = (
                CompletionResult.success(
                    tuple(
                        CompletionCandidate(item["text"])
                        for item in step.get("candidates", ())
                    )
                )
                if step["ok"]
                else CompletionResult.failure(step["error"])
            )
            selected[1](result)
        elif op == "deliver":
            result = (
                CompletionResult.success(
                    tuple(
                        CompletionCandidate(item["text"])
                        for item in step.get("candidates", ())
                    )
                )
                if step["ok"]
                else CompletionResult.failure(step["error"])
            )
            self.deliver_accepted = self.session.deliver(
                step["request_id"], result
            )
        elif op == "advance":
            self.clock.advance_ms(step["ms"])
            self.scheduler.run_due()
            self.queue.drain()
        elif op == "cancel":
            self.session.cancel()
        elif op == "close_admission":
            self.queue.set_shutdown_admission(step["engaged"])
        elif op == "expect":
            self.check(step)
        else:
            raise AssertionError(f"unknown corpus op {op!r}")

    def check(self, expect: dict[str, Any]) -> None:
        if "deliver_accepted" in expect:
            assert self.deliver_accepted == expect["deliver_accepted"], expect
        if "pending_request_id" in expect:
            assert (
                self.session.pending_request_id == expect["pending_request_id"]
            ), expect
        if "outcomes" in expect:
            assert len(self.outcomes) == expect["outcomes"], expect
        if "dropped_results" in expect:
            assert self.session.dropped_results == expect["dropped_results"]
        if "rejected_candidates" in expect:
            assert (
                self.session.rejected_candidates
                == expect["rejected_candidates"]
            )
        if "last_ok" in expect:
            assert self.outcomes, "expected at least one outcome"
            last = self.outcomes[-1]
            assert last.ok == expect["last_ok"], expect
            if "last_code" in expect:
                assert last.failure is not None
                assert last.failure.code == expect["last_code"], expect
            if "last_context" in expect:
                assert last.failure is not None
                for key, value in expect["last_context"].items():
                    assert last.failure.context.get(key) == value, (
                        key,
                        last.failure.context,
                    )
            if "last_request_id" in expect:
                assert last.request_id == expect["last_request_id"], expect
            if "last_candidates" in expect:
                assert last.candidates == tuple(
                    CompletionCandidate(item["text"])
                    for item in expect["last_candidates"]
                ), expect
            if "last_candidate_count" in expect:
                assert len(last.candidates) == expect["last_candidate_count"]


def test_adversarial_staleness_deadline_corpus_replays() -> None:
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    assert corpus["schema"] == "avui.completion-staleness/v1"
    cases = corpus["cases"]
    assert cases, "corpus must carry cases"
    for case in cases:
        driver = _CorpusDriver()
        for step in case["steps"]:
            driver.run_step(step)
        # Every case ends with a final expect that already asserted state.


def test_sanitize_control_characters_drops_to_empty() -> None:
    # Ground truth for the over-bound corpus case: control-only text
    # sanitizes to nothing under the DROP policy.
    options = SanitizeOptions(control=ControlPolicy.DROP)
    assert sanitize("\x07\x08\x0b", options) == ""
