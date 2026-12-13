"""Completion menu riding the ChoiceSurface popup primitive (WID-061).

The menu is a `Menu` (ChoiceSurfaceKind.MENU), so bounded popup height and
scrolling come from the shared primitive — this widget owns only completion
sourcing through the shared completion service (WID-060). Failures are
consumed here, not by the user: a structured deadline or provider failure
simply leaves the popup closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import weakref

from avui.data import KeyedListModel
from avui.errors import ArgumentError
from avui.input.completion import (
    DEFAULT_COMPLETION_BUDGET_MS,
    DEFAULT_COMPLETION_LIMIT,
    CompletionCandidate,
    CompletionOutcome,
    CompletionService,
    CompletionSession,
)
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    PropertyError,
    WidgetConfig,
)

from .choice_surfaces import Menu

_SOURCE = "avui.widgets.CompletionMenu"


def _menu_argument(
    message: str,
    parameter: str,
    source: str = _SOURCE,
    *,
    context: dict[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(message, parameter=parameter, source=source, context=context)


def _stable_adapter_name(value: object) -> str:
    valid = (
        isinstance(value, str)
        and (not value or _valid_stable_name(value))
    )
    if not valid:
        raise PropertyError(
            "completion adapter name must be empty or a stable name"
        )
    return value


def _valid_stable_name(value: str) -> bool:
    return (
        0 < len(value) <= 128
        and (value[0].isascii() and (value[0].isalpha() or value[0] == "_"))
        and all(
            character.isascii() and (character.isalnum() or character in "_.-")
            for character in value[1:]
        )
    )


def _bounded_int(
    value: int, minimum: int, maximum: int, label: str
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise PropertyError(f"{label} must be in [{minimum}, {maximum}]")
    return value


@dataclass(frozen=True, slots=True)
class CompletionMenuConfig:
    """Declarative completion-menu defaults (registered adapter, budget, limit)."""

    completion_adapter: str = ""
    completion_budget_ms: int = DEFAULT_COMPLETION_BUDGET_MS
    completion_candidates: int = DEFAULT_COMPLETION_LIMIT

    def __post_init__(self) -> None:
        source = "avui.widgets.CompletionMenuConfig"
        if not isinstance(self.completion_adapter, str) or (
            self.completion_adapter and not _valid_stable_name(self.completion_adapter)
        ):
            raise _menu_argument(
                "completion adapter name must be empty or a stable name",
                "completion_adapter",
                source,
                context={"maximum_characters": 128},
            )
        for name, value, maximum in (
            ("completion_budget_ms", self.completion_budget_ms, 5_000),
            ("completion_candidates", self.completion_candidates, 1_000),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise _menu_argument(
                    f"{name} must be in [1, {maximum}]",
                    name,
                    source,
                    context={"minimum": 1, "maximum": maximum},
                )


class CompletionMenu(Menu):
    """ChoiceSurface popup fed by the shared completion service (WID-061)."""

    def __init__(
        self,
        config: WidgetConfig,
        model: KeyedListModel | None = None,
        menu_config: CompletionMenuConfig | None = None,
    ) -> None:
        if not isinstance(config, WidgetConfig):
            raise _menu_argument(
                "completion menu requires a WidgetConfig",
                "config",
            )
        selected = (
            CompletionMenuConfig() if menu_config is None else menu_config
        )
        if not isinstance(selected, CompletionMenuConfig):
            raise _menu_argument(
                "completion menu config must be typed",
                "menu_config",
            )
        super().__init__(config, model)
        host = self.properties
        self._completion_adapter = Property(
            host,
            "completion_adapter",
            PropertyDeclaration(
                str,
                selected.completion_adapter,
                normalize=_stable_adapter_name,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._completion_budget_ms = Property(
            host,
            "completion_budget_ms",
            PropertyDeclaration(
                int,
                selected.completion_budget_ms,
                normalize=lambda value: _bounded_int(
                    value, 1, 5_000, "completion_budget_ms"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._completion_candidates = Property(
            host,
            "completion_candidates",
            PropertyDeclaration(
                int,
                selected.completion_candidates,
                normalize=lambda value: _bounded_int(
                    value, 1, 1_000, "completion_candidates"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._completion_session: CompletionSession | None = None
        self._completion_request_id: int | None = None
        self._completion_failure: Any = None
        self._completion_by_key: dict[str, CompletionCandidate] = {}

    @property
    def completion_session(self) -> CompletionSession | None:
        return self._completion_session

    @property
    def completion_failure(self) -> Any:
        """Last structured failure consumed by the surface, if any."""
        return self._completion_failure

    @property
    def completion_adapter(self) -> str:
        return self._completion_adapter.get()

    def set_completion_adapter(self, name: str) -> bool:
        if not isinstance(name, str):
            raise self._public_argument_failure(
                "set_completion_adapter",
                "name",
                "completion adapter name must be a string",
            )
        return self._completion_adapter.set(name)

    @property
    def completion_budget_ms(self) -> int:
        return self._completion_budget_ms.get()

    def set_completion_budget_ms(self, value: int) -> bool:
        if type(value) is not int:
            raise self._public_argument_failure(
                "set_completion_budget_ms",
                "value",
                "completion budget must be an integer",
            )
        return self._completion_budget_ms.set(value)

    @property
    def completion_candidates(self) -> int:
        return self._completion_candidates.get()

    def set_completion_candidates(self, value: int) -> bool:
        if type(value) is not int:
            raise self._public_argument_failure(
                "set_completion_candidates",
                "value",
                "completion candidate limit must be an integer",
            )
        return self._completion_candidates.set(value)

    def request_completion(self, query: str) -> bool:
        """Issue one budgeted completion request (WID-060 consumer flow).

        Any open popup is dismissed first; the popup reopens only when a fresh
        result carries candidates. Returns True when the request was issued.
        """
        if not isinstance(query, str):
            raise self._public_argument_failure(
                "request_completion",
                "query",
                "completion query must be a string",
            )
        if self.popup_open:
            self.dismiss_popup()
        session = self._completion_session
        if session is None:
            self._diagnose(
                "completion.menu: shared completion service is required"
            )
            return False
        self._completion_failure = None
        self._completion_by_key = {}
        self.model.clear()
        # The guard is recorded before issuing: a synchronous provider fault
        # resolves during session.request, before this method resumes.
        expected = session.peek_next_request_id
        self._completion_request_id = expected
        issued = session.request(
            query,
            adapter_name=self._completion_adapter.get(),
            budget_ms=self._completion_budget_ms.get(),
            limit=self._completion_candidates.get(),
        )
        if self._completion_request_id == expected:
            # No synchronous outcome consumed the guard.
            if issued and session.pending_request_id == expected:
                pass
            else:
                self._completion_request_id = None
        if not issued and session.pending_request_id is None:
            self._diagnose(
                "completion.menu: adapter "
                f"{self._completion_adapter.get()!r} did not accept the request"
            )
            return False
        return True

    def _on_completion_result(self, outcome: CompletionOutcome) -> None:
        if outcome.request_id != self._completion_request_id:
            return
        self._completion_request_id = None
        if not outcome.ok:
            self._completion_failure = outcome.failure
            digest = ""
            failure = outcome.failure
            if failure is not None:
                digest = str(failure.summary or failure)
            self._diagnose(f"completion.menu: {digest or 'completion failed'}")
            return
        candidates = outcome.candidates
        if not candidates:
            return
        records: list[dict[str, Any]] = []
        by_key: dict[str, CompletionCandidate] = {}
        for index, candidate in enumerate(candidates):
            key = str(index)
            records.append(
                {
                    "id": key,
                    "label": candidate.text,
                    "detail": candidate.detail,
                }
            )
            by_key[key] = candidate
        self._completion_by_key = by_key
        self.model.replace_all(records)
        self.open_popup()

    def _invoke_item(self, item: Any, arguments: dict[str, Any]) -> bool:
        accepted = super()._invoke_item(item, arguments)
        if not accepted:
            return False
        candidate = self._completion_by_key.get(str(item.key))
        index: int | None = None
        if isinstance(item.key, str) and item.key.isdigit():
            index = int(item.key)
        self.emit_event(
            "completion.accepted",
            {
                "key": item.key,
                "text": candidate.text if candidate is not None else item.label,
                "detail": candidate.detail if candidate is not None else "",
                "index": index,
            },
        )
        self._completion_by_key = {}
        return True

    def on_mount(self) -> None:
        super().on_mount()
        owner = self.tree
        if owner is None:
            return
        service = owner.completion_service
        scheduler = owner.scheduler
        if not isinstance(service, CompletionService) or scheduler is None:
            self._diagnose(
                "completion.menu: shared completion service and scheduler "
                "are required"
            )
            return
        selected = weakref.ref(self)

        def on_result(outcome: CompletionOutcome) -> None:
            menu = selected()
            if menu is not None:
                menu._on_completion_result(outcome)

        self._completion_session = service.create_session(
            self.identifier,
            scheduler=scheduler,
            queue=owner.queue,
            scope=self.widget_scope,
            on_result=on_result,
        )

    def on_unmount(self) -> None:
        super().on_unmount()
        session = self._completion_session
        if session is not None:
            session.cancel()
        self._completion_request_id = None

    def on_dispose(self) -> None:
        super().on_dispose()
        session = self._completion_session
        self._completion_session = None
        if session is not None:
            session.close()
        self._completion_by_key = {}


__all__ = [
    "CompletionMenu",
    "CompletionMenuConfig",
]
