"""Shared completion service (WID-060): byte-bounded candidates, budgeted
requests, staleness drop by request id, and at-most-one-in-flight per consumer.

Providers are async callables executed on the single-writer loop: adapters run
synchronously, results return through the runtime queue's PROVIDER lane, and the
deadline rides the scheduler. No threads are created here. A new request
supersedes the prior one; a late result is dropped by request id, observable
through `CompletionSession.deliver`, which reports acceptance. Budget expiry
surfaces as a structured `completion-deadline` failure attributed to the
provider; the consumer decides how to surface it (the completion menu simply
does not open)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
import weakref

from avui.errors import ArgumentError, AvuiError
from avui.runtime import (
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
)
from avui.text import ControlPolicy, SanitizeOptions, sanitize

MAX_COMPLETION_TEXT_BYTES = 16 << 10
MAX_COMPLETION_DETAIL_BYTES = 4 << 10
MAX_COMPLETION_QUERY_BYTES = 64 << 10
MAX_COMPLETION_RESULT_CANDIDATES = 1_000
MAX_COMPLETION_PROVIDER_ID_BYTES = 256
MAX_COMPLETION_OWNER_ID_BYTES = 256
DEFAULT_COMPLETION_BUDGET_MS = 200
DEFAULT_COMPLETION_LIMIT = 200
MAX_COMPLETION_BUDGET_MS = 5_000
MAX_COMPLETION_LIMIT = 1_000
MAX_COMPLETION_REQUEST_ID = 2**64 - 1

DEADLINE_CODE = "completion-deadline"
PROVIDER_FAILED_CODE = "completion-provider-failed"

_SOURCE = "avui.input.completion"


def _completion_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(message, parameter=parameter, source=source, context=context)


def _utf8_size(value: str, parameter: str, source: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise _completion_argument(
            f"{parameter} must contain valid Unicode text",
            parameter,
            source,
        ) from error


def _safe_failure_digest(error: BaseException) -> str:
    try:
        selected = (str(error) or type(error).__name__).replace("\x00", "?")
        encoded = selected.encode("utf-8")
    except BaseException:
        return "external callback failed: internal"
    if len(encoded) <= MAX_COMPLETION_DETAIL_BYTES:
        return selected
    marker = "…"
    prefix_limit = MAX_COMPLETION_DETAIL_BYTES - len(marker.encode("utf-8"))
    return encoded[:prefix_limit].decode("utf-8", errors="ignore").rstrip() + marker


def _valid_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and (value[0].isascii() and (value[0].isalpha() or value[0] == "_"))
        and all(
            character.isascii() and (character.isalnum() or character in "_.-")
            for character in value[1:]
        )
    )


def _bounded(
    value: int,
    minimum: int,
    maximum: int,
    label: str,
    source: str,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _completion_argument(
            f"{label} must be in [{minimum}, {maximum}]",
            label,
            source,
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


@dataclass(frozen=True, slots=True)
class CompletionCandidate:
    """One byte-bounded completion candidate (16 KiB text / 4 KiB detail)."""

    text: str
    detail: str = ""

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.CompletionCandidate"
        if not isinstance(self.text, str) or not isinstance(self.detail, str):
            raise _completion_argument(
                "completion candidate fields must be strings",
                "text" if not isinstance(self.text, str) else "detail",
                source,
            )
        for name, value, maximum in (
            ("text", self.text, MAX_COMPLETION_TEXT_BYTES),
            ("detail", self.detail, MAX_COMPLETION_DETAIL_BYTES),
        ):
            if _utf8_size(value, name, source) > maximum:
                raise _completion_argument(
                    f"completion candidate {name} exceeds its byte bound",
                    name,
                    source,
                    context={"maximum_bytes": maximum},
                )


@dataclass(frozen=True, slots=True)
class CompletionRequest:
    """One budgeted completion request, issued by a consumer session."""

    request_id: int
    query: str
    budget_ms: int = DEFAULT_COMPLETION_BUDGET_MS
    limit: int = DEFAULT_COMPLETION_LIMIT

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.CompletionRequest"
        if (
            type(self.request_id) is not int
            or not 1 <= self.request_id <= MAX_COMPLETION_REQUEST_ID
        ):
            raise _completion_argument(
                "completion request id must be a positive unsigned integer",
                "request_id",
                source,
                context={"minimum": 1, "maximum": MAX_COMPLETION_REQUEST_ID},
            )
        if not isinstance(self.query, str):
            raise _completion_argument(
                "completion request query must be a string",
                "query",
                source,
            )
        if _utf8_size(self.query, "query", source) > MAX_COMPLETION_QUERY_BYTES:
            raise _completion_argument(
                "completion request query exceeds its byte bound",
                "query",
                source,
                context={"maximum_bytes": MAX_COMPLETION_QUERY_BYTES},
            )
        _bounded(self.budget_ms, 1, MAX_COMPLETION_BUDGET_MS, "budget_ms", source)
        _bounded(self.limit, 1, MAX_COMPLETION_LIMIT, "limit", source)


@dataclass(frozen=True, slots=True)
class CompletionResult:
    """Provider reply: either candidates or one bounded diagnostic."""

    ok: bool = True
    candidates: tuple[CompletionCandidate, ...] = ()
    error: str = ""

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.CompletionResult"
        if type(self.ok) is not bool:
            raise _completion_argument(
                "completion result status must be a boolean",
                "ok",
                source,
            )
        if (
            not isinstance(self.candidates, tuple)
            or len(self.candidates) > MAX_COMPLETION_RESULT_CANDIDATES
        ):
            raise _completion_argument(
                "completion result candidates must be a bounded tuple",
                "candidates",
                source,
                context={"maximum_items": MAX_COMPLETION_RESULT_CANDIDATES},
            )
        if any(
            not isinstance(candidate, CompletionCandidate)
            for candidate in self.candidates
        ):
            raise _completion_argument(
                "completion result candidates must be typed",
                "candidates",
                source,
            )
        if not isinstance(self.error, str):
            raise _completion_argument(
                "completion result error must be a string",
                "error",
                source,
            )
        if _utf8_size(self.error, "error", source) > MAX_COMPLETION_DETAIL_BYTES:
            raise _completion_argument(
                "completion result error exceeds its byte bound",
                "error",
                source,
                context={"maximum_bytes": MAX_COMPLETION_DETAIL_BYTES},
            )
        if self.ok and self.error:
            raise _completion_argument(
                "successful completion results cannot carry an error",
                "error",
                source,
            )
        if not self.ok and (self.candidates or not self.error):
            parameter = "candidates" if self.candidates else "error"
            raise _completion_argument(
                "failed completion results require one diagnostic and no candidates",
                parameter,
                source,
            )

    @classmethod
    def success(
        cls, candidates: Sequence[CompletionCandidate]
    ) -> CompletionResult:
        if (
            isinstance(candidates, (str, bytes))
            or not isinstance(candidates, Sequence)
        ):
            raise _completion_argument(
                "completion success candidates must be a sequence",
                "candidates",
                f"{_SOURCE}.CompletionResult.success",
            )
        return cls(True, tuple(candidates), "")

    @classmethod
    def failure(cls, error: str) -> CompletionResult:
        if not isinstance(error, str) or not error:
            raise _completion_argument(
                "completion failure requires a diagnostic",
                "error",
                f"{_SOURCE}.CompletionResult.failure",
            )
        return cls(False, (), error)


CompletionSink = Callable[[CompletionResult], None]
CompletionCancel = Callable[[], None]
CompletionAdapter = Callable[
    [CompletionRequest, CompletionSink], CompletionCancel | None
]


@dataclass(frozen=True, slots=True)
class CompletionRegistration:
    """Named adapter registration owned by the shared registry."""

    name: str
    provider_id: str
    adapter: CompletionAdapter

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.CompletionRegistration"
        if not _valid_name(self.name):
            raise _completion_argument(
                "completion registration requires a stable name",
                "name",
                source,
                context={"maximum_characters": 128},
            )
        if not isinstance(self.provider_id, str):
            raise _completion_argument(
                "completion registration requires a bounded provider ID",
                "provider_id",
                source,
                context={"maximum_bytes": MAX_COMPLETION_PROVIDER_ID_BYTES},
            )
        provider_size = _utf8_size(self.provider_id, "provider_id", source)
        if not self.provider_id or provider_size > MAX_COMPLETION_PROVIDER_ID_BYTES:
            raise _completion_argument(
                "completion registration requires a bounded provider ID",
                "provider_id",
                source,
                context={"maximum_bytes": MAX_COMPLETION_PROVIDER_ID_BYTES},
            )
        if not callable(self.adapter):
            raise _completion_argument(
                "completion adapter must be callable",
                "adapter",
                source,
            )


class CompletionRegistry:
    """Registered-only completion providers (duplicate add is rejected)."""

    def __init__(self) -> None:
        self._adapters: dict[str, CompletionRegistration] = {}

    def add(self, registration: CompletionRegistration) -> None:
        if not isinstance(registration, CompletionRegistration):
            raise _completion_argument(
                "completion registry requires a typed registration",
                "registration",
                f"{_SOURCE}.CompletionRegistry.add",
            )
        if registration.name in self._adapters:
            raise _completion_argument(
                f"completion.duplicate: {registration.name!r}",
                "registration",
                f"{_SOURCE}.CompletionRegistry.add",
                context={"name": registration.name},
            )
        self._adapters[registration.name] = registration

    def remove(self, name: str) -> bool:
        if not isinstance(name, str):
            raise _completion_argument(
                "completion removal name must be a string",
                "name",
                f"{_SOURCE}.CompletionRegistry.remove",
            )
        return self._adapters.pop(name, None) is not None

    def lookup(self, name: str) -> CompletionRegistration | None:
        if not isinstance(name, str):
            raise _completion_argument(
                "completion lookup name must be a string",
                "name",
                f"{_SOURCE}.CompletionRegistry.lookup",
            )
        return self._adapters.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))


@dataclass(frozen=True, slots=True)
class CompletionOutcome:
    """Consumer-facing result: sanitized candidates or a structured failure."""

    request_id: int
    ok: bool
    candidates: tuple[CompletionCandidate, ...] = ()
    failure: AvuiError | None = None

    def __post_init__(self) -> None:
        source = f"{_SOURCE}.CompletionOutcome"
        if type(self.request_id) is not int or not (
            1 <= self.request_id <= MAX_COMPLETION_REQUEST_ID
        ):
            raise _completion_argument(
                "completion outcome requires a request id",
                "request_id",
                source,
            )
        if type(self.ok) is not bool:
            raise _completion_argument(
                "completion outcome status must be a boolean",
                "ok",
                source,
            )
        if not isinstance(self.candidates, tuple) or any(
            not isinstance(candidate, CompletionCandidate)
            for candidate in self.candidates
        ):
            raise _completion_argument(
                "completion outcome candidates must be typed",
                "candidates",
                source,
            )
        if self.ok and self.failure is not None:
            raise _completion_argument(
                "successful completion outcomes cannot carry a failure",
                "failure",
                source,
            )
        if not self.ok and self.failure is None:
            raise _completion_argument(
                "failed completion outcomes require a structured failure",
                "failure",
                source,
            )


class CompletionSession:
    """At-most-one-in-flight completion machine for one consumer.

    A new request supersedes (cancels) the prior one. Results delivered for
    a superseded request id are dropped; `deliver` reports acceptance so
    ordering stays observable. All work executes on the single-writer loop:
    the adapter runs synchronously, its sink posts to the PROVIDER lane with
    a per-owner coalesce key, and the deadline rides the scheduler.
    """

    def __init__(
        self,
        service: CompletionService,
        owner_id: str,
        scheduler: Scheduler,
        queue: RuntimeQueue,
        scope: Scope | None = None,
        on_result: Callable[[CompletionOutcome], None] | None = None,
    ) -> None:
        source = f"{_SOURCE}.CompletionSession"
        if not isinstance(service, CompletionService):
            raise _completion_argument(
                "completion session requires a CompletionService",
                "service",
                source,
            )
        if not isinstance(owner_id, str) or not owner_id:
            raise _completion_argument(
                "completion session requires an owner identifier",
                "owner_id",
                source,
            )
        if _utf8_size(owner_id, "owner_id", source) > MAX_COMPLETION_OWNER_ID_BYTES:
            raise _completion_argument(
                "completion session owner identifier exceeds its byte bound",
                "owner_id",
                source,
                context={"maximum_bytes": MAX_COMPLETION_OWNER_ID_BYTES},
            )
        if not isinstance(scheduler, Scheduler):
            raise _completion_argument(
                "completion session requires a Scheduler",
                "scheduler",
                source,
            )
        if not isinstance(queue, RuntimeQueue):
            raise _completion_argument(
                "completion session requires a RuntimeQueue",
                "queue",
                source,
            )
        if scope is not None and not isinstance(scope, Scope):
            raise _completion_argument(
                "completion session scope must be a Scope or None",
                "scope",
                source,
            )
        if on_result is not None and not callable(on_result):
            raise _completion_argument(
                "completion session observer must be callable or None",
                "on_result",
                source,
            )
        self._service = service
        self._owner_id = owner_id
        self._scheduler = scheduler
        self._queue = queue
        self._scope = scope
        self._on_result = on_result
        self._pending_request_id: int | None = None
        self._pending_request: CompletionRequest | None = None
        self._pending_registration: CompletionRegistration | None = None
        self._timer: int | None = None
        self._cancel: CompletionCancel | None = None
        self._next_request_id = 0
        self._dropped_results = 0
        self._rejected_candidates = 0
        self._closed = False

    @property
    def service(self) -> CompletionService:
        return self._service

    @property
    def owner_id(self) -> str:
        return self._owner_id

    @property
    def pending_request_id(self) -> int | None:
        return self._pending_request_id

    @property
    def peek_next_request_id(self) -> int:
        """Request id the next issued request will carry."""
        return self._next_request_id + 1

    @property
    def dropped_results(self) -> int:
        return self._dropped_results

    @property
    def rejected_candidates(self) -> int:
        return self._rejected_candidates

    @property
    def closed(self) -> bool:
        return self._closed

    def request(
        self,
        query: str,
        *,
        adapter_name: str = "",
        budget_ms: int | None = None,
        limit: int | None = None,
    ) -> bool:
        """Issue a budgeted request, superseding any prior one.

        Returns True when the adapter accepted the request. Budget and limit
        fall back to the request defaults when omitted.
        """
        source = f"{_SOURCE}.CompletionSession.request"
        if self._closed:
            return False
        if not isinstance(query, str):
            raise _completion_argument(
                "completion request query must be a string",
                "query",
                source,
            )
        if _utf8_size(query, "query", source) > MAX_COMPLETION_QUERY_BYTES:
            raise _completion_argument(
                "completion request query exceeds its byte bound",
                "query",
                source,
                context={"maximum_bytes": MAX_COMPLETION_QUERY_BYTES},
            )
        if not isinstance(adapter_name, str):
            raise _completion_argument(
                "completion adapter name must be a string",
                "adapter_name",
                source,
            )
        selected_budget = (
            DEFAULT_COMPLETION_BUDGET_MS
            if budget_ms is None
            else _bounded(
                budget_ms, 1, MAX_COMPLETION_BUDGET_MS, "budget_ms", source
            )
        )
        selected_limit = (
            DEFAULT_COMPLETION_LIMIT
            if limit is None
            else _bounded(limit, 1, MAX_COMPLETION_LIMIT, "limit", source)
        )
        registration = self._service.registry.lookup(adapter_name)
        if registration is None:
            return False
        self.cancel()
        self._next_request_id += 1
        request_id = self._next_request_id
        request = CompletionRequest(
            request_id, query, selected_budget, selected_limit
        )
        self._pending_request_id = request_id
        self._pending_request = request
        self._pending_registration = registration
        self._timer = self._scheduler.call_later(
            selected_budget,
            self._make_deadline(request_id, registration, selected_budget),
            self._scope,
        )
        sink = self._make_sink(request_id)
        try:
            cancel = registration.adapter(request, sink)
            if cancel is not None and not callable(cancel):
                self._finish(
                    request_id,
                    CompletionResult.failure(
                        "completion adapter cancellation must be callable"
                    ),
                    _provider_failure(registration, request_id, None),
                )
                raise _completion_argument(
                    "completion adapter cancellation must be callable or None",
                    "adapter.return",
                    source,
                )
            self._cancel = cancel
        except ArgumentError:
            raise
        except Exception as error:
            self._finish(
                request_id,
                CompletionResult.failure(_safe_failure_digest(error)),
                _provider_failure(registration, request_id, error),
            )
            return False
        return True

    def deliver(self, request_id: int, result: CompletionResult) -> bool:
        """Deliver a provider result; stale ids are dropped.

        Returns True when the result was accepted for the pending request.
        """
        source = f"{_SOURCE}.CompletionSession.deliver"
        if type(request_id) is not int:
            raise _completion_argument(
                "completion delivery requires a request id",
                "request_id",
                source,
            )
        if not isinstance(result, CompletionResult):
            result = CompletionResult.failure(
                "adapter returned a non-CompletionResult value"
            )
        registration = self._active_registration
        failure: AvuiError | None = None
        if not result.ok:
            failure = _provider_failure(
                registration, request_id, None, digest=result.error
            )
        return self._finish(request_id, result, failure)

    def cancel(self) -> None:
        """Supersede any in-flight request without issuing a new one."""
        if self._pending_request_id is None:
            return
        if self._timer is not None:
            self._scheduler.cancel(self._timer)
        self._timer = None
        if self._cancel is not None:
            try:
                self._cancel()
            except Exception:
                pass
        self._cancel = None
        self._pending_request_id = None
        self._pending_request = None
        self._pending_registration = None

    def close(self) -> None:
        """Cancel any in-flight request and reject further ones."""
        self.cancel()
        self._closed = True

    @property
    def _active_registration(self) -> CompletionRegistration | None:
        return self._pending_registration

    def _make_sink(self, request_id: int) -> CompletionSink:
        owner = weakref.ref(self)
        coalesce_key = f"completion:{self._owner_id}"

        def sink(result: CompletionResult) -> None:
            session = owner()
            if session is None:
                return

            def deliver_result(
                selected: CompletionResult = result,
            ) -> None:
                current = owner()
                if current is not None:
                    current.deliver(request_id, selected)

            posted = session._queue.post(
                Message(
                    Lane.PROVIDER,
                    deliver_result,
                    coalesce_key=coalesce_key,
                    replace_on_coalesce=True,
                )
            )
            if posted is PostResult.REJECTED:
                session._dropped_results += 1

        return sink

    def _make_deadline(
        self,
        request_id: int,
        registration: CompletionRegistration,
        budget_ms: int,
    ) -> Callable[[], None]:
        owner = weakref.ref(self)

        def timeout() -> None:
            session = owner()
            if session is None:
                return
            if session._pending_request_id != request_id:
                return
            if session._cancel is not None:
                try:
                    session._cancel()
                except Exception:
                    pass
                session._cancel = None
            session._finish(
                request_id,
                CompletionResult.failure("completion request exceeded its budget"),
                AvuiError(
                    "completion request exceeded its budget",
                    code=DEADLINE_CODE,
                    context={
                        "provider_id": registration.provider_id,
                        "budget_ms": budget_ms,
                        "request_id": request_id,
                    },
                    source=f"{_SOURCE}.CompletionSession",
                    remediation=(
                        "Raise the request budget or register a faster "
                        "completion provider."
                    ),
                ),
            )

        return timeout

    def _finish(
        self,
        request_id: int,
        result: CompletionResult,
        failure: AvuiError | None = None,
    ) -> bool:
        if self._pending_request_id != request_id:
            return False
        pending = self._pending_request
        if self._timer is not None:
            self._scheduler.cancel(self._timer)
        self._timer = None
        self._pending_request_id = None
        self._pending_request = None
        self._pending_registration = None
        self._cancel = None
        observer = self._on_result
        if observer is None:
            return True
        if failure is not None:
            observer(
                CompletionOutcome(
                    request_id, False, (), failure
                )
            )
            return True
        limit = pending.limit if pending is not None else DEFAULT_COMPLETION_LIMIT
        candidates = self._sanitize_candidates(result, limit)
        observer(
            CompletionOutcome(
                request_id,
                True,
                candidates,
            )
        )
        return True

    def _sanitize_candidates(
        self, result: CompletionResult, limit: int
    ) -> tuple[CompletionCandidate, ...]:
        options = SanitizeOptions(control=ControlPolicy.DROP)
        selected: list[CompletionCandidate] = []
        for candidate in result.candidates:
            if len(selected) == limit:
                break
            if not isinstance(candidate, CompletionCandidate):
                self._rejected_candidates += 1
                continue
            text = sanitize(candidate.text, options)
            detail = sanitize(candidate.detail, options)
            if (
                not text
                or len(text.encode("utf-8")) > MAX_COMPLETION_TEXT_BYTES
                or len(detail.encode("utf-8")) > MAX_COMPLETION_DETAIL_BYTES
            ):
                self._rejected_candidates += 1
                continue
            selected.append(CompletionCandidate(text, detail))
        return tuple(selected)


def _provider_failure(
    registration: CompletionRegistration | None,
    request_id: int,
    error: BaseException | None,
    *,
    digest: str = "",
) -> AvuiError:
    provider_id = registration.provider_id if registration is not None else ""
    context: dict[str, object] = {"provider_id": provider_id}
    if request_id >= 1:
        context["request_id"] = request_id
    selected = digest or (
        _safe_failure_digest(error) if error is not None else "provider failed"
    )
    return AvuiError(
        selected,
        code=PROVIDER_FAILED_CODE,
        context=context,
        source=f"{_SOURCE}.CompletionSession",
        remediation=(
            "Check the registered completion provider; failures are "
            "attributed to it, not to the consumer."
        ),
    )


class CompletionService:
    """Registry-owning completion service shared by every consumer."""

    def __init__(self, registry: CompletionRegistry | None = None) -> None:
        if registry is not None and not isinstance(registry, CompletionRegistry):
            raise _completion_argument(
                "completion service registry must be a CompletionRegistry",
                "registry",
                f"{_SOURCE}.CompletionService",
            )
        self._registry = registry if registry is not None else CompletionRegistry()

    @property
    def registry(self) -> CompletionRegistry:
        return self._registry

    def create_session(
        self,
        owner_id: str,
        *,
        scheduler: Scheduler,
        queue: RuntimeQueue,
        scope: Scope | None = None,
        on_result: Callable[[CompletionOutcome], None] | None = None,
    ) -> CompletionSession:
        """Create one at-most-one-in-flight session for a consumer widget."""
        return CompletionSession(
            self,
            owner_id,
            scheduler,
            queue,
            scope,
            on_result,
        )


__all__ = [
    "CompletionAdapter",
    "CompletionCancel",
    "CompletionCandidate",
    "CompletionOutcome",
    "CompletionRegistration",
    "CompletionRegistry",
    "CompletionRequest",
    "CompletionResult",
    "CompletionService",
    "CompletionSession",
    "CompletionSink",
    "DEADLINE_CODE",
    "DEFAULT_COMPLETION_BUDGET_MS",
    "DEFAULT_COMPLETION_LIMIT",
    "MAX_COMPLETION_BUDGET_MS",
    "MAX_COMPLETION_DETAIL_BYTES",
    "MAX_COMPLETION_LIMIT",
    "MAX_COMPLETION_PROVIDER_ID_BYTES",
    "MAX_COMPLETION_QUERY_BYTES",
    "MAX_COMPLETION_REQUEST_ID",
    "MAX_COMPLETION_RESULT_CANDIDATES",
    "MAX_COMPLETION_TEXT_BYTES",
    "PROVIDER_FAILED_CODE",
]
