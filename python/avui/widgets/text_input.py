"""Native single-line TextInput control (AVUI-WID-015)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import Enum
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    valid_command_id,
)
from avui.core import Availability, Enablement, Point, Rect, Size
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, Cursor, CursorShape, Painter
from avui.style import GlyphSet
from avui.text import (
    CellIndex,
    GraphemeIndex,
    cell_to_grapheme,
    grapheme_count,
    grapheme_to_cell,
    graphemes,
    sanitize,
)
from avui.widget import (
    ClipboardService,
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    TextValidatorRegistry,
    Widget,
    WidgetConfig,
    WidgetError,
)

from .text import cell_window, display_width, ellipsize


class TextInputMode(str, Enum):
    CONTROLLED = "controlled"
    UNCONTROLLED = "uncontrolled"


class _WordKind(str, Enum):
    SPACE = "space"
    WORD = "word"
    PUNCTUATION = "punctuation"


def _input_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise ArgumentError(
            "TextInput requires a WidgetConfig",
            parameter="config",
            source="avui.widgets.TextInput.__init__",
        )
    return replace(
        config,
        type_name="TextInput" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "text-input",
        focusable=True,
        activation_command="",
    )


def _bounded_graphemes(value: str, count: int) -> str:
    if count < 0:
        raise ArgumentError(
            "grapheme bound must be non-negative",
            parameter="count",
            source="avui.widgets.text_input._bounded_graphemes",
        )
    return "".join(graphemes(value)[:count])


def _normalize_validator(value: str) -> str:
    if value and not valid_command_id(value):
        raise PropertyError(
            "text-input.validate: expected a namespaced registered validator name"
        )
    return value


def _normalize_max_length(value: int) -> int:
    if value < 0 or value >= 2**63:
        raise PropertyError(
            "text-input.max_length: expected a non-negative signed 64-bit "
            "grapheme bound"
        )
    return value


def _normalize_mode(value: str) -> str:
    if value not in {mode.value for mode in TextInputMode}:
        raise PropertyError(
            "text-input.mode: expected controlled or uncontrolled"
        )
    return value


def _payload_text(context: EventContext) -> str:
    payload = context.event.payload
    if not isinstance(payload, Mapping):
        return ""
    value = payload.get("text")
    return value if isinstance(value, str) else ""


def _payload_key(context: EventContext) -> str:
    payload = context.event.payload
    if not isinstance(payload, Mapping):
        return ""
    value = payload.get("key")
    return value if isinstance(value, str) else ""


def _payload_x(context: EventContext) -> int:
    payload = context.event.payload
    if not isinstance(payload, Mapping):
        return 0
    value = payload.get("x")
    return value if type(value) is int else 0


class TextInput(Widget):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_input_config(config))
        host = self.properties
        self._value = Property(
            host,
            "value",
            PropertyDeclaration(
                str,
                "",
                normalize=self._normalize_value,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._placeholder = Property(
            host,
            "placeholder",
            PropertyDeclaration(
                str,
                "",
                normalize=self._single_line,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._read_only = Property(
            host,
            "read_only",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )
        self._password = Property(
            host,
            "password",
            PropertyDeclaration(
                bool,
                False,
                normalize=self._normalize_password,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._validate = Property(
            host,
            "validate",
            PropertyDeclaration(
                str,
                "",
                normalize=_normalize_validator,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._max_length = Property(
            host,
            "max_length",
            PropertyDeclaration(
                int,
                0,
                normalize=_normalize_max_length,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._mode = Property(
            host,
            "mode",
            PropertyDeclaration(
                str,
                TextInputMode.UNCONTROLLED.value,
                normalize=_normalize_mode,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )

        self._mode_value = TextInputMode.UNCONTROLLED
        self._cursor = GraphemeIndex()
        self._selection_anchor: GraphemeIndex | None = None
        self._invalid = False
        self._validation_message = ""
        self._validation_failures = 0
        self._scroll_cell = 0
        self._pointer_selecting = False
        self._value_persistence_declared = False
        self._applying_edit = False

        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._validators: TextValidatorRegistry | None = None
        self._clipboard: ClipboardService | None = None
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        self.declare_interaction_dimension(
            "editing", ("idle", "editing"), "idle"
        )
        self.declare_interaction_dimension(
            "invalid", ("valid", "invalid"), "valid"
        )
        self._value.add_observer(self._value_changed)
        self._password.add_observer(self._password_changed)
        self._validate.add_observer(self._validator_changed)
        self._max_length.add_observer(self._max_length_changed)
        self._mode.add_observer(self._mode_changed)

    @staticmethod
    def _single_line(raw: str) -> str:
        if not isinstance(raw, str):
            raise PropertyError("text-input value must be a string")
        output: list[str] = []
        index = 0
        while index < len(raw):
            character = raw[index]
            if character == "\r":
                output.append(" ")
                if index + 1 < len(raw) and raw[index + 1] == "\n":
                    index += 1
            elif character == "\n":
                output.append(" ")
            else:
                output.append(character)
            index += 1
        return sanitize("".join(output))

    def _normalize_value(self, raw: str) -> str:
        value = self._single_line(raw)
        maximum = self._max_length.get() if hasattr(self, "_max_length") else 0
        return _bounded_graphemes(value, maximum) if maximum > 0 else value

    def _normalize_password(self, password: bool) -> bool:
        if password and self._value_persistence_declared:
            raise PropertyError(
                "text-input.password: persisted values cannot become password values"
            )
        return password

    @staticmethod
    def _command_error(action: str, detail: str) -> str:
        return f"text-input.{action}: {detail}"

    @property
    def value_property(self) -> Property[str]:
        return self._value

    @property
    def placeholder_property(self) -> Property[str]:
        return self._placeholder

    @property
    def read_only_property(self) -> Property[bool]:
        return self._read_only

    @property
    def password_property(self) -> Property[bool]:
        return self._password

    @property
    def validate_property(self) -> Property[str]:
        return self._validate

    @property
    def max_length_property(self) -> Property[int]:
        return self._max_length

    @property
    def mode_property(self) -> Property[str]:
        return self._mode

    @property
    def value(self) -> str:
        return self._value.get()

    def set_value(self, value: str) -> bool:
        return self._value.set(self._single_line(value))

    @property
    def placeholder(self) -> str:
        return self._placeholder.get()

    def set_placeholder(self, value: str) -> bool:
        return self._placeholder.set(self._single_line(value))

    @property
    def read_only(self) -> bool:
        return self._read_only.get()

    def set_read_only(self, read_only: bool) -> bool:
        return self._read_only.set(read_only)

    @property
    def password(self) -> bool:
        return self._password.get()

    def set_password(self, password: bool) -> bool:
        return self._password.set(password)

    @property
    def validator_name(self) -> str:
        return self._validate.get()

    def set_validator(self, name: str) -> bool:
        return self._validate.set(name)

    @property
    def max_length(self) -> int:
        return self._max_length.get()

    def set_max_length(self, maximum: int) -> bool:
        return self._max_length.set(maximum)

    @property
    def mode(self) -> TextInputMode:
        return self._mode_value

    def set_mode(self, mode: TextInputMode) -> bool:
        if not isinstance(mode, TextInputMode):
            raise self._public_argument_failure(
                "set_mode", "mode", "text input mode must be a TextInputMode"
            )
        return self._mode.set(mode.value)

    @property
    def cursor(self) -> GraphemeIndex:
        return self._cursor

    def set_cursor(
        self,
        cursor: GraphemeIndex,
        extend_selection: bool = False,
    ) -> None:
        if not isinstance(cursor, GraphemeIndex):
            raise self._public_argument_failure(
                "set_cursor", "cursor", "text input cursor must be a GraphemeIndex"
            )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "set_cursor",
                "extend_selection",
                "text input selection extension must be a boolean",
            )
        count = grapheme_count(self.value)
        clamped = GraphemeIndex(min(max(cursor.value, 0), count))
        if extend_selection and self._selection_anchor is None:
            self._selection_anchor = self._cursor
        elif not extend_selection:
            self._selection_anchor = None
        if self._cursor == clamped and (
            not extend_selection or self._selection_anchor == self._cursor
        ):
            return
        self._cursor = clamped
        if self._selection_anchor == self._cursor:
            self._selection_anchor = None
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)

    @property
    def selection(self) -> tuple[GraphemeIndex, GraphemeIndex]:
        if self._selection_anchor is None:
            return self._cursor, self._cursor
        if self._selection_anchor.value <= self._cursor.value:
            return self._selection_anchor, self._cursor
        return self._cursor, self._selection_anchor

    @property
    def has_selection(self) -> bool:
        start, end = self.selection
        return start != end

    def select_all(self) -> None:
        self._selection_anchor = GraphemeIndex()
        self._cursor = GraphemeIndex(grapheme_count(self.value))
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)

    def clear_selection(self) -> None:
        if self._selection_anchor is None:
            return
        self._selection_anchor = None
        self.mark_invalidated(InvalidationClass.PAINT)

    @property
    def invalid(self) -> bool:
        return self._invalid

    @property
    def validation_message(self) -> str:
        return self._validation_message

    @property
    def validation_failures(self) -> int:
        return self._validation_failures

    @property
    def scroll_cell(self) -> int:
        return self._scroll_cell

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("cursor", "selection", "placeholder", "invalid")

    @property
    def redacts_text_input(self) -> bool:
        return self.password

    def _value_changed(self, _old: str, value: str) -> None:
        self._clamp_positions()
        self._keep_cursor_visible()
        if not self._applying_edit and (not self.validator_name or self.mounted):
            self._validate_candidate(value, announce=True)

    def _password_changed(self, _old: bool, password: bool) -> None:
        if password:
            self.clear_selection()
            if self._invalid:
                self._set_invalid(True, "value did not pass validation")
        self._keep_cursor_visible()

    def _validator_changed(self, _old: str, _new: str) -> None:
        if not self.validator_name or self.mounted:
            self._validate_candidate(self.value, announce=True)

    def _max_length_changed(self, _old: int, maximum: int) -> None:
        if maximum > 0 and grapheme_count(self.value) > maximum:
            self._value.set(_bounded_graphemes(self.value, maximum))

    def _mode_changed(self, _old: str, mode: str) -> None:
        self._mode_value = TextInputMode(mode)

    def _clamp_positions(self) -> None:
        count = grapheme_count(self.value)
        self._cursor = GraphemeIndex(min(self._cursor.value, count))
        if self._selection_anchor is not None:
            self._selection_anchor = GraphemeIndex(
                min(self._selection_anchor.value, count)
            )
            if self._selection_anchor == self._cursor:
                self._selection_anchor = None

    def _display_value(self) -> str:
        if not self.password:
            return self.value
        glyphs = GlyphSet.ascii()
        if self.tree is not None and self.tree.style_engine is not None:
            glyphs = self.tree.style_engine.glyphs()
        return glyphs.password_mask * grapheme_count(self.value)

    def _cell_at(self, index: GraphemeIndex) -> int:
        display = self._display_value()
        result = grapheme_to_cell(display, index)
        return result.index.value if result.ok else display_width(display)

    def _grapheme_at_cell(self, cell: int) -> GraphemeIndex:
        display = self._display_value()
        result = cell_to_grapheme(display, CellIndex(max(0, cell)))
        if result.ok:
            return result.index
        position = 0
        clusters = graphemes(display)
        for index, cluster in enumerate(clusters):
            width = display_width(cluster)
            if cell <= position + width // 2:
                return GraphemeIndex(index)
            position += width
        return GraphemeIndex(len(clusters))

    def _keep_cursor_visible(self) -> None:
        cell = self._cell_at(self._cursor)
        width = max(0, self.content_rect.size.width)
        if width == 0:
            return
        if cell < self._scroll_cell:
            self._scroll_cell = cell
        elif cell >= self._scroll_cell + width:
            self._scroll_cell = cell - width + 1
        total = display_width(self._display_value())
        maximum = total - width + 1 if total >= width else 0
        self._scroll_cell = min(self._scroll_cell, maximum)

    def _editable_reason(self) -> str | None:
        if self.read_only:
            return self._command_error("edit", "value is read-only")
        if self.enablement is Enablement.DISABLED:
            return self._command_error("edit", "widget is disabled")
        if self.availability is not Availability.AVAILABLE:
            return self._command_error("edit", "widget is unavailable")
        return None

    def _replace_selection(self, replacement: str, *, user_edit: bool) -> bool:
        start, end = self.selection
        normalized = self._single_line(replacement)
        existing_clusters = graphemes(self.value)
        selected = end.value - start.value
        if self.max_length > 0:
            retained = len(existing_clusters) - selected
            room = max(0, self.max_length - retained)
            normalized = _bounded_graphemes(normalized, room)
        inserted_clusters = graphemes(normalized)
        candidate = "".join(
            existing_clusters[: start.value]
            + inserted_clusters
            + existing_clusters[end.value :]
        )
        next_cursor = GraphemeIndex(start.value + len(inserted_clusters))
        self._validate_candidate(candidate, announce=True)

        if candidate == self.value:
            if self.mode is TextInputMode.UNCONTROLLED:
                self._cursor = next_cursor
                self._selection_anchor = None
                self._keep_cursor_visible()
                self.mark_invalidated(InvalidationClass.PAINT)
            return False

        if self.mode is TextInputMode.UNCONTROLLED:
            self._applying_edit = True
            try:
                self._value.set(candidate)
            finally:
                self._applying_edit = False
            self._cursor = next_cursor
            self._selection_anchor = None
            self._keep_cursor_visible()
        if user_edit:
            payload = self._safe_text_payload(candidate)
            payload["controlled"] = self.mode is TextInputMode.CONTROLLED
            self.emit_event("text.changed", payload)
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _apply_replacement(self, replacement: str, *, user_edit: bool) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        return self._replace_selection(replacement, user_edit=user_edit)

    def insert(self, text: str) -> bool:
        if not isinstance(text, str):
            raise self._public_argument_failure(
                "insert", "text", "text input insertion must be a string"
            )
        return self._apply_replacement(text, user_edit=True)

    def erase_backward(self) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        if not self.has_selection:
            if self._cursor.value == 0:
                return False
            self._selection_anchor = GraphemeIndex(self._cursor.value - 1)
        return self._replace_selection("", user_edit=True)

    def erase_forward(self) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        if not self.has_selection:
            if self._cursor.value >= grapheme_count(self.value):
                return False
            self._selection_anchor = GraphemeIndex(self._cursor.value + 1)
        return self._replace_selection("", user_edit=True)

    def move_cursor(self, delta: int, extend_selection: bool = False) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "move_cursor", "delta", "text cursor delta must be an integer"
            )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_cursor",
                "extend_selection",
                "text selection extension must be a boolean",
            )
        current = self._cursor.value
        count = grapheme_count(self.value)
        target = min(max(current + delta, 0), count)
        if target == current and not extend_selection:
            self.clear_selection()
            return False
        self.set_cursor(GraphemeIndex(target), extend_selection)
        return True

    @staticmethod
    def _word_kind(cluster: str) -> _WordKind:
        first = cluster[0] if cluster else ""
        if not first or ord(first) > 0x7F:
            return _WordKind.WORD
        if first.isspace():
            return _WordKind.SPACE
        if first.isalnum() or first == "_":
            return _WordKind.WORD
        return _WordKind.PUNCTUATION

    def _word_boundary(self, forward: bool) -> GraphemeIndex:
        clusters = graphemes(self.value)
        index = min(self._cursor.value, len(clusters))
        if forward:
            if index == len(clusters):
                return GraphemeIndex(index)
            current = self._word_kind(clusters[index])
            while index < len(clusters) and self._word_kind(clusters[index]) is current:
                index += 1
            while (
                index < len(clusters)
                and self._word_kind(clusters[index]) is _WordKind.SPACE
            ):
                index += 1
        else:
            while (
                index > 0
                and self._word_kind(clusters[index - 1]) is _WordKind.SPACE
            ):
                index -= 1
            if index > 0:
                previous = self._word_kind(clusters[index - 1])
                while (
                    index > 0
                    and self._word_kind(clusters[index - 1]) is previous
                ):
                    index -= 1
        return GraphemeIndex(index)

    def move_word_backward(self, extend_selection: bool = False) -> bool:
        target = self._word_boundary(False)
        if target == self._cursor:
            return False
        self.set_cursor(target, extend_selection)
        return True

    def move_word_forward(self, extend_selection: bool = False) -> bool:
        target = self._word_boundary(True)
        if target == self._cursor:
            return False
        self.set_cursor(target, extend_selection)
        return True

    def move_home(self, extend_selection: bool = False) -> bool:
        self.set_cursor(GraphemeIndex(), extend_selection)
        return True

    def move_end(self, extend_selection: bool = False) -> bool:
        self.set_cursor(GraphemeIndex(grapheme_count(self.value)), extend_selection)
        return True

    def copy_selection(self) -> bool:
        if (
            self.enablement is Enablement.DISABLED
            or self.availability is not Availability.AVAILABLE
        ):
            self._diagnose(self._command_error("copy", "widget is unavailable"))
            return False
        if self.password:
            self._diagnose(
                self._command_error("copy", "password values cannot be copied")
            )
            return False
        if not self.has_selection or self._clipboard is None:
            detail = (
                "clipboard is unavailable"
                if self._clipboard is None
                else "selection is empty"
            )
            self._diagnose(self._command_error("copy", detail))
            return False
        start, end = self.selection
        selected = "".join(graphemes(self.value)[start.value : end.value])
        try:
            copied = self._clipboard.write(selected)
        except Exception:
            copied = False
        if type(copied) is not bool or not copied:
            self._diagnose(self._command_error("copy", "clipboard write failed"))
            return False
        return True

    def cut_selection(self) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        if not self.copy_selection():
            return False
        return self._apply_replacement("", user_edit=True)

    def paste_clipboard(self) -> bool:
        if self._clipboard is None:
            self._diagnose(
                self._command_error("paste", "clipboard is unavailable")
            )
            return False
        try:
            text = self._clipboard.read()
        except Exception:
            text = None
        if text is None or not isinstance(text, str):
            self._diagnose(self._command_error("paste", "clipboard read failed"))
            return False
        return self.insert(text)

    def _validate_candidate(self, candidate: str, *, announce: bool) -> bool:
        if not self.validator_name:
            self._set_invalid(False)
            return True
        validator = (
            None
            if self._validators is None
            else self._validators.lookup(self.validator_name)
        )
        error: str | None = None
        if validator is None:
            error = f"validator {self.validator_name!r} is not registered"
        else:
            try:
                result = validator(candidate)
                if result is not None and not isinstance(result, str):
                    raise WidgetError("returned a non-string diagnostic")
                error = result
            except Exception as exception:
                error = f"validator {self.validator_name!r} failed: {exception}"
        if error is None:
            self._set_invalid(False)
            return True
        self._validation_failures += 1
        safe = (
            "value did not pass validation"
            if self.password
            else self._single_line(error)
        )
        safe = ellipsize(safe, 256, EllipsisPlacement.END)
        self._set_invalid(True, safe)
        if announce and self.mounted:
            self.emit_event(
                "text.validation_failed",
                {"validator": self.validator_name, "diagnostic": safe},
            )
        return False

    def _set_invalid(self, invalid: bool, message: str = "") -> None:
        if self._invalid == invalid and self._validation_message == message:
            return
        self._invalid = invalid
        self._validation_message = message
        self.set_interaction("invalid", "invalid" if invalid else "valid")
        self.mark_invalidated(InvalidationClass.SEMANTICS)

    def _safe_text_payload(self, candidate: str) -> dict[str, Any]:
        if self.password:
            return {
                "password": True,
                "grapheme_length": grapheme_count(candidate),
            }
        return {"value": candidate, "password": False}

    def submit(self) -> bool:
        if (
            self.enablement is Enablement.DISABLED
            or self.availability is not Availability.AVAILABLE
        ):
            self._diagnose(self._command_error("submit", "widget is unavailable"))
            return False
        if not self._validate_candidate(self.value, announce=True):
            return False
        self.emit_event("text.submitted", self._safe_text_payload(self.value))
        return True

    def declare_value_persistence(self, sensitivity: Sensitivity) -> None:
        if not isinstance(sensitivity, Sensitivity):
            raise self._public_argument_failure(
                "declare_value_persistence",
                "sensitivity",
                "text input persistence requires a Sensitivity",
            )
        if self.password:
            raise WidgetError(
                "text-input.persistence: password values are never persisted"
            )
        if self._value_persistence_declared:
            raise WidgetError(
                "text-input.persistence: value persistence already declared"
            )
        self.declare_persistence_field(
            PersistenceField("value", "string", self.value, sensitivity)
        )
        self._value_persistence_declared = True

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        commands = self._commands
        definitions = (
            (
                "text.insert",
                "Insert text",
                (ArgField("text", ArgKind.STRING, required=True, sensitive=True),),
            ),
            (
                "text.delete",
                "Delete text",
                (ArgField("direction", ArgKind.STRING, required=True),),
            ),
            (
                "text.move_cursor",
                "Move text cursor",
                (
                    ArgField("delta", ArgKind.INTEGER, required=True),
                    ArgField("extend", ArgKind.BOOLEAN),
                ),
            ),
            (
                "text.select",
                "Select text",
                (ArgField("mode", ArgKind.STRING, required=True),),
            ),
            ("text.copy", "Copy text", ()),
            ("text.cut", "Cut text", ()),
            (
                "text.paste",
                "Paste text",
                (
                    ArgField("text", ArgKind.STRING, sensitive=True),
                    ArgField("bracketed", ArgKind.BOOLEAN),
                    ArgField("truncated", ArgKind.BOOLEAN),
                    ArgField("size", ArgKind.INTEGER),
                ),
            ),
            ("text.submit", "Submit text", ()),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[TextInput, CommandContext], CommandResult],
            enabled: Callable[[TextInput, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("text input was destroyed")
                return handler(selected, context)

            self._command_handlers.append(
                commands.add_handler(
                    command_id,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    guarded_enabled if enabled is not None else None,
                    guarded_handler,
                )
            )

        def operation_result(ok: bool, error: str) -> CommandResult:
            return CommandResult.completed() if ok else CommandResult.failed(error)

        def can_edit(selected: TextInput, _context: CommandContext) -> bool:
            return selected._editable_reason() is None

        def can_copy(selected: TextInput, _context: CommandContext) -> bool:
            return (
                selected.enablement is Enablement.ENABLED
                and selected.availability is Availability.AVAILABLE
                and not selected.password
                and selected.has_selection
                and selected._clipboard is not None
            )

        def insert_handler(
            selected: TextInput, context: CommandContext
        ) -> CommandResult:
            return operation_result(
                selected.insert(str(context.args.get("text", ""))),
                selected._command_error("insert", "edit rejected"),
            )

        def delete_handler(
            selected: TextInput, context: CommandContext
        ) -> CommandResult:
            direction = context.args.get("direction", "backward")
            if direction not in {"backward", "forward"}:
                return CommandResult.failed(
                    selected._command_error(
                        "delete", "direction must be backward or forward"
                    )
                )
            deleted = (
                selected.erase_forward()
                if direction == "forward"
                else selected.erase_backward()
            )
            return operation_result(
                deleted,
                selected._command_error("delete", "nothing deleted"),
            )

        def move_handler(
            selected: TextInput, context: CommandContext
        ) -> CommandResult:
            requested = int(context.args.get("delta", 0))
            delta = min(max(requested, -(2**31)), 2**31 - 1)
            selected.move_cursor(delta, bool(context.args.get("extend", False)))
            return CommandResult.completed()

        def select_handler(
            selected: TextInput, context: CommandContext
        ) -> CommandResult:
            mode = context.args.get("mode")
            if mode == "all":
                selected.select_all()
            elif mode == "none":
                selected.clear_selection()
            else:
                return CommandResult.failed(
                    selected._command_error("select", "mode must be all or none")
                )
            return CommandResult.completed()

        def copy_handler(
            selected: TextInput, _context: CommandContext
        ) -> CommandResult:
            return operation_result(
                selected.copy_selection(),
                selected._command_error("copy", "copy failed"),
            )

        def cut_handler(
            selected: TextInput, _context: CommandContext
        ) -> CommandResult:
            return operation_result(
                selected.cut_selection(),
                selected._command_error("cut", "cut failed"),
            )

        def can_cut(selected: TextInput, _context: CommandContext) -> bool:
            return (
                selected._editable_reason() is None
                and not selected.password
                and selected.has_selection
                and selected._clipboard is not None
            )

        def paste_handler(
            selected: TextInput, context: CommandContext
        ) -> CommandResult:
            pasted = (
                selected.insert(str(context.args["text"]))
                if "text" in context.args
                else selected.paste_clipboard()
            )
            return operation_result(
                pasted,
                selected._command_error("paste", "paste failed"),
            )

        def can_paste(selected: TextInput, context: CommandContext) -> bool:
            return selected._editable_reason() is None and (
                "text" in context.args or selected._clipboard is not None
            )

        def submit_handler(
            selected: TextInput, _context: CommandContext
        ) -> CommandResult:
            return operation_result(
                selected.submit(),
                selected._command_error("submit", "validation failed"),
            )

        def can_submit(selected: TextInput, _context: CommandContext) -> bool:
            return (
                selected.enablement is Enablement.ENABLED
                and selected.availability is Availability.AVAILABLE
            )

        add("text.insert", insert_handler, can_edit)
        add("text.delete", delete_handler, can_edit)
        add("text.move_cursor", move_handler)
        add("text.select", select_handler)
        add("text.copy", copy_handler, can_copy)
        add("text.cut", cut_handler, can_cut)
        add("text.paste", paste_handler, can_paste)
        add("text.submit", submit_handler, can_submit)

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def text_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            selected.set_interaction("editing", "editing")
            context.dispatch_command("text.insert", {"text": _payload_text(context)})
            context.mark_handled()

        def paste_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            selected.set_interaction("editing", "editing")
            context.dispatch_command("text.paste", {"text": _payload_text(context)})
            context.mark_handled()

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            key = _payload_key(context)
            handled = True
            if key in {"Left", "Shift+Left"}:
                context.dispatch_command(
                    "text.move_cursor",
                    {"delta": -1, "extend": key == "Shift+Left"},
                )
            elif key in {"Right", "Shift+Right"}:
                context.dispatch_command(
                    "text.move_cursor",
                    {"delta": 1, "extend": key == "Shift+Right"},
                )
            elif key in {"Ctrl+Left", "Ctrl+Shift+Left"}:
                target = selected._word_boundary(False)
                context.dispatch_command(
                    "text.move_cursor",
                    {
                        "delta": target.value - selected.cursor.value,
                        "extend": key == "Ctrl+Shift+Left",
                    },
                )
            elif key in {"Ctrl+Right", "Ctrl+Shift+Right"}:
                target = selected._word_boundary(True)
                context.dispatch_command(
                    "text.move_cursor",
                    {
                        "delta": target.value - selected.cursor.value,
                        "extend": key == "Ctrl+Shift+Right",
                    },
                )
            elif key in {"Home", "Shift+Home"}:
                context.dispatch_command(
                    "text.move_cursor",
                    {
                        "delta": -selected.cursor.value,
                        "extend": key == "Shift+Home",
                    },
                )
            elif key in {"End", "Shift+End"}:
                context.dispatch_command(
                    "text.move_cursor",
                    {
                        "delta": grapheme_count(selected.value),
                        "extend": key == "Shift+End",
                    },
                )
            elif key == "Backspace":
                context.dispatch_command("text.delete", {"direction": "backward"})
            elif key == "Delete":
                context.dispatch_command("text.delete", {"direction": "forward"})
            elif key == "Ctrl+A":
                context.dispatch_command("text.select", {"mode": "all"})
            elif key == "Ctrl+C":
                if selected.has_selection:
                    context.dispatch_command("text.copy")
                    selected.clear_selection()
                else:
                    handled = False
            elif key == "Ctrl+X":
                context.dispatch_command("text.cut")
            elif key == "Ctrl+V":
                context.dispatch_command("text.paste", {})
            elif key == "Enter":
                context.dispatch_command("text.submit")
            else:
                handled = False
            if handled:
                selected.set_interaction("editing", "editing")
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            selected._pointer_selecting = True
            cell = selected._scroll_cell + max(
                0, _payload_x(context) - selected.content_rect.origin.x
            )
            selected.set_cursor(selected._grapheme_at_cell(cell), False)
            selected._selection_anchor = selected.cursor
            selected.set_interaction("editing", "editing")
            context.mark_handled()

        def pointer_moved(context: EventContext) -> None:
            selected = owner()
            if selected is None or not selected._pointer_selecting:
                return
            cell = selected._scroll_cell + max(
                0, _payload_x(context) - selected.content_rect.origin.x
            )
            selected.set_cursor(selected._grapheme_at_cell(cell), True)
            context.mark_handled()

        def pointer_released(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            selected._pointer_selecting = False
            if selected._selection_anchor == selected.cursor:
                selected._selection_anchor = None
            context.mark_handled()

        def focus_in(_context: EventContext) -> None:
            selected = owner()
            if selected is not None:
                selected.set_interaction("editing", "editing")

        def focus_out(_context: EventContext) -> None:
            selected = owner()
            if selected is not None:
                selected._pointer_selecting = False
                selected.set_interaction("editing", "idle")

        for event_type, handler in (
            ("input.text", text_input),
            ("input.paste", paste_input),
            ("input.key.pressed", key_input),
            ("input.mouse.pressed", pointer_pressed),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.released", pointer_released),
            ("focus.in", focus_in),
            ("focus.out", focus_out),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        self._router = owner.router
        self._validators = owner.text_validator_registry
        self._clipboard = owner.clipboard_service
        self._register_commands()
        self._register_input_handlers()
        self._validate_candidate(self.value, announce=True)

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._validators = None
        self._clipboard = None
        self._pointer_selecting = False
        errors: list[BaseException] = []
        if commands is not None:
            for handler in command_handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if router is not None:
            for handler in router_handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        try:
            self.set_interaction("editing", "idle")
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("text input runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("text input disposal failed", errors)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        display = self.placeholder if not self.value else self._display_value()
        width = max(1, display_width(display))
        return Size(min(width, available.width), 1 if available.height else 0)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del context, content
        self._keep_cursor_visible()

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        base = self.resolved_style()
        if self.read_only:
            base = replace(base, attrs=base.attrs | Attr.DIM)
        if self.invalid:
            invalid_style = self.resolved_part_style("invalid")
            invalid_style = replace(
                invalid_style, attrs=invalid_style.attrs | Attr.REVERSE
            )
            base = base.merge(invalid_style)
        painter.fill(content, base)

        if not self.value and self.placeholder:
            display = ellipsize(
                self.placeholder, content.size.width, EllipsisPlacement.END
            )
            placeholder_style = self.resolved_part_style("placeholder")
            placeholder_style = replace(
                placeholder_style,
                attrs=placeholder_style.attrs | Attr.DIM,
            )
            painter.write_text(content.origin, display, placeholder_style)
            return

        display = self._display_value()
        painter.write_text(
            content.origin,
            cell_window(display, self._scroll_cell, content.size.width),
            base,
        )
        if not self.has_selection:
            return
        start, end = self.selection
        selection_style = self.resolved_part_style("selection")
        selection_style = replace(
            selection_style, attrs=selection_style.attrs | Attr.REVERSE
        )
        cell = 0
        for index, cluster in enumerate(graphemes(display)):
            width = display_width(cluster)
            if start.value <= index < end.value and (
                cell >= self._scroll_cell
                and cell + width <= self._scroll_cell + content.size.width
            ):
                painter.write_text(
                    Point(
                        content.origin.x + cell - self._scroll_cell,
                        content.origin.y,
                    ),
                    cluster,
                    selection_style,
                )
            cell += width

    def on_cursor_request(self) -> Cursor | None:
        content = self.content_rect
        if (
            self.read_only
            or self.enablement is Enablement.DISABLED
            or self.availability is not Availability.AVAILABLE
            or content.empty
        ):
            return None
        cell = self._cell_at(self.cursor)
        if not self._scroll_cell <= cell < self._scroll_cell + content.size.width:
            return None
        return Cursor(
            Point(content.origin.x + cell - self._scroll_cell, content.origin.y),
            CursorShape.BAR,
            True,
            False,
        )

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        start, end = self.selection
        output["accessibility"] = {
            "role": "textbox",
            "password": self.password,
            "value": None if self.password else self.value,
            "description": self.validation_message if self.invalid else None,
        }
        output["text_input"] = {
            "value": None if self.password else self.value,
            "grapheme_length": grapheme_count(self.value),
            "placeholder": self.placeholder,
            "read_only": self.read_only,
            "password": self.password,
            "validate": self.validator_name,
            "max_length": self.max_length,
            "mode": self.mode.value,
            "cursor_grapheme": self.cursor.value,
            "selection_start": start.value,
            "selection_end": end.value,
            "scroll_cell": self.scroll_cell,
            "invalid": self.invalid,
            "validation_message": (
                self.validation_message if self.invalid else None
            ),
            "validation_failures": self.validation_failures,
        }
        return output


__all__ = ["TextInput", "TextInputMode"]
