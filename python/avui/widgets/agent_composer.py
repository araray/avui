"""Bounded agent prompt composer (AVUI-AGT-006…008/022)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from threading import Lock
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point
from avui.core.persistence import JsonValue
from avui.data import TransformPlacement
from avui.events import EventContext
from avui.render import Attr, Painter, Style
from avui.runtime import Lane, Message, PostResult, RuntimeSession, Scheduler
from avui.text import (
    ControlPolicy,
    SanitizeOptions,
    grapheme_count,
    sanitize,
)
from avui.widget import (
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from .text_area import TextArea
from .text_buffer import TextWrap
from .text_view import TextHighlightRule, TextLocation

DEFAULT_COMPOSER_HISTORY_CAPACITY = 500
DEFAULT_COMPOSER_UNDO_CAPACITY = 100
DEFAULT_COMPOSER_UNDO_BYTES = 8 << 20
DEFAULT_COMPOSER_PASTE_BYTES = 256 << 10
DEFAULT_COMPOSER_COMPLETION_BUDGET_MS = 200
DEFAULT_COMPOSER_COMPLETION_CANDIDATES = 200
DEFAULT_COMPOSER_SUBMISSION_TIMEOUT_MS = 30_000
MAX_COMPOSER_PASTE_BYTES = (1 << 20) - 1

_MAX_TEMPLATE_BYTES = 1 << 20
_MAX_TEMPLATE_PARAMETERS = 128
_MAX_COMPLETION_TEXT_BYTES = 16 << 10
_MAX_COMPLETION_DETAIL_BYTES = 4 << 10


def _valid_name(value: str) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and (value[0].isascii() and (value[0].isalpha() or value[0] == "_"))
        and all(
            character.isascii() and (character.isalnum() or character in "_.-")
            for character in value[1:]
        )
    )


def _stable_name(value: str, label: str) -> str:
    if value and not _valid_name(value):
        raise PropertyError(f"{label} must be empty or a stable name")
    return value


def _bounded(value: int, minimum: int, maximum: int, label: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise PropertyError(f"{label} must be in [{minimum}, {maximum}]")
    return value


@dataclass(frozen=True, slots=True)
class AgentComposerConfig:
    history_capacity: int = DEFAULT_COMPOSER_HISTORY_CAPACITY
    undo_capacity: int = DEFAULT_COMPOSER_UNDO_CAPACITY
    undo_bytes: int = DEFAULT_COMPOSER_UNDO_BYTES
    max_paste_bytes: int = DEFAULT_COMPOSER_PASTE_BYTES
    completion_budget_ms: int = DEFAULT_COMPOSER_COMPLETION_BUDGET_MS
    completion_candidates: int = DEFAULT_COMPOSER_COMPLETION_CANDIDATES
    submission_timeout_ms: int = DEFAULT_COMPOSER_SUBMISSION_TIMEOUT_MS
    completion_adapter: str = ""
    highlight_transform: str = ""
    persist_history: bool = True
    persist_draft: bool = False

    def __post_init__(self) -> None:
        _bounded(self.history_capacity, 1, 10_000, "history_capacity")
        _bounded(self.undo_capacity, 1, 10_000, "undo_capacity")
        _bounded(self.undo_bytes, 1, 64 << 20, "undo_bytes")
        _bounded(self.max_paste_bytes, 1, MAX_COMPOSER_PASTE_BYTES, "max_paste_bytes")
        _bounded(self.completion_budget_ms, 1, 5_000, "completion_budget_ms")
        _bounded(self.completion_candidates, 1, 1_000, "completion_candidates")
        _bounded(self.submission_timeout_ms, 1, 300_000, "submission_timeout_ms")
        _stable_name(self.completion_adapter, "completion_adapter")
        _stable_name(self.highlight_transform, "highlight_transform")
        if type(self.persist_history) is not bool:
            raise TypeError("persist_history must be a boolean")
        if type(self.persist_draft) is not bool:
            raise TypeError("persist_draft must be a boolean")


@dataclass(frozen=True, slots=True)
class PromptTemplateAsset:
    name: str
    text: str
    parameters: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _valid_name(self.name):
            raise ValueError("prompt template requires a stable name")
        if (
            not isinstance(self.text, str)
            or len(self.text.encode("utf-8")) > _MAX_TEMPLATE_BYTES
        ):
            raise ValueError("prompt template text must be bounded to 1 MiB")
        if (
            not isinstance(self.parameters, tuple)
            or len(self.parameters) > _MAX_TEMPLATE_PARAMETERS
        ):
            raise ValueError("prompt template parameters must be a bounded tuple")
        if len(set(self.parameters)) != len(self.parameters) or any(
            not _valid_name(parameter) for parameter in self.parameters
        ):
            raise ValueError("prompt template parameters must be unique stable names")


class PromptTemplateRegistry:
    def __init__(self) -> None:
        self._assets: dict[str, PromptTemplateAsset] = {}

    def add(self, asset: PromptTemplateAsset) -> None:
        if not isinstance(asset, PromptTemplateAsset):
            raise TypeError("prompt template registry requires a PromptTemplateAsset")
        if asset.name in self._assets:
            raise ValueError(f"prompt-template.duplicate: {asset.name!r}")
        self._assets[asset.name] = asset

    def remove(self, name: str) -> bool:
        return self._assets.pop(name, None) is not None

    def lookup(self, name: str) -> PromptTemplateAsset | None:
        if not isinstance(name, str):
            raise TypeError("prompt template lookup name must be a string")
        return self._assets.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._assets))

    def expand(self, name: str, parameters: Mapping[str, Any] | None = None) -> str:
        asset = self.lookup(name)
        if asset is None:
            raise ValueError(f"prompt-template.unknown: no asset named {name!r}")
        selected = {} if parameters is None else parameters
        if not isinstance(selected, Mapping) or any(
            not isinstance(key, str) for key in selected
        ):
            raise TypeError("prompt template parameters must be a string-keyed mapping")
        declared = set(asset.parameters)
        unknown = set(selected) - declared
        missing = declared - set(selected)
        if unknown:
            raise ValueError(f"prompt-template.parameters: unknown {min(unknown)!r}")
        if missing:
            raise ValueError(f"prompt-template.parameters: missing {min(missing)!r}")
        output = asset.text
        for parameter in asset.parameters:
            value = selected[parameter]
            if value is None or type(value) not in {str, bool, int, float}:
                raise ValueError(
                    f"prompt-template.parameters: {parameter!r} must be scalar"
                )
            replacement = (
                "true" if value is True else "false" if value is False else str(value)
            )
            output = output.replace("{{" + parameter + "}}", replacement)
            if len(output.encode("utf-8")) > _MAX_TEMPLATE_BYTES:
                raise ValueError("prompt-template.expansion: result exceeds 1 MiB")
        return output


@dataclass(frozen=True, slots=True)
class AgentCompletionCandidate:
    insert_text: str
    display: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str)
            for value in (self.insert_text, self.display, self.detail)
        ):
            raise TypeError("completion candidate fields must be strings")


@dataclass(frozen=True, slots=True)
class AgentCompletionRequest:
    id: int
    text: str
    cursor: TextLocation
    budget_ms: int = DEFAULT_COMPOSER_COMPLETION_BUDGET_MS
    candidate_limit: int = DEFAULT_COMPOSER_COMPLETION_CANDIDATES


@dataclass(frozen=True, slots=True)
class AgentCompletionResult:
    ok: bool = True
    candidates: tuple[AgentCompletionCandidate, ...] = ()
    error: str = ""

    @classmethod
    def success(
        cls, candidates: Sequence[AgentCompletionCandidate]
    ) -> AgentCompletionResult:
        return cls(True, tuple(candidates), "")

    @classmethod
    def failure(cls, error: str) -> AgentCompletionResult:
        if not isinstance(error, str) or not error:
            raise ValueError("completion failure requires a diagnostic")
        return cls(False, (), error)


CompletionSink = Callable[[AgentCompletionResult], None]
CompletionCancel = Callable[[], None]
CompletionAdapter = Callable[
    [AgentCompletionRequest, CompletionSink], CompletionCancel | None
]


@dataclass(frozen=True, slots=True)
class AgentCompletionRegistration:
    name: str
    provider_id: str
    adapter: CompletionAdapter

    def __post_init__(self) -> None:
        if not _valid_name(self.name):
            raise ValueError("completion registration requires a stable name")
        if (
            not isinstance(self.provider_id, str)
            or not 0 < len(self.provider_id) <= 256
        ):
            raise ValueError("completion registration requires a bounded provider ID")
        if not callable(self.adapter):
            raise TypeError("completion adapter must be callable")


class AgentCompletionRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, AgentCompletionRegistration] = {}

    def add(self, registration: AgentCompletionRegistration) -> None:
        if not isinstance(registration, AgentCompletionRegistration):
            raise TypeError("completion registry requires a typed registration")
        if registration.name in self._adapters:
            raise ValueError(f"agent-completion.duplicate: {registration.name!r}")
        self._adapters[registration.name] = registration

    def remove(self, name: str) -> bool:
        return self._adapters.pop(name, None) is not None

    def lookup(self, name: str) -> AgentCompletionRegistration | None:
        if not isinstance(name, str):
            raise TypeError("completion lookup name must be a string")
        return self._adapters.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters))


class ComposerExternalEditorService(ABC):
    """Service whose implementation owns managed RuntimeSession suspension."""

    @abstractmethod
    def edit(self, draft: str) -> str | None:
        """Return edited text, or None when the external editor was cancelled."""
        ...


class CallbackComposerExternalEditor(ComposerExternalEditorService):
    def __init__(self, callback: Callable[[str], str | None]) -> None:
        if not callable(callback):
            raise TypeError("external editor callback must be callable")
        self._callback: Callable[[str], str | None] | None = callback

    @property
    def closed(self) -> bool:
        return self._callback is None

    def close(self) -> None:
        self._callback = None

    def edit(self, draft: str) -> str | None:
        callback = self._callback
        if callback is None:
            raise WidgetError(
                "external editor is closed",
                code="runtime.external_editor_closed",
                context={"service": "callback", "operation": "edit"},
                remediation="Attach a live external-editor service before editing.",
            )
        result = callback(draft)
        if result is not None and not isinstance(result, str):
            raise TypeError("external editor must return text or None")
        return result


class ManagedComposerExternalEditor(ComposerExternalEditorService):
    """Direct-embedding adapter backed by RuntimeSession managed suspension."""

    def __init__(
        self, session: RuntimeSession, callback: Callable[[str], str | None]
    ) -> None:
        if not isinstance(session, RuntimeSession):
            raise TypeError("managed composer editor requires a RuntimeSession")
        if not callable(callback):
            raise TypeError("external editor callback must be callable")
        self._session: RuntimeSession | None = session
        self._callback: Callable[[str], str | None] | None = callback

    @property
    def closed(self) -> bool:
        return self._session is None

    def close(self) -> None:
        self._session = None
        self._callback = None

    def edit(self, draft: str) -> str | None:
        session = self._session
        callback = self._callback
        if session is None or callback is None:
            raise WidgetError(
                "external editor is closed",
                code="runtime.external_editor_closed",
                context={"service": "managed", "operation": "edit"},
                remediation="Attach a live managed external-editor service before editing.",
            )
        result = session.suspend_for(lambda: callback(draft))
        if result is not None and not isinstance(result, str):
            raise TypeError("external editor must return text or None")
        return result


@dataclass(frozen=True, slots=True)
class ComposerPasteRegion:
    begin: TextLocation
    end: TextLocation
    bracketed: bool = False
    transport_truncated: bool = False
    source_bytes: int = 0


@dataclass(frozen=True, slots=True)
class _Snapshot:
    text: str
    cursor_line: int
    cursor_grapheme: int
    anchor_line: int | None = None
    anchor_grapheme: int = 0

    @property
    def bytes(self) -> int:
        return len(self.text.encode("utf-8"))


SubmissionDone = Callable[[bool, str], None]
SubmissionCancel = Callable[[], None]
SubmissionHandler = Callable[[str, SubmissionDone], SubmissionCancel | None]


def _composer_widget_config(config: WidgetConfig) -> WidgetConfig:
    return replace(
        config,
        type_name="AgentComposer" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "agent-composer",
        focusable=True,
    )


class AgentComposer(TextArea):
    """TextArea specialization with bounded prompt-session behavior."""

    def __init__(
        self,
        config: WidgetConfig,
        composer_config: AgentComposerConfig | None = None,
    ) -> None:
        selected = composer_config or AgentComposerConfig()
        if not isinstance(selected, AgentComposerConfig):
            raise TypeError("agent composer config must be typed")
        super().__init__(_composer_widget_config(config))
        self.set_wrap(TextWrap.WORD)
        host = self.properties
        self._history_capacity = Property(
            host,
            "history_capacity",
            PropertyDeclaration(
                int,
                selected.history_capacity,
                normalize=lambda value: _bounded(value, 1, 10_000, "history_capacity"),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._undo_capacity = Property(
            host,
            "undo_capacity",
            PropertyDeclaration(
                int,
                selected.undo_capacity,
                normalize=lambda value: _bounded(value, 1, 10_000, "undo_capacity"),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._undo_bytes = Property(
            host,
            "undo_bytes",
            PropertyDeclaration(
                int,
                selected.undo_bytes,
                normalize=lambda value: _bounded(value, 1, 64 << 20, "undo_bytes"),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._max_paste_bytes = Property(
            host,
            "max_paste_bytes",
            PropertyDeclaration(
                int,
                selected.max_paste_bytes,
                normalize=lambda value: _bounded(
                    value, 1, MAX_COMPOSER_PASTE_BYTES, "max_paste_bytes"
                ),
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
                normalize=lambda value: _bounded(
                    value, 1, 5_000, "completion_budget_ms"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._completion_limit = Property(
            host,
            "completion_candidates",
            PropertyDeclaration(
                int,
                selected.completion_candidates,
                normalize=lambda value: _bounded(
                    value, 1, 1_000, "completion_candidates"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._completion_adapter = Property(
            host,
            "completion_adapter",
            PropertyDeclaration(
                str,
                selected.completion_adapter,
                normalize=lambda value: _stable_name(value, "completion_adapter"),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._highlight_transform = Property(
            host,
            "highlight_transform",
            PropertyDeclaration(
                str,
                selected.highlight_transform,
                normalize=lambda value: _stable_name(value, "highlight_transform"),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._persist_draft = Property(
            host,
            "persist_draft",
            PropertyDeclaration(
                bool,
                selected.persist_draft,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._persist_history = Property(
            host,
            "persist_history",
            PropertyDeclaration(
                bool,
                selected.persist_history,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )

        self._history: deque[str] = deque()
        self._history_index: int | None = None
        self._history_scratch = ""
        self._undo: deque[_Snapshot] = deque()
        self._redo: deque[_Snapshot] = deque()
        self._undo_size_bytes = 0
        self._pending_snapshot: _Snapshot | None = None
        self._suppress_undo = False
        self._draft_restored = False

        self._completions: AgentCompletionRegistry | None = None
        self._templates: PromptTemplateRegistry | None = None
        self._editor: ComposerExternalEditorService | None = None
        self._scheduler: Scheduler | None = None
        self._pending_completion_id: int | None = None
        self._completion_timer = 0
        self._completion_cancel: CompletionCancel | None = None
        self._completion_candidates: tuple[AgentCompletionCandidate, ...] = ()
        self._next_completion_id = 0
        self._async_counter_lock = Lock()
        self._dropped_completion_results = 0

        self._submission_handler: SubmissionHandler | None = None
        self._submission_cancel: SubmissionCancel | None = None
        self._submission_timeout_ms = selected.submission_timeout_ms
        self._submission_timer = 0
        self._submission_pending = False
        self._pending_submission_id = 0
        self._next_submission_id = 0
        self._pending_submission_draft = ""
        self._submission_timeouts = 0
        self._dropped_submission_results = 0

        self._paste_region: ComposerPasteRegion | None = None
        self._rejected_pastes = 0
        self._stripped_paste_codepoints = 0
        self._composer_commands: CommandRegistry | None = None
        self._composer_command_handlers: list[int] = []

        self._history_capacity.add_observer(lambda _old, _new: self._trim_history())
        self._undo_capacity.add_observer(lambda _old, _new: self._trim_undo())
        self._undo_bytes.add_observer(lambda _old, _new: self._trim_undo())
        self._completion_adapter.add_observer(
            lambda _old, _new: self._reset_completion()
        )
        self._highlight_transform.add_observer(
            lambda _old, _new: self._apply_highlight_transform()
        )
        self.declare_persistence_field(
            PersistenceField("history", "array", [], Sensitivity.SENSITIVE)
        )
        self.declare_persistence_field(
            PersistenceField("draft", "string", None, Sensitivity.SENSITIVE)
        )

    @property
    def history(self) -> tuple[str, ...]:
        return tuple(self._history)

    @property
    def persist_history(self) -> bool:
        return self._persist_history.get()

    @property
    def persist_draft(self) -> bool:
        return self._persist_draft.get()

    @property
    def draft_restored(self) -> bool:
        return self._draft_restored

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "history":
            return list(self._history)
        if key == "draft":
            return self.value or None
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key == "history":
            if not isinstance(value, list) or any(
                not isinstance(item, str) for item in value
            ):
                raise WidgetError(
                    "agent-composer.persistence: history must be a string array"
                )
            entries: list[str] = []
            for item in value:
                assert isinstance(item, str)
                entries.append(item)
            self._history.clear()
            self.import_history(entries)
            return
        if key == "draft":
            if value is None:
                self.set_text("")
                self._draft_restored = False
                return
            if not isinstance(value, str):
                raise WidgetError(
                    "agent-composer.persistence: draft must be text or null"
                )
            self.set_text(value)
            self._draft_restored = True
            return
        super().restore_persistence_field(key, value)

    @property
    def undo_depth(self) -> int:
        return len(self._undo)

    @property
    def redo_depth(self) -> int:
        return len(self._redo)

    @property
    def completion_pending(self) -> bool:
        return self._pending_completion_id is not None

    @property
    def completion_candidates(self) -> tuple[AgentCompletionCandidate, ...]:
        return self._completion_candidates

    @property
    def submission_pending(self) -> bool:
        return self._submission_pending

    @property
    def paste_region(self) -> ComposerPasteRegion | None:
        return self._paste_region

    @property
    def rejected_pastes(self) -> int:
        return self._rejected_pastes

    @property
    def stripped_paste_codepoints(self) -> int:
        return self._stripped_paste_codepoints

    def set_submission_handler(self, handler: SubmissionHandler | None) -> None:
        if handler is not None and not callable(handler):
            raise TypeError("submission handler must be callable or None")
        self._submission_handler = handler

    def _snapshot(self) -> _Snapshot:
        cursor_line = self.buffer.find_line(self.cursor.line_id) or 0
        anchor_line: int | None = None
        anchor_grapheme = 0
        if self.has_selection:
            start, end = self.selection
            anchor = start if self.cursor == end else end
            anchor_line = self.buffer.find_line(anchor.line_id) or 0
            anchor_grapheme = anchor.grapheme
        return _Snapshot(
            self.value,
            cursor_line,
            self.cursor.grapheme,
            anchor_line,
            anchor_grapheme,
        )

    def _restore(self, snapshot: _Snapshot) -> None:
        self._suppress_undo = True
        try:
            self.set_text(snapshot.text)
            line = min(snapshot.cursor_line, self.buffer.size - 1)
            self.set_cursor(
                TextLocation(
                    self.buffer.line(line).id,
                    min(
                        snapshot.cursor_grapheme,
                        grapheme_count(self.buffer.plain_line(line)),
                    ),
                )
            )
            if snapshot.anchor_line is not None:
                anchor_line = min(snapshot.anchor_line, self.buffer.size - 1)
                anchor = TextLocation(
                    self.buffer.line(anchor_line).id,
                    min(
                        snapshot.anchor_grapheme,
                        grapheme_count(self.buffer.plain_line(anchor_line)),
                    ),
                )
                current = self.cursor
                self.set_cursor(anchor)
                self.set_cursor(current, True)
        finally:
            self._suppress_undo = False

    def _push_undo(self, snapshot: _Snapshot) -> None:
        if self._undo and self._undo[-1] == snapshot:
            return
        self._undo.append(snapshot)
        self._undo_size_bytes += snapshot.bytes
        self._redo.clear()
        self._trim_undo()

    def _trim_undo(self) -> None:
        while self._undo and (
            len(self._undo) > self._undo_capacity.get()
            or self._undo_size_bytes > self._undo_bytes.get()
        ):
            self._undo_size_bytes -= self._undo.popleft().bytes
        while len(self._redo) > self._undo_capacity.get():
            self._redo.popleft()

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        selected = self._undo.pop()
        self._undo_size_bytes -= selected.bytes
        self._restore(selected)
        self._reset_history_navigation()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        current = self._snapshot()
        self._undo.append(current)
        self._undo_size_bytes += current.bytes
        self._restore(self._redo.pop())
        self._trim_undo()
        self._reset_history_navigation()
        return True

    def _trim_history(self) -> None:
        while len(self._history) > self._history_capacity.get():
            self._history.popleft()
        self._reset_history_navigation()

    def _reset_history_navigation(self) -> None:
        self._history_index = None
        self._history_scratch = ""

    def _recall_history(self, value: str) -> bool:
        self.set_text(value)
        self.move_document_edge(True)
        return True

    def history_previous(self) -> bool:
        if not self._history:
            return False
        if self._history_index is None:
            self._history_scratch = self.value
            self._history_index = len(self._history) - 1
        elif self._history_index > 0:
            self._history_index -= 1
        else:
            return False
        return self._recall_history(self._history[self._history_index])

    def history_next(self) -> bool:
        if self._history_index is None:
            return False
        if self._history_index + 1 < len(self._history):
            self._history_index += 1
            return self._recall_history(self._history[self._history_index])
        scratch = self._history_scratch
        self._history_index = None
        self._history_scratch = ""
        return self._recall_history(scratch)

    def import_history(self, entries: Sequence[str]) -> int:
        if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
            raise TypeError("history import requires a sequence of strings")
        imported = 0
        for entry in entries:
            if not isinstance(entry, str):
                raise TypeError("history entries must be strings")
            clean = self._sanitize_paste(entry, False, len(entry.encode("utf-8")))
            if clean:
                self._history.append(clean)
                imported += 1
        self._trim_history()
        return imported

    def _sanitize_paste(
        self, value: str, transport_truncated: bool, source_bytes: int
    ) -> str | None:
        effective = source_bytes or len(value.encode("utf-8"))
        if transport_truncated or effective > self._max_paste_bytes.get():
            self._rejected_pastes += 1
            self._diagnose(
                "agent-composer.paste: payload exceeds the configured composer bound"
            )
            return None
        clean = sanitize(
            value,
            SanitizeOptions(
                control=ControlPolicy.DROP,
                preserve_tabs=True,
            ),
        )
        self._stripped_paste_codepoints += max(0, len(value) - len(clean))
        return clean

    def paste(
        self,
        value: str,
        *,
        bracketed: bool = False,
        transport_truncated: bool = False,
        source_bytes: int = 0,
    ) -> bool:
        if not isinstance(value, str):
            raise TypeError("composer paste must be a string")
        return self._paste_text(
            value,
            bracketed=bracketed,
            transport_truncated=transport_truncated,
            source_bytes=source_bytes,
        )

    def _paste_text(
        self,
        value: str,
        *,
        bracketed: bool,
        transport_truncated: bool,
        source_bytes: int,
    ) -> bool:
        effective = source_bytes or len(value.encode("utf-8"))
        clean = self._sanitize_paste(value, transport_truncated, effective)
        if clean is None:
            return False
        begin = self.selection[0] if self.has_selection else self.cursor
        if not self.insert(clean):
            return False
        self._paste_region = ComposerPasteRegion(
            begin, self.cursor, bracketed, transport_truncated, effective
        )
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _on_text_will_change(self) -> None:
        if not self._suppress_undo:
            self._pending_snapshot = self._snapshot()

    def _on_text_did_change(self) -> None:
        if not self._suppress_undo and self._pending_snapshot is not None:
            self._push_undo(self._pending_snapshot)
        self._pending_snapshot = None
        self._paste_region = None
        self.cancel_completion()
        self._completion_candidates = ()
        self._apply_highlight_transform()

    def _on_text_change_cancelled(self) -> None:
        self._pending_snapshot = None

    def _apply_highlight_transform(self) -> None:
        name = self._highlight_transform.get()
        if not name or self.tree is None or self.tree.transform_registry is None:
            return
        registry = self.tree.transform_registry
        if registry.placement(name) is TransformPlacement.MANAGED_WORKER:
            self.set_highlights(())
            self._diagnose(
                "agent-composer.highlight: managed-worker transforms cannot run on the UI writer"
            )
            return
        result = registry.apply(
            name,
            {
                "text": self.value,
                "cursor": {
                    "line_id": self.cursor.line_id,
                    "grapheme": self.cursor.grapheme,
                },
            },
        )
        if not result.ok or not isinstance(result.value, list):
            self.set_highlights(())
            self._diagnose(
                f"agent-composer.highlight: {result.error or 'expected an array result'}"
            )
            return
        rules: list[TextHighlightRule] = []
        for index, item in enumerate(result.value[:64]):
            if (
                not isinstance(item, Mapping)
                or not isinstance(item.get("name"), str)
                or not isinstance(item.get("needle"), str)
            ):
                self.set_highlights(())
                self._diagnose(
                    f"agent-composer.highlight: malformed rule at index {index}"
                )
                return
            rules.append(
                TextHighlightRule(
                    item["name"],
                    item["needle"],
                    item.get("case_sensitive", True) is True,
                )
            )
        try:
            self.set_highlights(rules)
        except (TypeError, ValueError) as error:
            self.set_highlights(())
            self._diagnose(f"agent-composer.highlight: {error}")

    def _reset_completion(self) -> None:
        self.cancel_completion()
        self._completion_candidates = ()

    def request_completion(self) -> bool:
        self._reset_completion()
        name = self._completion_adapter.get()
        if (
            not name
            or self._completions is None
            or self._scheduler is None
            or self.tree is None
        ):
            self._diagnose(
                "agent-composer.complete: registered adapter and scheduler are required"
            )
            return False
        registration = self._completions.lookup(name)
        if registration is None:
            self._diagnose(
                f"agent-composer.complete: unknown registered adapter {name!r}"
            )
            return False
        adapter = registration.adapter
        self._next_completion_id += 1
        request_id = self._next_completion_id
        self._pending_completion_id = request_id
        budget = self._completion_budget_ms.get()
        owner = weakref.ref(self)

        def timeout() -> None:
            selected = owner()
            if selected is not None and selected._pending_completion_id == request_id:
                if selected._completion_cancel is not None:
                    try:
                        selected._completion_cancel()
                    except Exception as error:
                        selected._diagnose(
                            f"agent-composer.complete: cancellation failed: {error}"
                        )
                    selected._completion_cancel = None
                selected._finish_completion(
                    request_id, AgentCompletionResult.failure("request timed out")
                )

        self._completion_timer = self._scheduler.call_later(
            budget, timeout, self.widget_scope
        )
        queue = self.tree.queue
        coalesce_key = f"agent-composer-completion:{self.identifier}"

        def sink(result: AgentCompletionResult) -> None:
            selected = owner()
            if selected is None:
                return
            if not isinstance(result, AgentCompletionResult):
                result = AgentCompletionResult.failure(
                    "adapter returned a non-AgentCompletionResult value"
                )

            def finish(completion: AgentCompletionResult = result) -> None:
                current = owner()
                if current is not None:
                    current._finish_completion(request_id, completion)

            posted = queue.post(
                Message(
                    Lane.PROVIDER,
                    finish,
                    coalesce_key=coalesce_key,
                    replace_on_coalesce=True,
                )
            )
            if posted is PostResult.REJECTED:
                with selected._async_counter_lock:
                    selected._dropped_completion_results += 1

        request = AgentCompletionRequest(
            request_id,
            self.value,
            self.cursor,
            budget,
            self._completion_limit.get(),
        )
        try:
            cancel = adapter(request, sink)
            if cancel is not None and not callable(cancel):
                raise TypeError(
                    "completion adapter cancellation must be callable or None"
                )
            self._completion_cancel = cancel
        except Exception as error:
            self._finish_completion(
                request_id, AgentCompletionResult.failure(str(error))
            )
            return False
        return True

    def _finish_completion(
        self, request_id: int, result: AgentCompletionResult
    ) -> None:
        if self._pending_completion_id != request_id:
            return
        if self._scheduler is not None and self._completion_timer:
            self._scheduler.cancel(self._completion_timer)
        self._completion_timer = 0
        self._pending_completion_id = None
        self._completion_cancel = None
        if not result.ok:
            self._completion_candidates = ()
            self._diagnose(
                f"agent-composer.complete: {result.error or 'adapter failed'}"
            )
            return
        candidates: list[AgentCompletionCandidate] = []
        limit = self._completion_limit.get()
        options = SanitizeOptions(control=ControlPolicy.DROP)
        for candidate in result.candidates:
            if len(candidates) == limit:
                break
            if not isinstance(candidate, AgentCompletionCandidate):
                continue
            insert_text = sanitize(candidate.insert_text, options)
            display = sanitize(candidate.display, options) or insert_text
            detail = sanitize(candidate.detail, options)
            if (
                not insert_text
                or len(insert_text.encode("utf-8")) > _MAX_COMPLETION_TEXT_BYTES
                or len(display.encode("utf-8")) > _MAX_COMPLETION_TEXT_BYTES
                or len(detail.encode("utf-8")) > _MAX_COMPLETION_DETAIL_BYTES
            ):
                continue
            candidates.append(AgentCompletionCandidate(insert_text, display, detail))
        self._completion_candidates = tuple(candidates)
        self.mark_invalidated(InvalidationClass.PAINT)

    def cancel_completion(self) -> None:
        if self._pending_completion_id is None:
            return
        if self._scheduler is not None and self._completion_timer:
            self._scheduler.cancel(self._completion_timer)
        self._completion_timer = 0
        if self._completion_cancel is not None:
            try:
                self._completion_cancel()
            except Exception as error:
                self._diagnose(f"agent-composer.complete: cancellation failed: {error}")
        self._completion_cancel = None
        self._pending_completion_id = None

    def apply_completion(self, index: int) -> bool:
        if type(index) is not int or not 0 <= index < len(self._completion_candidates):
            return False
        text = self._completion_candidates[index].insert_text
        self._completion_candidates = ()
        return self.insert(text)

    def expand_template(
        self, name: str, parameters: Mapping[str, Any] | None = None
    ) -> bool:
        if self._templates is None:
            self._diagnose("agent-composer.template: template registry is unavailable")
            return False
        try:
            expanded = self._templates.expand(name, parameters)
        except (TypeError, ValueError) as error:
            self._diagnose(f"agent-composer.template: {error}")
            return False
        return self.insert(expanded)

    def open_external_editor(self) -> bool:
        if self._editor is None:
            self._diagnose(
                "agent-composer.external_editor: managed editor service is unavailable"
            )
            return False
        try:
            edited = self._editor.edit(self.value)
        except Exception as error:
            self._diagnose(f"agent-composer.external_editor: {error}")
            return False
        if edited is None:
            return False
        if not isinstance(edited, str):
            self._diagnose("agent-composer.external_editor: editor returned non-text")
            return False
        source_bytes = len(edited.encode("utf-8"))
        clean = self._sanitize_paste(edited, False, source_bytes)
        if clean is None:
            return False
        self.set_text(clean)
        self.move_document_edge(True)
        self._paste_region = ComposerPasteRegion(
            TextLocation(self.buffer.line(0).id),
            self.cursor,
            False,
            False,
            source_bytes,
        )
        return True

    def submit(self) -> bool:
        if self._submission_pending or not self.value:
            return False
        draft = self.value
        self._reset_history_navigation()
        submission_handler = self._submission_handler
        if submission_handler is None:
            self._history.append(draft)
            self._trim_history()
            self.emit_event("text.submitted", {"value": draft})
            self.set_text("")
            return True
        if self._scheduler is None or self.tree is None:
            self._diagnose(
                "agent-composer.submit: scheduler is required for async submission"
            )
            return False
        self._next_submission_id += 1
        request_id = self._next_submission_id
        self._pending_submission_id = request_id
        self._submission_pending = True
        self._pending_submission_draft = draft
        owner = weakref.ref(self)
        queue = self.tree.queue if self.tree is not None else None
        coalesce_key = f"agent-composer-submission:{self.identifier}"

        def timeout() -> None:
            selected = owner()
            if (
                selected is None
                or not selected._submission_pending
                or selected._pending_submission_id != request_id
            ):
                return
            with selected._async_counter_lock:
                selected._submission_timeouts += 1
            if selected._submission_cancel is not None:
                try:
                    selected._submission_cancel()
                except Exception as error:
                    selected._diagnose(
                        f"agent-composer.submit: cancellation failed: {error}"
                    )
                selected._submission_cancel = None
            selected._finish_submission(request_id, False, "submission timed out")

        self._submission_timer = self._scheduler.call_later(
            self._submission_timeout_ms, timeout, self.widget_scope
        )

        def done(ok: bool, error: str = "") -> None:
            if type(ok) is not bool or not isinstance(error, str):
                raise TypeError(
                    "submission completion requires boolean status and text error"
                )
            selected = owner()
            if queue is None or selected is None:
                return

            def finish() -> None:
                selected = owner()
                if selected is not None:
                    selected._finish_submission(request_id, ok, error)

            posted = queue.post(
                Message(
                    Lane.PROVIDER,
                    finish,
                    coalesce_key=coalesce_key,
                    replace_on_coalesce=True,
                )
            )
            if posted is PostResult.REJECTED:
                with selected._async_counter_lock:
                    selected._dropped_submission_results += 1

        try:
            cancel = submission_handler(draft, done)
            if cancel is not None and not callable(cancel):
                raise TypeError("submission cancellation must be callable or None")
            self._submission_cancel = cancel
        except Exception as error:
            self._finish_submission(request_id, False, str(error))
            return False
        return True

    def _finish_submission(self, request_id: int, ok: bool, error: str) -> None:
        if not self._submission_pending or self._pending_submission_id != request_id:
            return
        if self._scheduler is not None and self._submission_timer:
            self._scheduler.cancel(self._submission_timer)
        self._submission_timer = 0
        self._submission_pending = False
        self._pending_submission_id = 0
        self._submission_cancel = None
        if not ok:
            self._pending_submission_draft = ""
            self._diagnose(f"agent-composer.submit: {error or 'submission failed'}")
            return
        draft = self._pending_submission_draft
        self._pending_submission_draft = ""
        self._history.append(draft)
        self._trim_history()
        self.emit_event("text.submitted", {"value": draft})
        if self.value == draft:
            self.set_text("")

    def _cancel_submission(self) -> None:
        if not self._submission_pending:
            return
        if self._scheduler is not None and self._submission_timer:
            self._scheduler.cancel(self._submission_timer)
        self._submission_timer = 0
        if self._submission_cancel is not None:
            try:
                self._submission_cancel()
            except Exception as error:
                self._diagnose(f"agent-composer.submit: cancellation failed: {error}")
        self._submission_cancel = None
        self._submission_pending = False
        self._pending_submission_id = 0
        self._pending_submission_draft = ""

    def cancel_or_clear(self) -> bool:
        if self._submission_pending:
            self._cancel_submission()
            return True
        if not self.value:
            return False
        self.set_text("")
        return True

    def _use_direct_key_handler(self) -> bool:
        return False

    @staticmethod
    def _default_key(context: EventContext) -> bool:
        selected = context.current
        if not isinstance(selected, AgentComposer):
            return False
        payload = context.event.payload
        key = payload.get("key", "") if isinstance(payload, Mapping) else ""
        command: tuple[str, dict[str, Any] | None] | None = None
        clear_copy = False
        if key == "Enter":
            command = "composer.submit", None
        elif key == "Ctrl+J":
            command = "text.insert", {"text": "\n"}
        elif key == "Alt+Up":
            command = "composer.history.previous", None
        elif key == "Alt+Down":
            command = "composer.history.next", None
        elif key == "Ctrl+Z":
            command = "composer.undo", None
        elif key == "Ctrl+Shift+Z":
            command = "composer.redo", None
        elif key == "Ctrl+Space":
            command = "composer.complete", None
        elif key == "Esc":
            command = "composer.cancel", None
        elif key in {"Left", "Shift+Left", "Right", "Shift+Right"}:
            command = (
                "text.move_cursor",
                {
                    "delta": -1 if "Left" in key else 1,
                    "extend": key.startswith("Shift+"),
                },
            )
        elif key in {"Up", "Shift+Up", "Down", "Shift+Down"}:
            command = (
                "text.move_line",
                {
                    "delta": -1 if "Up" in key else 1,
                    "extend": key.startswith("Shift+"),
                },
            )
        elif key in {"Backspace", "Delete"}:
            command = (
                "text.delete",
                {"direction": "forward" if key == "Delete" else "backward"},
            )
        elif key == "Ctrl+A":
            command = "text.select", {"mode": "all"}
        elif key == "Ctrl+C" and selected.has_selection:
            command = "text.copy", None
            clear_copy = True
        elif key == "Ctrl+X":
            command = "text.cut", None
        elif key == "Ctrl+V":
            command = "text.paste", None
        elif key in {"Home", "End", "Shift+Home", "Shift+End"}:
            command = (
                "text.move_boundary",
                {
                    "scope": "line",
                    "edge": "end" if "End" in key else "start",
                    "extend": key.startswith("Shift+"),
                },
            )
        elif key in {"Ctrl+Home", "Ctrl+End", "Ctrl+Shift+Home", "Ctrl+Shift+End"}:
            command = (
                "text.move_boundary",
                {
                    "scope": "document",
                    "edge": "end" if "End" in key else "start",
                    "extend": "Shift" in key,
                },
            )
        if command is None:
            return False
        context.dispatch_command(command[0], command[1])
        if clear_copy:
            selected.clear_selection()
        return True

    @staticmethod
    def _command_result(ok: bool, error: str) -> CommandResult:
        return CommandResult.completed() if ok else CommandResult.failed(error)

    def _register_composer_commands(self) -> None:
        commands = self._composer_commands
        if commands is None:
            return
        definitions = (
            ("composer.submit", "Submit prompt", ()),
            ("composer.cancel", "Cancel submission or clear draft", ()),
            ("composer.history.previous", "Recall previous prompt", ()),
            ("composer.history.next", "Recall next prompt", ()),
            ("composer.undo", "Undo composer edit", ()),
            ("composer.redo", "Redo composer edit", ()),
            ("composer.complete", "Request prompt completion", ()),
            (
                "composer.completion.apply",
                "Apply completion candidate",
                (ArgField("index", ArgKind.INTEGER, required=True),),
            ),
            (
                "composer.template.expand",
                "Expand prompt template",
                (
                    ArgField("name", ArgKind.STRING, required=True),
                    ArgField("parameters", ArgKind.OBJECT, sensitive=True),
                ),
            ),
            ("composer.external_editor", "Edit prompt externally", ()),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)
        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[AgentComposer, CommandContext], CommandResult],
            enabled: Callable[[AgentComposer, CommandContext], bool] | None = None,
        ) -> None:
            def guarded(context: CommandContext) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("agent composer was destroyed")
                    if selected is None
                    else handler(selected, context)
                )

            def can_run(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            self._composer_command_handlers.append(
                commands.add_handler(
                    command_id,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    can_run if enabled is not None else None,
                    guarded,
                )
            )

        add(
            "composer.submit",
            lambda selected, _context: selected._command_result(
                selected.submit(), "agent-composer.submit: draft is empty or pending"
            ),
            lambda selected, _context: (
                not selected.submission_pending and bool(selected.value)
            ),
        )
        add(
            "composer.cancel",
            lambda selected, _context: selected._command_result(
                selected.cancel_or_clear(),
                "agent-composer.cancel: nothing to cancel or clear",
            ),
        )
        add(
            "composer.history.previous",
            lambda selected, _context: selected._command_result(
                selected.history_previous(), "agent-composer.history: no previous entry"
            ),
        )
        add(
            "composer.history.next",
            lambda selected, _context: selected._command_result(
                selected.history_next(), "agent-composer.history: no next entry"
            ),
        )
        add(
            "composer.undo",
            lambda selected, _context: selected._command_result(
                selected.undo(), "agent-composer.undo: stack is empty"
            ),
        )
        add(
            "composer.redo",
            lambda selected, _context: selected._command_result(
                selected.redo(), "agent-composer.redo: stack is empty"
            ),
        )
        add(
            "composer.complete",
            lambda selected, _context: selected._command_result(
                selected.request_completion(),
                "agent-composer.complete: request was not started",
            ),
        )
        add(
            "composer.completion.apply",
            lambda selected, context: selected._command_result(
                selected.apply_completion(int(context.args.get("index", -1))),
                "agent-composer.completion: unknown candidate",
            ),
        )
        add(
            "composer.template.expand",
            lambda selected, context: selected._command_result(
                selected.expand_template(
                    str(context.args.get("name", "")),
                    context.args.get("parameters", {}),
                ),
                "agent-composer.template: expansion failed",
            ),
        )
        add(
            "composer.external_editor",
            lambda selected, _context: selected._command_result(
                selected.open_external_editor(),
                "agent-composer.external_editor: edit was not applied",
            ),
            lambda selected, _context: selected._editor is not None,
        )

    def on_mount(self) -> None:
        super().on_mount()
        if self.tree is None:
            return
        self._composer_commands = self.tree.command_registry
        self._completions = self.tree.agent_completion_registry
        self._templates = self.tree.prompt_template_registry
        self._editor = self.tree.composer_external_editor
        self._scheduler = self.tree.scheduler
        self._register_composer_commands()
        if self.tree.router is not None:
            self.tree.router.set_default_key_handler("AgentComposer", self._default_key)
        self._apply_highlight_transform()

    def _detach_composer_services(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        completion_timer, self._completion_timer = self._completion_timer, 0
        completion_cancel, self._completion_cancel = self._completion_cancel, None
        self._pending_completion_id = None
        self._completion_candidates = ()
        submission_timer, self._submission_timer = self._submission_timer, 0
        submission_cancel, self._submission_cancel = self._submission_cancel, None
        self._submission_pending = False
        self._pending_submission_id = 0
        self._pending_submission_draft = ""
        self._submission_handler = None
        commands, self._composer_commands = self._composer_commands, None
        handlers = tuple(self._composer_command_handlers)
        self._composer_command_handlers.clear()
        self._completions = None
        self._templates = None
        self._editor = None
        errors: list[BaseException] = []
        if scheduler is not None and completion_timer:
            try:
                scheduler.cancel(completion_timer)
            except BaseException as error:
                errors.append(error)
        if completion_cancel is not None:
            try:
                completion_cancel()
            except BaseException as error:
                errors.append(error)
        if scheduler is not None and submission_timer:
            try:
                scheduler.cancel(submission_timer)
            except BaseException as error:
                errors.append(error)
        if submission_cancel is not None:
            try:
                submission_cancel()
            except BaseException as error:
                errors.append(error)
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent composer service detach failed", errors)

    def on_unmount(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_composer_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent composer unmount failed", errors)

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_composer_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent composer disposal failed", errors)

    def _extra_marked_location(self, line_id: int, grapheme: int) -> bool:
        region = self._paste_region
        if region is None:
            return False
        begin_line = self.buffer.find_line(region.begin.line_id)
        end_line = self.buffer.find_line(region.end.line_id)
        current_line = self.buffer.find_line(line_id)
        if (
            begin_line is None
            or end_line is None
            or current_line is None
            or not begin_line <= current_line <= end_line
        ):
            return False
        begin = region.begin.grapheme if current_line == begin_line else 0
        end = (
            region.end.grapheme
            if current_line == end_line
            else grapheme_count(self.buffer.plain_line(current_line))
        )
        return begin <= grapheme < end

    def _extra_marked_style(self) -> Style:
        style = self.resolved_part_style("paste-region")
        return replace(style, attrs=style.attrs | Attr.UNDERLINE)

    @property
    def style_parts(self) -> tuple[str, ...]:
        return (
            *super().style_parts,
            "paste-region",
            "completion",
            "restored-draft",
        )

    def on_paint(self, painter: Painter) -> None:
        super().on_paint(painter)
        if not self._completion_candidates or self.content_rect.empty:
            return
        candidate = self._completion_candidates[0]
        summary = f"› {candidate.display}"
        if len(self._completion_candidates) > 1:
            summary += f"  (+{len(self._completion_candidates) - 1})"
        style = self.resolved_part_style("completion")
        style = replace(style, attrs=style.attrs | Attr.REVERSE)
        painter.write_text(
            Point(self.content_rect.origin.x, self.content_rect.bottom - 1),
            summary,
            style,
        )

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        with self._async_counter_lock:
            dropped_completion_results = self._dropped_completion_results
            submission_timeouts = self._submission_timeouts
            dropped_submission_results = self._dropped_submission_results
        output["accessibility"]["description"] = (
            "prompt composer; submission pending"
            if self._submission_pending
            else (
                f"prompt composer; {len(self._completion_candidates)} completion candidates"
                if self._completion_candidates
                else "prompt composer"
            )
        )
        output["agent_composer"] = {
            "history_capacity": self._history_capacity.get(),
            "history_size": len(self._history),
            "history_position": self._history_index,
            "undo_capacity": self._undo_capacity.get(),
            "undo_bytes": self._undo_bytes.get(),
            "undo_depth": len(self._undo),
            "redo_depth": len(self._redo),
            "max_paste_bytes": self._max_paste_bytes.get(),
            "rejected_pastes": self._rejected_pastes,
            "stripped_paste_codepoints": self._stripped_paste_codepoints,
            "paste_region": (
                None
                if self._paste_region is None
                else {
                    "begin": {
                        "line_id": self._paste_region.begin.line_id,
                        "grapheme": self._paste_region.begin.grapheme,
                    },
                    "end": {
                        "line_id": self._paste_region.end.line_id,
                        "grapheme": self._paste_region.end.grapheme,
                    },
                    "bracketed": self._paste_region.bracketed,
                    "source_bytes": self._paste_region.source_bytes,
                    "transport_truncated": self._paste_region.transport_truncated,
                }
            ),
            "completion_adapter": self._completion_adapter.get(),
            "completion_budget_ms": self._completion_budget_ms.get(),
            "completion_candidates_limit": self._completion_limit.get(),
            "completion_pending": self._pending_completion_id is not None,
            "completion_results": [
                {"display": candidate.display, "detail": candidate.detail}
                for candidate in self._completion_candidates
            ],
            "dropped_completion_results": dropped_completion_results,
            "highlight_transform": self._highlight_transform.get(),
            "submission_timeout_ms": self._submission_timeout_ms,
            "submission_pending": self._submission_pending,
            "submission_timeouts": submission_timeouts,
            "dropped_submission_results": dropped_submission_results,
            "persist_history": self._persist_history.get(),
            "persist_draft": self._persist_draft.get(),
            "draft_restored": self._draft_restored,
            "template_registry": self._templates is not None,
            "external_editor": self._editor is not None,
        }
        return output
