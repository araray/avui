"""Native stable-key, virtualized Table (AVUI-WID-018..021)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
from functools import cmp_to_key
import heapq
import json
import math
from threading import RLock
from typing import Any, TypeAlias, cast
from uuid import uuid4
import weakref

from ._item_renderers import item_renderer
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.commands import valid_command_id
from avui.core import Point, Rect, Size
from avui.data import (
    ColumnMeta,
    JsonValue,
    MergeOutcome,
    MergePolicy,
    ModelError,
    ModelKind,
    RecordModel,
    StableKey,
    TableModel,
    TransformExecutor,
    json_type_matches,
    json_type_name,
)
from avui.events import EventContext, EventRouter
from avui.errors import ArgumentError
from avui.layout import (
    Bound,
    EllipsisPlacement,
    LayoutContext,
    Length,
    LengthKind,
    Track,
    UnitError,
    distribute,
    parse_length,
    resolve_bound,
)
from avui.render import Attr, Painter, Style
from avui.runtime import Lane, Message, PostResult, Scheduler
from avui.text import graphemes, sanitize, text_width
from avui.widget import (
    DataWidget,
    InvalidationClass,
    ItemRendererRegistry,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from ._bounded_regex import BoundedRegex, RegexCompileError
from .text import ellipsize
from .virtualization import (
    EVICTION_MARKER_TEXT,
    MAX_ROW_COUNT,
    MAX_SELECTIONS,
    EvictionMarker,
    VisibleRange,
    compute_visible_range,
)


MAX_TABLE_FILTER_BYTES = 1024
MAX_RENDERED_CELL_BYTES = 64 * 1024
DEFAULT_AUTO_SAMPLE_BOUND = 1000
REGEX_ROW_BUDGET = 50_000
REGEX_PROBE_ROWS = 256
OVERFLOW_DEBOUNCE_MS = 120
OVERFLOW_SLACK = 2
MAX_TABLE_COLUMNS = 256
MAX_SORT_COLUMNS = 16
MAX_PIN_COLUMNS = 4096
MAX_CONDITIONAL_RULES = 256
TABLE_SORT_WORKER_QUEUE = 64
DEFAULT_SORT_TIMEOUT_MS = 30_000
CELL_ERROR_GLYPH = "!"
_WHEEL_ROWS = 3
_MISSING = object()


def _table_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        context=context,
        source=source,
    )


class TableSelectionMode(str, Enum):
    NONE = "none"
    ROW = "row"
    MULTI_ROW = "multi_row"
    CELL = "cell"


class TableSortDirection(str, Enum):
    ASC = "asc"
    DESC = "desc"


class TableNulls(str, Enum):
    FIRST = "first"
    LAST = "last"


class TableFilterMode(str, Enum):
    SUBSTRING = "substring"
    REGEX = "regex"


class TableExtraCellPolicy(str, Enum):
    IGNORE = "ignore"
    SURFACE = "surface"


class TablePredicateOp(str, Enum):
    EQUAL = "eq"
    NOT_EQUAL = "ne"
    LESS = "lt"
    LESS_EQUAL = "le"
    GREATER = "gt"
    GREATER_EQUAL = "ge"
    CONTAINS = "contains"
    IS_NULL = "isnull"


@dataclass(frozen=True, slots=True)
class TableSortDescriptor:
    column: str
    direction: TableSortDirection = TableSortDirection.ASC
    nulls: TableNulls = TableNulls.LAST

    def __post_init__(self) -> None:
        if not isinstance(self.column, str):
            raise _table_argument(
                "table sort column must be a string",
                "column",
                "avui.widgets.TableSortDescriptor",
            )
        if not self.column:
            raise _table_argument(
                "table sort column cannot be empty",
                "column",
                "avui.widgets.TableSortDescriptor",
            )
        if not isinstance(self.direction, TableSortDirection):
            raise _table_argument(
                "table sort direction must be a TableSortDirection",
                "direction",
                "avui.widgets.TableSortDescriptor",
            )
        if not isinstance(self.nulls, TableNulls):
            raise _table_argument(
                "table null policy must be a TableNulls",
                "nulls",
                "avui.widgets.TableSortDescriptor",
            )


@dataclass(frozen=True, slots=True)
class TableSortCounters:
    submitted: int = 0
    rejected: int = 0
    completed: int = 0
    queue_rejected: int = 0
    timed_out: int = 0
    late_discarded: int = 0


@dataclass(frozen=True, slots=True)
class _SortSnapshotRow:
    index: int
    values: tuple[object, ...]


_DEFAULT_SORT_EXECUTOR: TransformExecutor | None = None


def _default_sort_executor() -> TransformExecutor:
    global _DEFAULT_SORT_EXECUTOR
    if _DEFAULT_SORT_EXECUTOR is None:
        # One shared worker keeps CPU-heavy ordering off the UI writer while
        # preserving bounded, deterministic submission order across tables.
        _DEFAULT_SORT_EXECUTOR = TransformExecutor(
            max_workers=1,
            max_pending=TABLE_SORT_WORKER_QUEUE,
        )
    return _DEFAULT_SORT_EXECUTOR


def _compare_sort_values(
    first: object,
    second: object,
    descriptor: TableSortDescriptor,
) -> int:
    first_null = first is None
    second_null = second is None
    if first_null or second_null:
        if first_null != second_null:
            order = -1 if descriptor.nulls is TableNulls.FIRST else 1
            return order if first_null else -order
        return 0

    order = 0
    if type(first) in {int, float} and type(second) in {int, float}:
        first_number = cast(int | float, first)
        second_number = cast(int | float, second)
        order = (
            -1
            if first_number < second_number
            else 1
            if first_number > second_number
            else 0
        )
    elif isinstance(first, str) and isinstance(second, str):
        order = -1 if first < second else 1 if first > second else 0
    elif type(first) is bool and type(second) is bool:
        order = 0 if first == second else 1 if first else -1
    else:
        first_text = _json_text(first)
        second_text = _json_text(second)
        order = -1 if first_text < second_text else 1 if first_text > second_text else 0
    return -order if descriptor.direction is TableSortDirection.DESC else order


def _compare_sort_rows(
    first: _SortSnapshotRow,
    second: _SortSnapshotRow,
    sorting: tuple[TableSortDescriptor, ...],
) -> int:
    for index, descriptor in enumerate(sorting):
        order = _compare_sort_values(
            first.values[index], second.values[index], descriptor
        )
        if order:
            return order
    return 0


@dataclass(frozen=True, slots=True)
class TableColumnSpec:
    key: str
    header: str = ""
    type: str = "any"
    width: Length = Length.auto()
    min_width: int = 1
    max_width: int = 4096
    hidden: bool = False
    sortable: bool = True
    filterable: bool = True
    missing_text: str = "\N{EM DASH}"
    cell_renderer: str = ""

    def __post_init__(self) -> None:
        for name in ("key", "header", "type", "missing_text", "cell_renderer"):
            if not isinstance(getattr(self, name), str):
                raise _table_argument(
                    f"table column {name} must be a string",
                    name,
                    "avui.widgets.TableColumnSpec",
                )
        if not self.key:
            raise _table_argument(
                "table column key cannot be empty",
                "key",
                "avui.widgets.TableColumnSpec",
            )
        if not isinstance(self.width, Length):
            raise _table_argument(
                "table column width must be a Length",
                "width",
                "avui.widgets.TableColumnSpec",
            )
        if type(self.min_width) is not int or type(self.max_width) is not int:
            raise _table_argument(
                "table column widths must be integers",
                "min_width/max_width",
                "avui.widgets.TableColumnSpec",
            )
        if not 1 <= self.min_width <= self.max_width <= 4096:
            raise _table_argument(
                "table column widths must satisfy 1 <= min <= max <= 4096",
                "min_width/max_width",
                "avui.widgets.TableColumnSpec",
            )
        for name in ("hidden", "sortable", "filterable"):
            if type(getattr(self, name)) is not bool:
                raise _table_argument(
                    f"table column {name} must be a boolean",
                    name,
                    "avui.widgets.TableColumnSpec",
                )
        if self.cell_renderer and not valid_command_id(self.cell_renderer):
            raise _table_argument(
                "table cell renderer must be a namespaced registered name",
                "cell_renderer",
                "avui.widgets.TableColumnSpec",
            )


@dataclass(frozen=True, slots=True)
class TableConditionalStyle:
    column: str
    op: TablePredicateOp
    value: JsonValue
    style: Style

    def __post_init__(self) -> None:
        if not isinstance(self.column, str) or not self.column:
            raise _table_argument(
                "conditional table style requires a column",
                "column",
                "avui.widgets.TableConditionalStyle",
            )
        if not isinstance(self.op, TablePredicateOp):
            raise _table_argument(
                "conditional table style op must be a TablePredicateOp",
                "op",
                "avui.widgets.TableConditionalStyle",
            )
        if not isinstance(self.style, Style):
            raise _table_argument(
                "conditional table style requires a Style",
                "style",
                "avui.widgets.TableConditionalStyle",
            )
        object.__setattr__(self, "value", _json_copy(self.value))


@dataclass(frozen=True, slots=True)
class TableCellKey:
    row: JsonValue
    column: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "row", _public_identity(self.row))
        if not isinstance(self.column, str) or not self.column:
            raise _table_argument(
                "table cell key requires a column",
                "column",
                "avui.widgets.TableCellKey",
            )


@dataclass(frozen=True, slots=True)
class _SequenceKey:
    sequence: int

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 0:
            raise _table_argument(
                "table sequence identity must be non-negative",
                "sequence",
                "avui.widgets.Table",
            )


_RowIdentity: TypeAlias = StableKey | _SequenceKey
_IdentityToken: TypeAlias = tuple[str, bool | int | float | str]


@dataclass(frozen=True, slots=True)
class _CompiledFilter:
    column: str
    negate: bool
    literal: str
    regex: BoundedRegex | None


@dataclass(frozen=True, slots=True)
class _PaintedColumn:
    index: int
    x: int
    width: int
    clip: Rect
    pinned: bool


def _json_copy(value: object) -> JsonValue:
    nodes = 0

    def copy_node(candidate: object, depth: int) -> JsonValue:
        nonlocal nodes
        nodes += 1
        if depth > 64 or nodes > 100_000:
            raise _table_argument(
                "table JSON value exceeds structural bounds",
                "value",
                "avui.widgets.Table",
            )
        if candidate is None or type(candidate) in {bool, int, str}:
            return cast(JsonValue, candidate)
        if type(candidate) is float:
            if not math.isfinite(candidate):
                raise _table_argument(
                    "table JSON number must be finite",
                    "value",
                    "avui.widgets.Table",
                )
            return candidate
        if type(candidate) is list:
            return [copy_node(item, depth + 1) for item in candidate]
        if type(candidate) is dict:
            output: dict[str, JsonValue] = {}
            for key, item in candidate.items():
                if type(key) is not str:
                    raise _table_argument(
                        "table JSON object keys must be strings",
                        "value",
                        "avui.widgets.Table",
                    )
                output[key] = copy_node(item, depth + 1)
            return output
        raise _table_argument(
            "table value must be exact finite JSON",
            "value",
            "avui.widgets.Table",
        )

    return copy_node(value, 0)


def _public_identity(value: object) -> JsonValue:
    copied = _json_copy(value)
    if type(copied) in {bool, int, float, str}:
        return copied
    if (
        isinstance(copied, dict)
        and set(copied) == {"$seq"}
        and type(copied["$seq"]) is int
        and copied["$seq"] >= 0
    ):
        return copied
    raise _table_argument(
        "table row identity must be a scalar or {$seq: n}",
        "row",
        "avui.widgets.Table",
    )


def _identity_json(identity: _RowIdentity) -> JsonValue:
    if isinstance(identity, _SequenceKey):
        return {"$seq": identity.sequence}
    return cast(JsonValue, deepcopy(identity))


def _identity_token(identity: _RowIdentity) -> _IdentityToken:
    if isinstance(identity, _SequenceKey):
        return ("sequence", identity.sequence)
    if type(identity) is bool:
        return ("boolean", identity)
    if type(identity) in {int, float}:
        return ("number", identity)
    return ("string", identity)


def _bounded_text_bytes(value: str, maximum: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > maximum:
            break
        output.append(cluster)
        used += encoded
    return "".join(output)


def _safe_line(value: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise _table_argument(
            "table text must be a string",
            "value",
            "avui.widgets.Table",
        )
    return _bounded_text_bytes(sanitize(value).replace("\n", " "), maximum)


def _ascii_fold(value: str) -> str:
    return "".join(
        chr(ord(character) + 32) if "A" <= character <= "Z" else character
        for character in value
    )


def _json_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _table_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _table_argument(
            "Table requires a WidgetConfig",
            "config",
            "avui.widgets.Table",
        )
    return replace(
        config,
        type_name="Table" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "table",
        focusable=True,
    )


def _model_width(spelling: str) -> Length:
    if not spelling:
        return Length.auto()
    if spelling.startswith("fixed(") and spelling.endswith(")"):
        spelling = "cells(" + spelling[6:]
    return parse_length(spelling)


def _uniform_sample(count: int, bound: int) -> list[int]:
    if count <= 0 or bound <= 0:
        return []
    if count <= bound:
        return list(range(count))
    if bound == 1:
        return [0]
    return [index * (count - 1) // (bound - 1) for index in range(bound)]


def _payload(context: EventContext, name: str) -> object:
    payload = context.event.payload
    return payload.get(name) if isinstance(payload, Mapping) else None


def _payload_string(context: EventContext, name: str) -> str:
    value = _payload(context, name)
    return value if isinstance(value, str) else ""


def _payload_int(context: EventContext, name: str) -> int:
    value = _payload(context, name)
    return value if type(value) is int else 0


def _enum_value(
    value: str,
    enum_type: type[Enum],
    property_name: str,
    spellings: str,
) -> str:
    try:
        enum_type(value)
    except ValueError as error:
        raise PropertyError(f"table.{property_name}: expected {spellings}") from error
    return value


class _RowAnchor:
    def __init__(self) -> None:
        self.row = 0
        self.identity: _RowIdentity | None = None

    def scroll_to(
        self,
        row: int,
        row_count: int,
        identity_at: Callable[[int], _RowIdentity] | None,
    ) -> None:
        if type(row) is not int or type(row_count) is not int:
            raise _table_argument(
                "table row positions must be integers",
                "row/row_count",
                "avui.widgets.Table",
            )
        if row_count < 0 or row_count > MAX_ROW_COUNT:
            raise _table_argument(
                "table row count exceeds the virtualization domain",
                "row_count",
                "avui.widgets.Table",
            )
        if row_count == 0:
            self.row = 0
            self.identity = None
            return
        self.row = min(max(row, 0), row_count - 1)
        self.identity = None if identity_at is None else identity_at(self.row)

    def scroll_by(
        self,
        delta: int,
        row_count: int,
        identity_at: Callable[[int], _RowIdentity] | None,
    ) -> None:
        if type(delta) is not int:
            raise _table_argument(
                "table row delta must be an integer",
                "delta",
                "avui.widgets.Table",
            )
        self.scroll_to(self.row + delta, row_count, identity_at)


class _IdentitySet:
    def __init__(self) -> None:
        self._values: dict[_IdentityToken, _RowIdentity] = {}

    @property
    def size(self) -> int:
        return len(self._values)

    @property
    def empty(self) -> bool:
        return not self._values

    @property
    def values(self) -> tuple[_RowIdentity, ...]:
        return tuple(self._values[key] for key in sorted(self._values))

    def contains(self, identity: _RowIdentity) -> bool:
        return _identity_token(identity) in self._values

    def select(self, identity: _RowIdentity) -> bool:
        token = _identity_token(identity)
        if token in self._values or len(self._values) >= MAX_SELECTIONS:
            return False
        self._values[token] = identity
        return True

    def deselect(self, identity: _RowIdentity) -> bool:
        return self._values.pop(_identity_token(identity), None) is not None

    def toggle(self, identity: _RowIdentity) -> bool:
        if self.deselect(identity):
            return False
        return self.select(identity)

    def clear(self) -> None:
        self._values.clear()

    def prune(self, contains: Callable[[_RowIdentity], bool]) -> int:
        discarded = [
            token for token, value in self._values.items() if not contains(value)
        ]
        for token in discarded:
            del self._values[token]
        return len(discarded)


class LazyTableModel(RecordModel):
    """Built-in keyed lazy row source (AVUI-WID-028/030).

    Rows and stable keys are computed on demand from user callbacks and never
    stored, so a stock Table can present a million-row provider with
    viewport-bounded materialization. Rows realized through ``record_at``
    are accounted per frame.
    """

    MAX_COLUMNS = 256

    def __init__(
        self,
        identifier: str,
        row_key: str,
        columns: Sequence[ColumnMeta],
        row_count: int,
        row_at: Callable[[int], JsonValue],
        key_at: Callable[[int], StableKey],
        find_key: Callable[[JsonValue], int | None] | None = None,
    ) -> None:
        super().__init__(ModelKind.TABLE, identifier)
        if not isinstance(row_key, str):
            raise self._argument_failure(
                "__init__", "row_key", "lazy table row key must be a string"
            )
        if not row_key:
            raise ModelError(
                f"lazy table {identifier!r}: a declared row key is required"
            )
        if not isinstance(columns, Sequence) or isinstance(columns, (str, bytes)):
            raise self._argument_failure(
                "__init__",
                "columns",
                "lazy table columns must be a ColumnMeta sequence",
            )
        if not columns or len(columns) > self.MAX_COLUMNS:
            raise ModelError(
                f"lazy table {identifier!r}: "
                f"expected 1..{self.MAX_COLUMNS} columns"
            )
        copied: list[ColumnMeta] = []
        names: set[str] = set()
        for column in columns:
            if not isinstance(column, ColumnMeta):
                raise self._argument_failure(
                    "__init__",
                    "columns",
                    "lazy table columns must contain ColumnMeta values",
                )
            if column.name in names:
                raise ModelError(
                    f"lazy table {identifier!r}: "
                    f"duplicate column {column.name!r}"
                )
            names.add(column.name)
            copied.append(column)
        if row_key not in names:
            raise ModelError(
                f"lazy table {identifier!r}: row key {row_key!r} has no "
                "matching column declaration"
            )
        if type(row_count) is not int or row_count < 0:
            raise self._argument_failure(
                "__init__",
                "row_count",
                "lazy table row count must be a non-negative integer",
            )
        if row_count > MAX_ROW_COUNT:
            raise ModelError(
                f"lazy table {identifier!r}: row count exceeds the 32-bit "
                "virtualization domain"
            )
        if not callable(row_at) or not callable(key_at):
            raise ModelError(
                f"lazy table {identifier!r}: row_at and key_at callbacks "
                "are required"
            )
        if find_key is not None and not callable(find_key):
            raise self._argument_failure(
                "__init__", "find_key", "lazy table find_key must be callable"
            )
        self._row_key = row_key
        self._columns = tuple(copied)
        self._row_count = row_count
        self._row_at = row_at
        self._key_at = key_at
        self._find_key = find_key
        self._materialized_total = 0
        self._frame_rows: set[int] = set()

    @property
    def declared_key(self) -> str:
        return self._row_key

    @property
    def columns(self) -> tuple[ColumnMeta, ...]:
        return self._columns

    @property
    def row_count(self) -> int:
        return self._row_count

    def set_row_count(self, row_count: int) -> None:
        if type(row_count) is not int or row_count < 0:
            raise self._argument_failure(
                "set_row_count",
                "row_count",
                "lazy table row count must be a non-negative integer",
            )
        if row_count > MAX_ROW_COUNT:
            raise ModelError(
                f"lazy table {self.id!r}: row count exceeds the 32-bit "
                "virtualization domain"
            )
        if row_count == self._row_count:
            return
        self._row_count = row_count
        self._notify_change()

    def record_at(self, row: int) -> JsonValue:
        """Materialize one row; counted per frame and in the running total."""

        if type(row) is not int or not 0 <= row < self._row_count:
            raise IndexError(
                f"lazy table {self.id!r}: row {row} is outside the "
                "declared row count"
            )
        record = self._row_at(row)
        self._materialized_total += 1
        self._frame_rows.add(row)
        return record

    def key_at(self, row: int) -> StableKey:
        """Pure stable row identity (no materialization accounting)."""

        if type(row) is not int or not 0 <= row < self._row_count:
            raise IndexError(
                f"lazy table {self.id!r}: row {row} is outside the "
                "declared row count"
            )
        key = self._key_at(row)
        if type(key) not in {bool, int, float, str} or (
            type(key) is float and not math.isfinite(key)
        ):
            raise ModelError(
                f"lazy table {self.id!r}: key_at must return a non-null "
                "finite JSON scalar"
            )
        return key

    def has_find_key(self) -> bool:
        return self._find_key is not None

    def find_key(self, key: JsonValue) -> int | None:
        """Row of ``key``: the callback when supplied, else a key_at scan."""

        if self._find_key is not None:
            return self._find_key(key)
        for row in range(self._row_count):
            if self.key_at(row) == key:
                return row
        return None

    def contains_key(self, key: object) -> bool:
        if not isinstance(key, (bool, int, float, str)):
            return False
        found = self.find_key(key)
        return found is not None and 0 <= found < self._row_count

    def apply_merge(self, batch: object, policy: MergePolicy) -> MergeOutcome:
        return MergeOutcome(error="lazy table model does not accept merges")

    @property
    def malformed_count(self) -> int:
        return 0

    @property
    def key_collisions(self) -> int:
        return 0

    def begin_frame(self) -> None:
        """Open one frame's materialization accounting window."""

        self._frame_rows.clear()

    @property
    def frame_materialized(self) -> int:
        """Distinct rows realized since the last ``begin_frame``."""

        return len(self._frame_rows)

    @property
    def materialized_total(self) -> int:
        return self._materialized_total

    def to_json(self) -> JsonValue:
        return {
            "key": self._row_key,
            "columns": [column.to_json() for column in self._columns],
            "row_count": self._row_count,
            "materialized": self._materialized_total,
        }


class Table(DataWidget):
    """A virtualized, sortable, filterable grid over a bounded TableModel."""

    def __init__(
        self,
        config: WidgetConfig | None = None,
        model: TableModel | LazyTableModel | None = None,
        *,
        id: str | None = None,
    ) -> None:
        if model is not None and not isinstance(model, (TableModel, LazyTableModel)):
            raise _table_argument(
                "table.model must be a TableModel or LazyTableModel",
                "model",
                "avui.widgets.Table",
            )
        if config is not None and not isinstance(config, WidgetConfig):
            raise _table_argument(
                "Table requires a WidgetConfig or None",
                "config",
                "avui.widgets.Table",
            )
        if config is not None and id is not None:
            raise WidgetError("table.construction: config cannot be combined with id")
        generated = config is None and id is None
        infer_rows = config is None and model is None
        selected_config = config or WidgetConfig(
            id if id is not None else f"table-{uuid4().hex}",
            type_name="Table",
        )
        super().__init__(_table_config(selected_config))
        self._id_generated = generated
        self._owned_model = model is None
        self._infer_rows = infer_rows
        self._model = (
            model
            if model is not None
            else TableModel(
                f"{selected_config.id}.model",
                "id",
                (ColumnMeta("id", "string", "auto"),),
            )
        )
        self._lazy = isinstance(self._model, LazyTableModel)
        self._columns: list[TableColumnSpec] = []
        self._indices: list[int] = []
        self._sorting: list[TableSortDescriptor] = []
        self._column_filters: dict[str, str] = {}
        self._binding_filter_observers: dict[int, Callable[[], None]] = {}
        self._next_binding_filter_observer = 1
        self._assigning_binding_filter = False
        self._binding_filter_columns_shape = False
        self._conditional_styles: list[TableConditionalStyle] = []
        self._cursor = _RowAnchor()
        self._hidden_cursor_identity: _RowIdentity | None = None
        self._scroll = _RowAnchor()
        self._eviction_marker = EvictionMarker()
        self._seen_dropped = self._model_dropped()
        self._pre_update_at_tail = False
        self._row_selection = _IdentitySet()
        self._cell_selection: dict[tuple[_IdentityToken, str], _RowIdentity] = {}
        self._cursor_column = ""
        self._selection_mode_value = TableSelectionMode.ROW
        self._filter_mode_value = TableFilterMode.SUBSTRING
        self._extra_cells_value = TableExtraCellPolicy.IGNORE
        self._filter_error = ""
        self._sort_error = ""
        self._renderer_configuration_error = False
        self._sorting_active = False
        self._sort_generation = 0
        self._pending_sort_command: tuple[int, str] | None = None
        self._sort_executor: TransformExecutor | None = None
        self._sort_timeout_ms = DEFAULT_SORT_TIMEOUT_MS
        self._sort_timeout_timer: int | None = None
        self._sort_counters = TableSortCounters()
        self._sort_counter_lock = RLock()
        self._resolved_widths: dict[str, int] = {}
        self._manual_widths: dict[str, int] = {}
        self._auto_sample_bound = DEFAULT_AUTO_SAMPLE_BOUND
        self._sampled_row_count = 0
        self._resolved_for_width = -1
        self._horizontal_scroll = 0
        self._widths_dirty = True
        self._overflow_recompute_pending = False
        self._resizing_column: int | None = None
        self._resize_start_x = 0
        self._resize_start_width = 0
        self._scheduler: Scheduler | None = None
        self._overflow_timer: int | None = None
        self._renderers: ItemRendererRegistry | None = None
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        from ._model_export import WidgetExportController

        self._export_controller = WidgetExportController()
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        host = self.properties
        self._header = Property(
            host,
            "header",
            PropertyDeclaration(
                bool,
                True,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._grid = Property(
            host,
            "grid",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._zebra = Property(
            host,
            "zebra",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._selection_mode = Property(
            host,
            "selection",
            PropertyDeclaration(
                str,
                TableSelectionMode.ROW.value,
                normalize=lambda value: _enum_value(
                    value,
                    TableSelectionMode,
                    "selection",
                    "none, row, multi_row, or cell",
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._filter = Property(
            host,
            "filter",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _safe_line(value, MAX_TABLE_FILTER_BYTES),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._filter_mode = Property(
            host,
            "filter_mode",
            PropertyDeclaration(
                str,
                TableFilterMode.SUBSTRING.value,
                normalize=lambda value: _enum_value(
                    value,
                    TableFilterMode,
                    "filter_mode",
                    "substring or regex",
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._pin_columns = Property(
            host,
            "pin_columns",
            PropertyDeclaration(
                int,
                0,
                normalize=self._normalize_pin_columns,
                invalidation=InvalidationClass.ARRANGE,
                config_eligible=True,
            ),
        )
        self._show_counts = Property(
            host,
            "show_counts",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._row_renderer = Property(
            host,
            "row_renderer",
            PropertyDeclaration(
                str,
                "",
                normalize=self._normalize_renderer,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._extra_cells = Property(
            host,
            "extra_cells",
            PropertyDeclaration(
                str,
                TableExtraCellPolicy.IGNORE.value,
                normalize=lambda value: _enum_value(
                    value,
                    TableExtraCellPolicy,
                    "extra_cells",
                    "ignore or surface",
                ),
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )

        self.declare_interaction_dimension("cursor", ("none", "present"), "none")
        self.declare_interaction_dimension("selected", ("none", "some"), "none")
        self.declare_interaction_dimension("sorting", ("idle", "active"), "idle")
        self.declare_persistence_field(
            PersistenceField("columns", "column-widths", "auto", Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("column_order", "array", [], Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("sort", "array", [], Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("selection_keys", "array", [], Sensitivity.PUBLIC)
        )

        initial_columns: list[TableColumnSpec] = []
        for meta in self._model.columns:
            try:
                width = _model_width(meta.width_policy)
            except UnitError:
                width = Length.auto()
            initial_columns.append(
                TableColumnSpec(
                    key=meta.name,
                    header=_safe_line(meta.header or meta.name, 1024),
                    type=meta.type,
                    width=width,
                    hidden=meta.hidden,
                    sortable=meta.sortable,
                    filterable=meta.filterable,
                )
            )
        self.set_columns(initial_columns)

        self._selection_mode.add_observer(self._selection_mode_changed)
        self._filter.add_observer(self._filter_changed)
        self._filter_mode.add_observer(self._filter_mode_changed)
        self._header.add_observer(lambda _old, _new: self._keep_cursor_visible())
        self._grid.add_observer(self._grid_changed)
        self._show_counts.add_observer(lambda _old, _new: self._keep_cursor_visible())
        self._pin_columns.add_observer(lambda _old, _new: self._keep_cursor_visible())
        self._row_renderer.add_observer(self._row_renderer_changed)
        self._extra_cells.add_observer(self._extra_cells_changed)

        owner = weakref.ref(self)

        def model_changed(_model: object) -> None:
            selected = owner()
            if selected is not None:
                selected._note_model_change()

        self._model_subscription = self._model.subscribe(model_changed)
        self._model_finalizer = weakref.finalize(
            self, self._model.unsubscribe, self._model_subscription
        )
        self._rebuild_index()

    @staticmethod
    def _normalize_pin_columns(value: int) -> int:
        if type(value) is not int or not 0 <= value <= MAX_PIN_COLUMNS:
            raise PropertyError(
                f"table.pin_columns: expected an integer in [0,{MAX_PIN_COLUMNS}]"
            )
        return value

    @staticmethod
    def _normalize_renderer(value: str) -> str:
        if value and not valid_command_id(value):
            raise PropertyError(
                "table.row_renderer: expected a registered namespaced renderer"
            )
        return value

    @property
    def header_property(self) -> Property[bool]:
        return self._header

    @property
    def grid_property(self) -> Property[bool]:
        return self._grid

    @property
    def zebra_property(self) -> Property[bool]:
        return self._zebra

    @property
    def selection_mode_property(self) -> Property[str]:
        return self._selection_mode

    @property
    def filter_property(self) -> Property[str]:
        return self._filter

    @property
    def filter_mode_property(self) -> Property[str]:
        return self._filter_mode

    @property
    def pin_columns_property(self) -> Property[int]:
        return self._pin_columns

    @property
    def show_counts_property(self) -> Property[bool]:
        return self._show_counts

    @property
    def row_renderer_property(self) -> Property[str]:
        return self._row_renderer

    @property
    def extra_cells_property(self) -> Property[str]:
        return self._extra_cells

    @property
    def model(self) -> TableModel:
        return self._eager_model

    @property
    def lazy_model(self) -> LazyTableModel | None:
        model = self._model
        return model if isinstance(model, LazyTableModel) else None

    @property
    def _eager_model(self) -> TableModel:
        """The eager backing model; raises while :attr:`lazy_model` is set."""

        if not isinstance(self._model, TableModel):
            raise WidgetError(
                "table.model: table is backed by a lazy model"
            )
        return self._model

    @property
    def owns_model(self) -> bool:
        return self._owned_model

    def assign_rows(self, value: object) -> bool:
        """Replace rows and infer concise-code columns on first assignment."""

        candidate = _json_copy(value)
        if not isinstance(candidate, list):
            raise WidgetError("table.rows: expected an exact-JSON array")
        if self._infer_rows and candidate:
            keys: list[str] = []
            seen: set[str] = set()
            rows: list[dict[str, JsonValue]] = []
            for index, row in enumerate(candidate):
                if not isinstance(row, dict):
                    raise WidgetError(
                        f"table.rows/{index}: concise Table rows must be objects"
                    )
                rows.append(row)
                for key in row:
                    if key in seen:
                        continue
                    if len(keys) >= MAX_TABLE_COLUMNS:
                        raise WidgetError(
                            f"table.rows: inferred columns exceed {MAX_TABLE_COLUMNS}"
                        )
                    seen.add(key)
                    keys.append(key)
            if keys:
                inferred: list[TableColumnSpec] = []
                for key in keys:
                    types = {
                        json_type_name(row[key])
                        for row in rows
                        if key in row and row[key] is not None
                    }
                    if not types:
                        type_name = "any"
                    elif len(types) == 1:
                        type_name = next(iter(types))
                    elif types <= {"int", "float"}:
                        type_name = "number"
                    else:
                        type_name = "any"
                    inferred.append(TableColumnSpec(key, header=key, type=type_name))
                self.set_columns(inferred)
                self._infer_rows = False
        before = self._model.version
        outcome = self._model.apply_merge(candidate, MergePolicy.REPLACE)
        if outcome.error:
            raise WidgetError(f"table.rows: {outcome.error}")
        return self._model.version != before

    @property
    def columns(self) -> tuple[TableColumnSpec, ...]:
        return tuple(self._columns)

    def set_columns(self, columns: Sequence[TableColumnSpec]) -> None:
        if not isinstance(columns, Sequence) or isinstance(columns, (str, bytes)):
            raise self._public_argument_failure(
                "set_columns",
                "columns",
                "table columns must be a TableColumnSpec sequence",
            )
        if not columns or len(columns) > MAX_TABLE_COLUMNS:
            raise self._public_argument_failure(
                "set_columns",
                "columns",
                f"table.columns: expected 1..{MAX_TABLE_COLUMNS} columns",
            )
        normalized: list[TableColumnSpec] = []
        keys: set[str] = set()
        for column in columns:
            if not isinstance(column, TableColumnSpec):
                raise self._public_argument_failure(
                    "set_columns",
                    "columns",
                    "table columns must contain TableColumnSpec values",
                )
            if column.key in keys:
                raise self._public_argument_failure(
                    "set_columns",
                    "columns",
                    "table.columns: column keys must be unique",
                )
            keys.add(column.key)
            normalized.append(
                replace(
                    column,
                    header=_safe_line(column.header or column.key, 1024),
                    missing_text=_safe_line(column.missing_text, 256),
                )
            )
        old_cursor_column = self._cursor_column
        self._columns = normalized
        if self._find_visible_column(old_cursor_column) is not None:
            self._cursor_column = old_cursor_column
        else:
            visible = self._visible_column_indices()
            self._cursor_column = "" if not visible else self._columns[visible[0]].key
        self._resolved_widths.clear()
        self._manual_widths = {
            key: width for key, width in self._manual_widths.items() if key in keys
        }
        self._widths_dirty = True
        self._rebuild_index()

    @property
    def sorting(self) -> tuple[TableSortDescriptor, ...]:
        return tuple(self._sorting)

    def set_sort_executor(self, executor: TransformExecutor | None) -> None:
        """Select a bounded sort worker before mounting the table."""

        if executor is not None and not isinstance(executor, TransformExecutor):
            raise self._public_argument_failure(
                "set_sort_executor",
                "executor",
                "table sort executor must be a TransformExecutor or None",
            )
        if self.mounted:
            raise WidgetError(
                "table sort executor must be selected before mount",
                code="runtime.widget_configuration_locked",
                context={"widget_id": self.identifier, "field": "sort_executor"},
                address=self.address,
                remediation="Configure the sort executor before mounting the table.",
            )
        self._sort_executor = executor

    def set_sort_timeout_ms(self, timeout_ms: int) -> None:
        """Select the managed-sort completion deadline before mounting."""

        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise self._public_argument_failure(
                "set_sort_timeout_ms",
                "timeout_ms",
                "table sort timeout must be a positive integer",
            )
        if self.mounted:
            raise WidgetError(
                "table sort timeout must be selected before mount",
                code="runtime.widget_configuration_locked",
                context={"widget_id": self.identifier, "field": "sort_timeout_ms"},
                address=self.address,
                remediation="Configure the sort timeout before mounting the table.",
            )
        self._sort_timeout_ms = timeout_ms

    @property
    def sort_counters(self) -> TableSortCounters:
        with self._sort_counter_lock:
            return self._sort_counters

    def _bump_sort_counter(self, name: str) -> None:
        with self._sort_counter_lock:
            self._sort_counters = replace(
                self._sort_counters,
                **{name: getattr(self._sort_counters, name) + 1},
            )

    @property
    def column_filters(self) -> dict[str, str]:
        return dict(self._column_filters)

    @property
    def filter(self) -> str:
        return self._filter.get()

    def set_filter(self, pattern: str) -> bool:
        return self._filter.set(pattern)

    @property
    def filter_mode(self) -> TableFilterMode:
        return self._filter_mode_value

    def set_filter_mode(self, mode: TableFilterMode) -> bool:
        if not isinstance(mode, TableFilterMode):
            raise self._public_argument_failure(
                "set_filter_mode",
                "mode",
                "table filter mode must be a TableFilterMode",
            )
        return self._filter_mode.set(mode.value)

    @property
    def filter_error(self) -> str:
        return self._filter_error

    @property
    def sort_error(self) -> str:
        return self._sort_error

    @property
    def selection_mode(self) -> TableSelectionMode:
        return self._selection_mode_value

    def set_selection_mode(self, mode: TableSelectionMode) -> bool:
        if not isinstance(mode, TableSelectionMode):
            raise self._public_argument_failure(
                "set_selection_mode",
                "mode",
                "table selection mode must be a TableSelectionMode",
            )
        return self._selection_mode.set(mode.value)

    @property
    def row_selection(self) -> tuple[JsonValue, ...]:
        return tuple(_identity_json(value) for value in self._row_selection.values)

    @property
    def cell_selection(self) -> tuple[TableCellKey, ...]:
        return tuple(
            TableCellKey(_identity_json(identity), column)
            for (_token, column), identity in sorted(self._cell_selection.items())
        )

    @property
    def cursor_key(self) -> JsonValue | None:
        return (
            None
            if self._cursor.identity is None
            else _identity_json(self._cursor.identity)
        )

    @property
    def cursor_identity(self) -> JsonValue | None:
        identity = (
            self._hidden_cursor_identity
            if self._hidden_cursor_identity is not None
            else self._cursor.identity
        )
        return None if identity is None else _identity_json(identity)

    @property
    def cursor_row(self) -> int:
        return self._cursor.row

    @property
    def cursor_column(self) -> str:
        return self._cursor_column

    @property
    def scroll_row(self) -> int:
        return self._scroll.row

    @property
    def scroll_anchor(self) -> JsonValue:
        identity = self._scroll.identity
        return None if identity is None else _identity_json(identity)

    @property
    def horizontal_scroll(self) -> int:
        return self._horizontal_scroll

    @property
    def visible_row_count(self) -> int:
        return len(self._indices)

    @property
    def index_vector(self) -> tuple[int, ...]:
        return tuple(self._indices)

    @property
    def resolved_widths(self) -> dict[str, int]:
        return dict(self._resolved_widths)

    @property
    def sampled_row_count(self) -> int:
        return self._sampled_row_count

    @property
    def sorting_active(self) -> bool:
        return self._sorting_active

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "header",
            "cursor-row",
            "selected",
            "zebra",
            "sort-badge",
            "cell-error",
            "eviction",
        )

    def set_auto_sample_bound(self, value: int) -> None:
        if type(value) is not int or not 1 <= value <= 100_000:
            raise self._public_argument_failure(
                "set_auto_sample_bound",
                "value",
                "table.auto_sample_bound: expected an integer in [1,100000]",
            )
        if self._auto_sample_bound == value:
            return
        self._auto_sample_bound = value
        self._widths_dirty = True
        self.mark_invalidated(InvalidationClass.MEASURE)

    def set_conditional_styles(self, rules: Sequence[TableConditionalStyle]) -> None:
        if not isinstance(rules, Sequence) or isinstance(rules, (str, bytes)):
            raise self._public_argument_failure(
                "set_conditional_styles",
                "rules",
                "conditional table styles must be a sequence",
            )
        if len(rules) > MAX_CONDITIONAL_RULES:
            raise self._public_argument_failure(
                "set_conditional_styles",
                "rules",
                f"table.conditional_styles: maximum is {MAX_CONDITIONAL_RULES} rules",
            )
        copied: list[TableConditionalStyle] = []
        for rule in rules:
            if not isinstance(rule, TableConditionalStyle):
                raise self._public_argument_failure(
                    "set_conditional_styles",
                    "rules",
                    "conditional table styles must contain TableConditionalStyle values",
                )
            if self._find_column(rule.column) is None:
                raise self._public_argument_failure(
                    "set_conditional_styles",
                    "rules",
                    f"table.conditional_styles: unknown column {rule.column!r}",
                )
            copied.append(rule)
        self._conditional_styles = copied
        self.mark_invalidated(InvalidationClass.PAINT)

    def _selection_mode_changed(self, _old: str, value: str) -> None:
        self._selection_mode_value = TableSelectionMode(value)
        changed = False
        if self._selection_mode_value is TableSelectionMode.NONE:
            changed = self.clear_selection()
        elif self._selection_mode_value is TableSelectionMode.CELL:
            if not self._row_selection.empty:
                self._row_selection.clear()
                changed = True
        else:
            if self._cell_selection:
                self._cell_selection.clear()
                changed = True
            if (
                self._selection_mode_value is TableSelectionMode.ROW
                and self._row_selection.size > 1
            ):
                first = self._row_selection.values[0]
                self._row_selection.clear()
                self._row_selection.select(first)
                changed = True
        if changed:
            self._announce_selection()

    def _filter_changed(self, _old: str, _value: str) -> None:
        if self._assigning_binding_filter:
            return
        self._binding_filter_columns_shape = False
        self._rebuild_index(announce_filter=True)
        self._notify_binding_filter_observers()

    def _filter_mode_changed(self, _old: str, value: str) -> None:
        self._filter_mode_value = TableFilterMode(value)
        self._rebuild_index(announce_filter=True)

    def _grid_changed(self, _old: bool, _value: bool) -> None:
        self._widths_dirty = True
        self._keep_cursor_visible()

    def _row_renderer_changed(self, _old: str, _value: str) -> None:
        self._widths_dirty = True
        self._rebuild_index()

    def _extra_cells_changed(self, _old: str, value: str) -> None:
        self._extra_cells_value = TableExtraCellPolicy(value)

    def _find_column(self, key: str) -> int | None:
        for index, column in enumerate(self._columns):
            if column.key == key:
                return index
        return None

    def _visible_column_indices(self) -> list[int]:
        return [
            index for index, column in enumerate(self._columns) if not column.hidden
        ]

    def _find_visible_column(self, key: str) -> int | None:
        for position, index in enumerate(self._visible_column_indices()):
            if self._columns[index].key == key:
                return position
        return None

    def _model_dropped(self) -> int:
        return 0 if self._lazy else self._eager_model.buffer.dropped

    def _record_at(self, row: int) -> JsonValue:
        lazy = self.lazy_model
        if lazy is not None:
            return lazy.record_at(self._indices[row])
        return self._eager_model._record_ref(self._indices[row])

    def _identity_at(self, row: int) -> _RowIdentity:
        lazy = self.lazy_model
        if lazy is not None:
            return lazy.key_at(self._indices[row])
        eager = self._eager_model
        buffered = eager._buffered_ref(self._indices[row])
        record = buffered.record
        if isinstance(record, dict):
            candidate = record.get(eager.declared_key)
            if type(candidate) in {bool, int, float, str} and not (
                type(candidate) is float and not math.isfinite(candidate)
            ):
                return cast(StableKey, deepcopy(candidate))
        return _SequenceKey(buffered.seq)

    def _find_visible_identity(self, identity: _RowIdentity) -> int | None:
        lazy = self.lazy_model
        if lazy is not None:
            found = lazy.find_key(_identity_json(identity))
            if found is not None and found < len(self._indices):
                return found
            return None
        wanted = _identity_token(identity)
        for row in range(len(self._indices)):
            if _identity_token(self._identity_at(row)) == wanted:
                return row
        return None

    def _contains_row_identity(self, identity: _RowIdentity) -> bool:
        if isinstance(identity, _SequenceKey):
            return not self._lazy and self._eager_model.buffer.contains_seq(
                identity.sequence
            )
        return self._model.contains_key(identity)

    def _default_cell_text(
        self, value: JsonValue, column: TableColumnSpec
    ) -> tuple[str, bool]:
        if not json_type_matches(value, column.type):
            return (CELL_ERROR_GLYPH, True)
        if value is None:
            return (column.missing_text, False)
        return (_safe_line(_json_text(value), MAX_RENDERED_CELL_BYTES), False)

    def _format_cell(
        self, record: JsonValue, column: TableColumnSpec
    ) -> tuple[str, bool]:
        if not isinstance(record, dict) or column.key not in record:
            return (column.missing_text, False)
        value = record[column.key]
        if not column.cell_renderer:
            return self._default_cell_text(value, column)
        renderer = item_renderer(self._renderers, column.cell_renderer)
        if renderer is None:
            return (CELL_ERROR_GLYPH, True)
        try:
            rendered = renderer(
                {
                    "record": deepcopy(record),
                    "column": column.key,
                    "value": deepcopy(value),
                }
            )
            if not isinstance(rendered, str):
                raise self._public_argument_failure(
                    "_format_cell",
                    "renderer result",
                    "renderer must return a string",
                )
            return (_safe_line(rendered, MAX_RENDERED_CELL_BYTES), False)
        except Exception:
            return (CELL_ERROR_GLYPH, True)

    def _render_row(self, record: JsonValue) -> tuple[str, bool]:
        if not self._row_renderer.get():
            return ("", False)
        renderer = item_renderer(self._renderers, self._row_renderer.get())
        if renderer is None:
            return (CELL_ERROR_GLYPH, True)
        try:
            context = (
                deepcopy(record)
                if isinstance(record, dict)
                else {"value": deepcopy(record)}
            )
            rendered = renderer(cast(dict[str, Any], context))
            if not isinstance(rendered, str):
                raise self._public_argument_failure(
                    "_render_row",
                    "renderer result",
                    "renderer must return a string",
                )
            return (_safe_line(rendered, MAX_RENDERED_CELL_BYTES), False)
        except Exception:
            return (CELL_ERROR_GLYPH, True)

    @staticmethod
    def _conditional_match(
        rule: TableConditionalStyle, value: JsonValue | object
    ) -> bool:
        missing = value is _MISSING
        if rule.op is TablePredicateOp.IS_NULL:
            return missing or value is None
        if missing:
            return False
        if rule.op is TablePredicateOp.EQUAL:
            return type(value) is type(rule.value) and value == rule.value
        if rule.op is TablePredicateOp.NOT_EQUAL:
            return not (type(value) is type(rule.value) and value == rule.value)
        if rule.op is TablePredicateOp.CONTAINS:
            return (
                isinstance(value, str)
                and isinstance(rule.value, str)
                and rule.value in value
            )
        if type(value) in {int, float} and type(rule.value) in {int, float}:
            left_number = float(cast(int | float, value))
            right_number = float(cast(int | float, rule.value))
            if rule.op is TablePredicateOp.LESS:
                return left_number < right_number
            if rule.op is TablePredicateOp.LESS_EQUAL:
                return left_number <= right_number
            if rule.op is TablePredicateOp.GREATER:
                return left_number > right_number
            if rule.op is TablePredicateOp.GREATER_EQUAL:
                return left_number >= right_number
            return False
        elif isinstance(value, str) and isinstance(rule.value, str):
            if rule.op is TablePredicateOp.LESS:
                return value < rule.value
            if rule.op is TablePredicateOp.LESS_EQUAL:
                return value <= rule.value
            if rule.op is TablePredicateOp.GREATER:
                return value > rule.value
            if rule.op is TablePredicateOp.GREATER_EQUAL:
                return value >= rule.value
        return False

    def _compile_filters(self) -> list[_CompiledFilter]:
        self._filter_error = ""
        compiled: list[_CompiledFilter] = []

        def add(column: str, source: str) -> bool:
            negate = False
            pattern = source
            if self._filter_mode_value is TableFilterMode.REGEX and pattern.startswith(
                "!"
            ):
                negate = True
                pattern = pattern[1:]
            if not pattern:
                return True
            if self._filter_mode_value is TableFilterMode.REGEX:
                try:
                    regex = BoundedRegex(pattern)
                except RegexCompileError as error:
                    self._filter_error = (
                        f"invalid filter at {error.position}: {error.message}"
                    )
                    return False
                compiled.append(_CompiledFilter(column, negate, "", regex))
            else:
                compiled.append(
                    _CompiledFilter(column, False, _ascii_fold(pattern), None)
                )
            return True

        if not add("", self.filter):
            return []
        for column, pattern in sorted(self._column_filters.items()):
            found = self._find_column(column)
            if found is None or not self._columns[found].filterable:
                self._filter_error = f"column {column!r} is not filterable"
                return []
            if not add(column, pattern):
                self._filter_error = f"column {column!r}: {self._filter_error}"
                return []
        return compiled

    def _row_matches(
        self, record: JsonValue, filters: Sequence[_CompiledFilter]
    ) -> tuple[bool, bool]:
        for selected in filters:
            subject = ""
            if not selected.column:
                if self._row_renderer.get():
                    subject, _error = self._render_row(record)
                else:
                    cells: list[str] = []
                    for column in self._columns:
                        if column.hidden or not column.filterable:
                            continue
                        cell, _error = self._format_cell(record, column)
                        cells.append(cell)
                    subject = " ".join(cells)
            else:
                index = self._find_column(selected.column)
                if index is None:
                    return (False, False)
                subject, _error = self._format_cell(record, self._columns[index])
            if selected.regex is not None:
                result = selected.regex.search(subject, budget=REGEX_ROW_BUDGET)
                if result.budget_exceeded:
                    return (False, True)
                matched = result.matched
            else:
                matched = selected.literal in _ascii_fold(subject)
            if selected.negate:
                matched = not matched
            if not matched:
                return (False, False)
        return (True, False)

    def set_column_filter(self, column: str, pattern: str) -> bool:
        if not isinstance(column, str) or not isinstance(pattern, str):
            raise self._public_argument_failure(
                "set_column_filter",
                "column/pattern",
                "table column filter requires string values",
            )
        found = self._find_column(column)
        if found is None or not self._columns[found].filterable:
            self._diagnose(f"table.filter: column {column!r} is not filterable")
            return False
        bounded = _safe_line(pattern, MAX_TABLE_FILTER_BYTES)
        if self._column_filters.get(column) == bounded or (
            not bounded and column not in self._column_filters
        ):
            return True
        if bounded:
            self._column_filters[column] = bounded
        else:
            self._column_filters.pop(column, None)
        self._binding_filter_columns_shape = True
        self._rebuild_index(announce_filter=True)
        self._notify_binding_filter_observers()
        return not self._filter_error

    def clear_column_filters(self) -> bool:
        if not self._column_filters:
            return False
        self._column_filters.clear()
        self._binding_filter_columns_shape = True
        self._rebuild_index(announce_filter=True)
        self._notify_binding_filter_observers()
        return True

    @property
    def binding_filter_value(self) -> str | dict[str, str]:
        return (
            dict(self._column_filters)
            if self._binding_filter_columns_shape
            else self.filter
        )

    def assign_binding_filter(self, value: object) -> tuple[bool, str]:
        global_filter = ""
        column_filters: dict[str, str] = {}
        columns_shape = isinstance(value, Mapping)
        if isinstance(value, str):
            global_filter = _safe_line(value, MAX_TABLE_FILTER_BYTES)
        elif isinstance(value, Mapping):
            for key, candidate in value.items():
                if not isinstance(key, str) or not isinstance(candidate, str):
                    return (False, "table.filter: column filters must be strings")
                found = self._find_column(key)
                if found is None or not self._columns[found].filterable:
                    return (False, f"table.filter: column {key!r} is not filterable")
                bounded = _safe_line(candidate, MAX_TABLE_FILTER_BYTES)
                if bounded:
                    column_filters[key] = bounded
        else:
            return (False, "table.filter: expected a string or object")
        if (
            self.filter == global_filter
            and self._column_filters == column_filters
            and self._binding_filter_columns_shape == columns_shape
        ):
            return (True, "")
        self._assigning_binding_filter = True
        try:
            self._filter.set(global_filter)
        finally:
            self._assigning_binding_filter = False
        self._column_filters = column_filters
        self._binding_filter_columns_shape = columns_shape
        self._rebuild_index(announce_filter=True)
        self._notify_binding_filter_observers()
        return (not self._filter_error, self._filter_error)

    def add_binding_filter_observer(self, observer: Callable[[], None]) -> int:
        if not callable(observer):
            raise self._public_argument_failure(
                "add_binding_filter_observer",
                "observer",
                "table.filter observer must be callable",
            )
        identifier = self._next_binding_filter_observer
        self._next_binding_filter_observer += 1
        self._binding_filter_observers[identifier] = observer
        return identifier

    def remove_binding_filter_observer(self, identifier: int) -> bool:
        if type(identifier) is not int:
            raise self._public_argument_failure(
                "remove_binding_filter_observer",
                "identifier",
                "table.filter observer id must be an integer",
            )
        return self._binding_filter_observers.pop(identifier, None) is not None

    def _notify_binding_filter_observers(self) -> None:
        for identifier in tuple(self._binding_filter_observers):
            observer = self._binding_filter_observers.get(identifier)
            if observer is not None:
                observer()

    def set_sort(
        self,
        sorting: Sequence[TableSortDescriptor],
        announce: bool = True,
    ) -> bool:
        if not isinstance(sorting, Sequence) or isinstance(sorting, (str, bytes)):
            raise self._public_argument_failure(
                "set_sort",
                "sorting",
                "table sorting must be a descriptor sequence",
            )
        if type(announce) is not bool:
            raise self._public_argument_failure(
                "set_sort",
                "announce",
                "table sort announce flag must be a boolean",
            )
        if len(sorting) > MAX_SORT_COLUMNS:
            self._diagnose(f"table.sort: maximum is {MAX_SORT_COLUMNS} sort keys")
            return False
        seen: set[str] = set()
        copied: list[TableSortDescriptor] = []
        for descriptor in sorting:
            if not isinstance(descriptor, TableSortDescriptor):
                raise self._public_argument_failure(
                    "set_sort",
                    "sorting",
                    "table sorting must contain TableSortDescriptor values",
                )
            found = self._find_column(descriptor.column)
            if (
                found is None
                or not self._columns[found].sortable
                or descriptor.column in seen
            ):
                self._diagnose(
                    f"table.sort: invalid or duplicate column {descriptor.column!r}"
                )
                return False
            seen.add(descriptor.column)
            copied.append(descriptor)
        self._sorting = copied
        self._rebuild_index(announce_sort=announce)
        return not self._sort_error

    def cycle_sort(self, column: str, multi: bool = False) -> bool:
        if not isinstance(column, str) or type(multi) is not bool:
            raise self._public_argument_failure(
                "cycle_sort",
                "column/multi",
                "table sort cycle requires a string column and boolean multi",
            )
        found = self._find_column(column)
        if found is None or not self._columns[found].sortable:
            return False
        next_sort = list(self._sorting) if multi else []
        existing = next(
            (index for index, value in enumerate(next_sort) if value.column == column),
            None,
        )
        if existing is None:
            next_sort.append(TableSortDescriptor(column))
        elif next_sort[existing].direction is TableSortDirection.ASC:
            next_sort[existing] = replace(
                next_sort[existing], direction=TableSortDirection.DESC
            )
        else:
            del next_sort[existing]
        return self.set_sort(next_sort, announce=True)

    def _compare_rows(self, left_index: int, right_index: int) -> int:
        eager = self._eager_model
        left = eager._record_ref(left_index)
        right = eager._record_ref(right_index)
        for descriptor in self._sorting:
            first = (
                left.get(descriptor.column, None) if isinstance(left, dict) else None
            )
            second = (
                right.get(descriptor.column, None) if isinstance(right, dict) else None
            )
            first_null = first is None
            second_null = second is None
            if first_null or second_null:
                if first_null != second_null:
                    order = -1 if descriptor.nulls is TableNulls.FIRST else 1
                    return order if first_null else -order
                continue
            order = 0
            if type(first) in {int, float} and type(second) in {int, float}:
                first_number = cast(int | float, first)
                second_number = cast(int | float, second)
                order = (
                    -1
                    if first_number < second_number
                    else 1
                    if first_number > second_number
                    else 0
                )
            elif isinstance(first, str) and isinstance(second, str):
                order = -1 if first < second else 1 if first > second else 0
            elif type(first) is bool and type(second) is bool:
                order = 0 if first == second else 1 if first else -1
            else:
                first_text = _json_text(first)
                second_text = _json_text(second)
                order = (
                    -1
                    if first_text < second_text
                    else 1
                    if first_text > second_text
                    else 0
                )
            if order:
                return (
                    -order if descriptor.direction is TableSortDirection.DESC else order
                )
        return 0

    def _finish_sorted_index(
        self,
        generation: int,
        candidate: list[int],
        announce_sort: bool,
        error: str = "",
    ) -> None:
        if (
            generation != self._sort_generation
            or not self.mounted
            or not self._sorting_active
        ):
            return
        if self._sort_timeout_timer is not None and self._scheduler is not None:
            self._scheduler.cancel(self._sort_timeout_timer)
        self._sort_timeout_timer = None
        self._sorting_active = False
        self.set_interaction("sorting", "idle")
        self._bump_sort_counter("completed")
        if error:
            self._sort_error = _safe_line(error, MAX_RENDERED_CELL_BYTES)
            self._sorting.clear()
            self._diagnose(f"table.sort: {self._sort_error}")
            if (
                self._pending_sort_command is not None
                and self._commands is not None
                and self._pending_sort_command[0] == generation
            ):
                correlation = self._pending_sort_command[1]
                self._pending_sort_command = None
                self._commands.complete(
                    correlation,
                    CommandResult.failed(f"table.sort: {self._sort_error}"),
                )
            self.mark_invalidated(InvalidationClass.PAINT)
            return

        self._sort_error = ""
        self._indices = candidate
        self._reconcile_identity()
        self.set_presentation_state(
            PresentationState.EMPTY if not self._indices else PresentationState.NORMAL
        )
        if announce_sort:
            self._announce_sort()
        if (
            self._pending_sort_command is not None
            and self._commands is not None
            and self._pending_sort_command[0] == generation
        ):
            correlation = self._pending_sort_command[1]
            self._pending_sort_command = None
            self._commands.complete(
                correlation,
                CommandResult.completed({"sort": self._sort_json()}),
            )
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _on_sort_timeout(self, generation: int) -> None:
        if (
            generation != self._sort_generation
            or not self.mounted
            or not self._sorting_active
        ):
            return
        self._sort_timeout_timer = None
        self._sorting_active = False
        self.set_interaction("sorting", "idle")
        self._bump_sort_counter("timed_out")
        self._bump_sort_counter("late_discarded")
        self._sort_error = (
            f"sort worker timed out after {self._sort_timeout_ms} ms; "
            "order remains unsorted"
        )
        self._sorting.clear()
        self._diagnose(f"table.sort: {self._sort_error}")
        if (
            self._pending_sort_command is not None
            and self._commands is not None
            and self._pending_sort_command[0] == generation
        ):
            correlation = self._pending_sort_command[1]
            self._pending_sort_command = None
            self._commands.complete(
                correlation,
                CommandResult.failed(f"table.sort: {self._sort_error}"),
            )
        self.mark_invalidated(InvalidationClass.PAINT)

    def _submit_sort(self, generation: int, announce_sort: bool) -> bool:
        if self._sort_executor is None or self.tree is None or self._scheduler is None:
            self._sort_error = "sort worker is unavailable"
            return False

        sorting = tuple(self._sorting)
        eager = self._eager_model
        snapshot: list[_SortSnapshotRow] = []
        for row_index in self._indices:
            record = eager._record_ref(row_index)
            values: list[object] = []
            for descriptor in sorting:
                value = (
                    record.get(descriptor.column) if isinstance(record, dict) else None
                )
                values.append(deepcopy(value))
            snapshot.append(_SortSnapshotRow(row_index, tuple(values)))

        owner = weakref.ref(self)
        queue = self.tree.queue
        widget_id = self.identifier

        def run_sort() -> None:
            error = ""
            candidate: list[int] = []
            try:
                snapshot.sort(
                    key=cmp_to_key(
                        lambda first, second: _compare_sort_rows(first, second, sorting)
                    )
                )
                candidate = [row.index for row in snapshot]
            except BaseException as failure:
                error = f"sort worker failed: {type(failure).__name__}"

            def finish() -> None:
                selected = owner()
                if selected is not None:
                    selected._finish_sorted_index(
                        generation,
                        candidate,
                        announce_sort,
                        error,
                    )

            result = queue.post(
                Message(
                    Lane.PROVIDER,
                    finish,
                    coalesce_key=f"table-sort-complete:{widget_id}:{generation}",
                    replace_on_coalesce=True,
                )
            )
            if result is PostResult.REJECTED:
                selected = owner()
                if selected is not None:
                    selected._bump_sort_counter("queue_rejected")

        if not self._sort_executor.submit(run_sort):
            self._bump_sort_counter("rejected")
            self._sort_error = "sort worker is busy; order remains unsorted"
            return False
        self._bump_sort_counter("submitted")

        def timeout() -> None:
            selected = owner()
            if selected is not None:
                selected._on_sort_timeout(generation)

        self._sort_timeout_timer = self._scheduler.call_later(
            self._sort_timeout_ms,
            timeout,
        )
        return True

    def _rebuild_index(
        self,
        announce_filter: bool = False,
        announce_sort: bool = False,
    ) -> None:
        if self._pending_sort_command is not None and self._commands is not None:
            self._commands.complete(
                self._pending_sort_command[1],
                CommandResult.failed("table sort was superseded"),
            )
            self._pending_sort_command = None
        if self._sort_timeout_timer is not None and self._scheduler is not None:
            self._scheduler.cancel(self._sort_timeout_timer)
        self._sort_timeout_timer = None
        if self._sorting_active:
            self._bump_sort_counter("late_discarded")
        self._sort_generation += 1
        generation = self._sort_generation
        self._sorting_active = False
        self.set_interaction("sorting", "idle")
        self._indices.clear()
        self._renderer_configuration_error = False
        self._filter_error = ""
        self._sort_error = ""

        if self.mounted:
            renderer_names = [self._row_renderer.get()] + [
                column.cell_renderer for column in self._columns
            ]
            for name in renderer_names:
                if name and item_renderer(self._renderers, name) is None:
                    self._filter_error = f"renderer {name!r} is not registered"
                    self._renderer_configuration_error = True
                    break

        filters = [] if self._filter_error else self._compile_filters()
        # A lazy row provider materializes rows on demand; pattern evaluation
        # would force the whole model through the row callbacks.
        if not self._filter_error and self._lazy and filters:
            self._filter_error = (
                "filtering is unavailable over a lazy row provider"
            )
        if not self._filter_error and filters:
            eager = self._eager_model
            for row in _uniform_sample(eager.row_count, REGEX_PROBE_ROWS):
                _matched, exceeded = self._row_matches(
                    eager._record_ref(row), filters
                )
                if exceeded:
                    self._filter_error = "pattern too slow; filter aborted"
                    break

        if not self._filter_error:
            count = min(self._model.row_count, MAX_ROW_COUNT)
            if filters:
                eager = self._eager_model
                for index in range(count):
                    matched, exceeded = self._row_matches(
                        eager._record_ref(index), filters
                    )
                    if matched:
                        self._indices.append(index)
                    if exceeded:
                        self._indices.clear()
                        self._filter_error = "pattern too slow; filter aborted"
                        break
            else:
                # No filter: the visible index is every model row in model
                # order, filled without touching any record.
                self._indices.extend(range(count))

        sort_eligible = (
            not self._filter_error
            and self._sorting
            and self._indices
            and self._visible_column_indices()
        )
        if sort_eligible and self._lazy:
            # Sorting would materialize every row; refuse exactly like a
            # failed managed sort so callers see an honest rejection.
            self._sort_error = "sorting is unavailable over a lazy row provider"
            self._sorting.clear()
            self._diagnose(f"table.sort: {self._sort_error}")
            announce_sort = False
        elif sort_eligible:
            self._sorting_active = True
            self.set_interaction("sorting", "active")
            self.mark_invalidated(InvalidationClass.PAINT)
            if self.mounted and self.tree is not None:
                if self._submit_sort(generation, announce_sort):
                    self._reconcile_identity()
                    self.set_presentation_state(
                        PresentationState.EMPTY
                        if not self._indices
                        else PresentationState.NORMAL
                    )
                    if announce_filter:
                        self._announce_filter()
                    self.mark_invalidated(InvalidationClass.MEASURE)
                    return
                self._sorting_active = False
                self.set_interaction("sorting", "idle")
                self._sorting.clear()
                self._diagnose(f"table.sort: {self._sort_error}")
                announce_sort = False
            else:
                self._indices.sort(key=cmp_to_key(self._compare_rows))
                self._sorting_active = False
                self.set_interaction("sorting", "idle")

        self._reconcile_identity()
        if self._filter_error:
            self.set_presentation_state(PresentationState.ERROR, self._filter_error)
        elif not self._visible_column_indices():
            self.set_presentation_state(
                PresentationState.ERROR, "table has no visible columns"
            )
        elif not self._indices:
            self.set_presentation_state(PresentationState.EMPTY)
        else:
            self.set_presentation_state(PresentationState.NORMAL)
        if announce_filter:
            self._announce_filter()
        if announce_sort:
            self._announce_sort()
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _reconcile_identity(self) -> None:
        previous_anchor = self._scroll.identity
        seen_dropped = self._seen_dropped
        dropped = self._model_dropped()
        self._seen_dropped = dropped
        self._row_selection.prune(self._contains_row_identity)
        for key, identity in tuple(self._cell_selection.items()):
            if (
                not self._contains_row_identity(identity)
                or self._find_column(key[1]) is None
            ):
                del self._cell_selection[key]

        desired = (
            self._hidden_cursor_identity
            if self._hidden_cursor_identity is not None
            else self._cursor.identity
        )
        if desired is not None and not self._contains_row_identity(desired):
            desired = None
            self._hidden_cursor_identity = None
        desired_row = None if desired is None else self._find_visible_identity(desired)
        if desired_row is not None:
            self._cursor.scroll_to(desired_row, len(self._indices), self._identity_at)
            self._hidden_cursor_identity = None
        elif desired is not None:
            self._hidden_cursor_identity = desired
            self._cursor.scroll_to(
                self._cursor.row, len(self._indices), self._identity_at
            )
        else:
            current_row = (
                None
                if self._cursor.identity is None
                else self._find_visible_identity(self._cursor.identity)
            )
            self._cursor.scroll_to(
                self._cursor.row if current_row is None else current_row,
                len(self._indices),
                self._identity_at,
            )

        scroll_row = (
            None
            if self._scroll.identity is None
            else self._find_visible_identity(self._scroll.identity)
        )
        self._scroll.scroll_to(
            self._scroll.row if scroll_row is None else scroll_row,
            len(self._indices),
            self._identity_at,
        )
        evicted_anchor: _RowIdentity | None = None
        if (
            previous_anchor is not None
            and self._indices
            and not self._contains_row_identity(previous_anchor)
            and dropped > seen_dropped
        ):
            evicted_anchor = previous_anchor
        if self._eviction_marker.active:
            anchor = self._eviction_marker.anchor_key
            if anchor is not None:
                restored: _RowIdentity
                if isinstance(anchor, dict):
                    restored = _SequenceKey(cast(int, anchor["$seq"]))
                else:
                    restored = anchor
                if self._contains_row_identity(restored):
                    self._eviction_marker.clear()
        self._eviction_marker.observe_update(
            evicted_anchor=None
            if evicted_anchor is None
            else _identity_json(evicted_anchor),
            dropped_delta=dropped - seen_dropped,
            at_tail=self._pre_update_at_tail or self._at_tail(),
            model_empty=not self._indices,
        )
        visible = self._visible_column_indices()
        if self._find_visible_column(self._cursor_column) is None:
            self._cursor_column = "" if not visible else self._columns[visible[0]].key
        self.set_interaction(
            "cursor",
            "present"
            if self._cursor.identity is not None and self._cursor_column
            else "none",
        )
        self.set_interaction(
            "selected",
            "none"
            if self._row_selection.empty and not self._cell_selection
            else "some",
        )
        self._keep_cursor_visible()

    def _rows_origin_y(self) -> int:
        return self.content_rect.origin.y + (1 if self._header.get() else 0)

    def _rows_height(self) -> int:
        return max(
            0,
            self.content_rect.size.height
            - (1 if self._header.get() else 0)
            - (1 if self._show_counts.get() else 0),
        )

    def _marker_rows(self) -> int:
        return 1 if self._eviction_marker.active else 0

    def _at_tail(self) -> bool:
        if not self._indices:
            return True
        viewport = max(1, self._rows_height())
        return self._scroll.row + viewport >= len(self._indices)

    def _note_scrolled(self) -> None:
        self._eviction_marker.observe_scroll(at_tail=self._at_tail())

    @property
    def visible_range(self) -> VisibleRange:
        return compute_visible_range(
            len(self._indices),
            self._scroll.row,
            max(0, self._rows_height() - self._marker_rows()),
        )

    def _keep_cursor_visible(self) -> None:
        if not self.content_rect.size.height:
            return
        if not self._indices or self._cursor.identity is None:
            return
        viewport = max(1, self._rows_height() - self._marker_rows())
        before = self._scroll.row
        if self._cursor.row < before:
            self._scroll.scroll_to(
                self._cursor.row, len(self._indices), self._identity_at
            )
        elif self._cursor.row >= before + viewport:
            self._scroll.scroll_to(
                self._cursor.row - viewport + 1,
                len(self._indices),
                self._identity_at,
            )
        if self._scroll.row != before:
            self._note_scrolled()

        visible = self._visible_column_indices()
        cursor_position = self._find_visible_column(self._cursor_column)
        if cursor_position is None or not self._resolved_widths:
            return
        pinned = min(self._pin_columns.get(), len(visible))
        if cursor_position < pinned:
            return
        gap = 1 if self._grid.get() else 0
        pinned_width = 0
        for position in range(pinned):
            pinned_width += self._resolved_widths[self._columns[visible[position]].key]
            if position + 1 < len(visible):
                pinned_width += gap
        viewport_width = max(0, self.content_rect.size.width - pinned_width)
        start = 0
        for position in range(pinned, cursor_position):
            start += self._resolved_widths[self._columns[visible[position]].key] + gap
        width = self._resolved_widths[self._columns[visible[cursor_position]].key]
        if start < self._horizontal_scroll:
            self._horizontal_scroll = start
        elif start + width > self._horizontal_scroll + viewport_width:
            self._horizontal_scroll = max(0, start + width - max(1, viewport_width))

    def move_cursor(self, dx: int, dy: int) -> bool:
        if type(dx) is not int or type(dy) is not int:
            raise self._public_argument_failure(
                "move_cursor",
                "dx/dy",
                "table cursor deltas must be integers",
            )
        visible = self._visible_column_indices()
        if not self._indices or not visible or (dx == 0 and dy == 0):
            return False
        old_row = self._cursor.row
        old_column = self._cursor_column
        self._cursor.scroll_by(dy, len(self._indices), self._identity_at)
        self._hidden_cursor_identity = None
        current = self._find_visible_column(self._cursor_column) or 0
        next_column = min(max(current + dx, 0), len(visible) - 1)
        self._cursor_column = self._columns[visible[next_column]].key
        self._keep_cursor_visible()
        self._note_visible_overflow()
        self.set_interaction("cursor", "present")
        self.mark_invalidated(InvalidationClass.PAINT)
        return old_row != self._cursor.row or old_column != self._cursor_column

    def move_cursor_page(self, pages: int) -> bool:
        if type(pages) is not int:
            raise self._public_argument_failure(
                "move_cursor_page",
                "pages",
                "table cursor page delta must be an integer",
            )
        page = max(1, self._rows_height() - 1)
        return self.move_cursor(0, pages * page)

    def move_cursor_edge(self, row_axis: bool, end: bool) -> bool:
        if type(row_axis) is not bool or type(end) is not bool:
            raise self._public_argument_failure(
                "move_cursor_edge",
                "row_axis/end",
                "table cursor edge flags must be booleans",
            )
        visible = self._visible_column_indices()
        if not self._indices or not visible:
            return False
        old_row = self._cursor.row
        old_column = self._cursor_column
        if row_axis:
            self._cursor.scroll_to(
                len(self._indices) - 1 if end else 0,
                len(self._indices),
                self._identity_at,
            )
        else:
            self._cursor_column = self._columns[visible[-1] if end else visible[0]].key
        self._hidden_cursor_identity = None
        self._keep_cursor_visible()
        self._note_visible_overflow()
        self.mark_invalidated(InvalidationClass.PAINT)
        return old_row != self._cursor.row or old_column != self._cursor_column

    def _announce_selection(self) -> None:
        self.set_interaction(
            "selected",
            "none"
            if self._row_selection.empty and not self._cell_selection
            else "some",
        )
        if self.mounted:
            self.emit_event(
                "table.selection_changed",
                {
                    "mode": self._selection_mode.get(),
                    "rows": list(self.row_selection),
                    "cells": [
                        {"row": cell.row, "column": cell.column}
                        for cell in self.cell_selection
                    ],
                    "count": self._row_selection.size + len(self._cell_selection),
                },
            )
        self.mark_invalidated(InvalidationClass.SEMANTICS)

    def toggle_selection(self) -> bool:
        identity = self._cursor.identity
        if (
            self._selection_mode_value is TableSelectionMode.NONE
            or identity is None
            or not self._cursor_column
        ):
            return False
        if self._selection_mode_value is TableSelectionMode.CELL:
            key = (_identity_token(identity), self._cursor_column)
            if key in self._cell_selection:
                del self._cell_selection[key]
            elif len(self._cell_selection) < MAX_SELECTIONS:
                self._cell_selection[key] = identity
            else:
                self._diagnose("table.select: selection bound reached")
                return False
        elif self._selection_mode_value is TableSelectionMode.ROW:
            unchanged = self._row_selection.size == 1 and self._row_selection.contains(
                identity
            )
            self._row_selection.clear()
            self._row_selection.select(identity)
            if unchanged:
                return False
        else:
            was_selected = self._row_selection.contains(identity)
            now_selected = self._row_selection.toggle(identity)
            if not was_selected and not now_selected:
                self._diagnose("table.select: selection bound reached")
                return False
        self._announce_selection()
        return True

    def select_all(self) -> bool:
        if self._selection_mode_value is TableSelectionMode.NONE or not self._indices:
            return False
        self._row_selection.clear()
        self._cell_selection.clear()
        if self._selection_mode_value is TableSelectionMode.CELL:
            visible = self._visible_column_indices()
            for row in range(len(self._indices)):
                identity = self._identity_at(row)
                for column_index in visible:
                    if len(self._cell_selection) >= MAX_SELECTIONS:
                        break
                    column = self._columns[column_index].key
                    self._cell_selection[(_identity_token(identity), column)] = identity
                if len(self._cell_selection) >= MAX_SELECTIONS:
                    break
        elif self._selection_mode_value is TableSelectionMode.ROW:
            if self._cursor.identity is None:
                return False
            self._row_selection.select(self._cursor.identity)
        else:
            for row in range(len(self._indices)):
                if not self._row_selection.select(self._identity_at(row)):
                    break
        self._announce_selection()
        return True

    def clear_selection(self) -> bool:
        if self._row_selection.empty and not self._cell_selection:
            return False
        self._row_selection.clear()
        self._cell_selection.clear()
        self._announce_selection()
        return True

    def replace_row_selection(self, rows: Sequence[object]) -> bool:
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise self._public_argument_failure(
                "replace_row_selection",
                "rows",
                "table row selection replacement must be a sequence",
            )
        if self._selection_mode_value not in {
            TableSelectionMode.ROW,
            TableSelectionMode.MULTI_ROW,
        }:
            if not rows:
                return self.clear_selection()
            raise WidgetError("table.selection: row ranges do not match selection mode")
        if len(rows) > MAX_SELECTIONS or (
            self._selection_mode_value is TableSelectionMode.ROW and len(rows) > 1
        ):
            raise WidgetError("table.selection: row selection bound exceeded")
        selected: dict[_IdentityToken, _RowIdentity] = {}
        for row in rows:
            public = _public_identity(row)
            identity: _RowIdentity = (
                _SequenceKey(cast(int, public["$seq"]))
                if isinstance(public, dict)
                else cast(StableKey, public)
            )
            token = _identity_token(identity)
            if not self._contains_row_identity(identity):
                raise WidgetError("table.selection: row key is unavailable")
            if token in selected:
                raise WidgetError("table.selection: duplicate row key")
            selected[token] = identity
        current = tuple(_identity_token(value) for value in self._row_selection.values)
        if current == tuple(sorted(selected)) and not self._cell_selection:
            return False
        self._row_selection.clear()
        self._cell_selection.clear()
        for token in sorted(selected):
            self._row_selection.select(selected[token])
        self._announce_selection()
        return True

    def replace_cell_selection(self, cells: Sequence[TableCellKey]) -> bool:
        if isinstance(cells, (str, bytes)) or not isinstance(cells, Sequence):
            raise self._public_argument_failure(
                "replace_cell_selection",
                "cells",
                "table cell selection replacement must be a sequence",
            )
        if self._selection_mode_value is not TableSelectionMode.CELL:
            if not cells:
                return self.clear_selection()
            raise WidgetError(
                "table.selection: cell ranges do not match selection mode"
            )
        if len(cells) > MAX_SELECTIONS:
            raise WidgetError("table.selection: cell selection bound exceeded")
        selected: dict[tuple[_IdentityToken, str], _RowIdentity] = {}
        for cell in cells:
            if not isinstance(cell, TableCellKey):
                raise self._public_argument_failure(
                    "replace_cell_selection",
                    "cells",
                    "table cell selection requires TableCellKey values",
                )
            public = _public_identity(cell.row)
            identity: _RowIdentity = (
                _SequenceKey(cast(int, public["$seq"]))
                if isinstance(public, dict)
                else cast(StableKey, public)
            )
            token = (_identity_token(identity), cell.column)
            if (
                not self._contains_row_identity(identity)
                or self._find_visible_column(cell.column) is None
            ):
                raise WidgetError("table.selection: cell is unavailable")
            if token in selected:
                raise WidgetError("table.selection: duplicate cell")
            selected[token] = identity
        if self._cell_selection == selected and self._row_selection.empty:
            return False
        self._row_selection.clear()
        self._cell_selection = selected
        self._announce_selection()
        return True

    def activate_cursor(self) -> bool:
        if not self.mounted or self._cursor.identity is None or not self._cursor_column:
            return False
        record = self._record_at(self._cursor.row)
        value = (
            deepcopy(record.get(self._cursor_column))
            if isinstance(record, dict)
            else None
        )
        return self.emit_event(
            "table.cell_activated",
            {
                "row_key": _identity_json(self._cursor.identity),
                "column": self._cursor_column,
                "value": value,
                "record": deepcopy(record),
                "position": self._cursor.row + 1,
            },
        )

    def click_cell(self, row: int, column: str) -> bool:
        if type(row) is not int or not isinstance(column, str):
            raise self._public_argument_failure(
                "click_cell",
                "row/column",
                "table click requires an integer row and string column",
            )
        if (
            not 0 <= row < len(self._indices)
            or self._find_visible_column(column) is None
        ):
            return False
        self._cursor.scroll_to(row, len(self._indices), self._identity_at)
        self._hidden_cursor_identity = None
        self._cursor_column = column
        self._keep_cursor_visible()
        if self._selection_mode_value is not TableSelectionMode.NONE:
            self.toggle_selection()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def scroll_to(self, row: int, column: int = 0) -> None:
        if type(row) is not int or row < 0 or type(column) is not int or column < 0:
            raise self._public_argument_failure(
                "scroll_to",
                "row/column",
                "table scroll position must contain non-negative integers",
            )
        self._scroll.scroll_to(row, len(self._indices), self._identity_at)
        self._note_scrolled()
        self.scroll_columns(column - self._horizontal_scroll)
        self._note_visible_overflow()
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_to_anchor(self, anchor: object, column: int = 0) -> bool:
        if type(column) is not int or column < 0:
            raise self._public_argument_failure(
                "scroll_to_anchor",
                "column",
                "table scroll column must be a non-negative integer",
            )
        public = _public_identity(anchor)
        identity: _RowIdentity
        if isinstance(public, dict):
            identity = _SequenceKey(cast(int, public["$seq"]))
        else:
            identity = cast(StableKey, public)
        row = self._find_visible_identity(identity)
        if row is None:
            return False
        self.scroll_to(row, column)
        return True

    def scroll_rows(self, delta: int) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "scroll_rows",
                "delta",
                "table scroll delta must be an integer",
            )
        if not self._indices or delta == 0:
            return False
        before = self._scroll.row
        self._scroll.scroll_by(delta, len(self._indices), self._identity_at)
        self._note_scrolled()
        self._note_visible_overflow()
        self.mark_invalidated(InvalidationClass.PAINT)
        return before != self._scroll.row

    def scroll_columns(self, delta_cells: int) -> bool:
        if type(delta_cells) is not int:
            raise self._public_argument_failure(
                "scroll_columns",
                "delta_cells",
                "table horizontal scroll delta must be an integer",
            )
        if delta_cells == 0:
            return False
        before = self._horizontal_scroll
        self._horizontal_scroll = min(
            max(self._horizontal_scroll + delta_cells, 0), 1_000_000
        )
        self.mark_invalidated(InvalidationClass.PAINT)
        return before != self._horizontal_scroll

    def _autowidth_sample(self) -> list[int]:
        if not self._indices or self._auto_sample_bound == 0:
            return []
        sample: list[int] = []
        seen: set[int] = set()
        visible = self.visible_range
        for row in range(visible.first, visible.end):
            if len(sample) >= self._auto_sample_bound:
                break
            seen.add(row)
            sample.append(row)
        for row in _uniform_sample(len(self._indices), self._auto_sample_bound):
            if len(sample) >= self._auto_sample_bound:
                break
            if row not in seen:
                seen.add(row)
                sample.append(row)
        return sample

    def _surplus_count(self, record: JsonValue) -> int:
        if not isinstance(record, dict):
            return 0
        known = {column.key for column in self._columns}
        return sum(key not in known for key in record)

    def _intrinsic_column_width(self, column_index: int, sample: Sequence[int]) -> int:
        column = self._columns[column_index]
        widest = text_width(column.header) if self._header.get() else 0
        sort_index = next(
            (
                index
                for index, descriptor in enumerate(self._sorting)
                if descriptor.column == column.key
            ),
            None,
        )
        if self._header.get() and sort_index is not None:
            widest += 3 if len(self._sorting) > 1 else 2
        visible = self._visible_column_indices()
        first = bool(visible) and visible[0] == column_index
        last = bool(visible) and visible[-1] == column_index
        for row in sample:
            if self._row_renderer.get() and first:
                value, _error = self._render_row(self._record_at(row))
            elif self._row_renderer.get():
                value = ""
            else:
                value, _error = self._format_cell(self._record_at(row), column)
            if last and self._extra_cells_value is TableExtraCellPolicy.SURFACE:
                surplus = self._surplus_count(self._record_at(row))
                if surplus:
                    value += f" [+{surplus}]"
            widest = max(widest, text_width(value))
        return min(widest, column.max_width)

    def _resolve_widths(self, force_sample: bool = False) -> None:
        available = max(0, self.content_rect.size.width)
        if (
            not force_sample
            and not self._widths_dirty
            and self._resolved_for_width == available
        ):
            return
        visible = self._visible_column_indices()
        self._resolved_widths.clear()
        self._sampled_row_count = 0
        if not visible:
            self._resolved_for_width = available
            self._widths_dirty = False
            return
        sample = self._autowidth_sample()
        self._sampled_row_count = len(sample)
        gap = 1 if self._grid.get() else 0
        gap_total = gap * (len(visible) - 1)
        widths = [1] * len(visible)
        minima = [1] * len(visible)
        maxima = [4096] * len(visible)
        elastic: list[int] = []
        elastic_tracks: list[Track] = []
        fixed_total = 0
        for position, column_index in enumerate(visible):
            column = self._columns[column_index]
            minimum = column.min_width
            maximum = column.max_width
            if column.width.kind is LengthKind.MINMAX:
                minimum = max(minimum, resolve_bound(column.width.minimum, available))
                maximum = min(maximum, resolve_bound(column.width.maximum, available))
                if maximum < minimum:
                    minimum = maximum
            minima[position] = max(1, minimum)
            maxima[position] = max(minima[position], maximum)
            manual = self._manual_widths.get(column.key)
            if manual is not None:
                widths[position] = min(max(manual, minima[position]), maxima[position])
            else:
                kind = column.width.effective_kind
                if kind is LengthKind.CELLS:
                    widths[position] = column.width.effective_value
                elif kind is LengthKind.PERCENT:
                    widths[position] = column.width.effective_value * available // 100
                elif kind is LengthKind.AUTO:
                    widths[position] = self._intrinsic_column_width(
                        column_index, sample
                    )
                elif kind in {LengthKind.FR, LengthKind.FILL}:
                    widths[position] = minima[position]
                    inner = (
                        Length.fill()
                        if kind is LengthKind.FILL
                        else Length.fr(column.width.effective_value)
                    )
                    elastic.append(position)
                    elastic_tracks.append(
                        Track(
                            Length.minmax(
                                inner,
                                Bound.cells(minima[position]),
                                Bound.cells(maxima[position]),
                            )
                        )
                    )
                widths[position] = min(
                    max(widths[position], minima[position]), maxima[position]
                )
            if position not in elastic:
                fixed_total += widths[position]

        if elastic:
            elastic_available = max(0, available - gap_total - fixed_total)
            distribution = distribute(elastic_tracks, elastic_available)
            for index, position in enumerate(elastic):
                widths[position] = min(
                    max(distribution.extents[index], minima[position]),
                    maxima[position],
                )

        excess = max(0, gap_total + sum(widths) - available)
        shrinkable: list[tuple[int, int]] = []
        for position, width in enumerate(widths):
            if width > minima[position]:
                heapq.heappush(shrinkable, (-width, position))
        while excess and shrinkable:
            _negative_width, position = heapq.heappop(shrinkable)
            widths[position] -= 1
            excess -= 1
            if widths[position] > minima[position]:
                heapq.heappush(shrinkable, (-widths[position], position))

        for position, column_index in enumerate(visible):
            self._resolved_widths[self._columns[column_index].key] = widths[position]
        self._resolved_for_width = available
        self._widths_dirty = False

        pinned = min(self._pin_columns.get(), len(visible))
        pinned_consumed = 0
        for position in range(pinned):
            pinned_consumed += widths[position]
            if position + 1 < len(visible):
                pinned_consumed += gap
        scrolling_total = 0
        for position in range(pinned, len(visible)):
            scrolling_total += widths[position]
            if position + 1 < len(visible):
                scrolling_total += gap
        scrolling_viewport = max(0, available - pinned_consumed)
        self._horizontal_scroll = min(
            max(self._horizontal_scroll, 0),
            max(0, scrolling_total - scrolling_viewport),
        )
        self._keep_cursor_visible()

    def resize_column(self, column: str, width: int) -> bool:
        if not isinstance(column, str) or type(width) is not int:
            raise self._public_argument_failure(
                "resize_column",
                "column/width",
                "table resize requires a string column and integer width",
            )
        found = self._find_column(column)
        if found is None:
            return False
        spec = self._columns[found]
        clamped = min(max(width, spec.min_width), spec.max_width)
        if (
            self._manual_widths.get(spec.key) == clamped
            and self._resolved_widths.get(spec.key) == clamped
        ):
            return False
        self._manual_widths[spec.key] = clamped
        self._widths_dirty = True
        self._resolve_widths()
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def request_autowidth(self, column: str | None = None) -> bool:
        if column is not None and not isinstance(column, str):
            raise self._public_argument_failure(
                "request_autowidth",
                "column",
                "table autowidth column must be a string or None",
            )
        if column is not None:
            if self._find_column(column) is None:
                return False
            self._manual_widths.pop(column, None)
        else:
            self._manual_widths.clear()
        self._widths_dirty = True
        self._resolve_widths(force_sample=True)
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "columns":
            return dict(self._manual_widths) if self._manual_widths else "auto"
        if key == "column_order":
            return [column.key for column in self._columns]
        if key == "sort":
            return cast(JsonValue, self._sort_json())
        if key == "selection_keys":
            return list(self.row_selection)
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key == "columns":
            if value == "auto":
                self.request_autowidth()
                return
            if not isinstance(value, dict):
                raise WidgetError(
                    "table.persistence: columns must be 'auto' or an object"
                )
            self.request_autowidth()
            for column, width in value.items():
                if type(width) is not int:
                    raise WidgetError(
                        "table.persistence: column width must be an integer"
                    )
                if self._find_column(column) is not None:
                    self.resize_column(column, width)
            return
        if key == "column_order":
            if not isinstance(value, list) or any(
                not isinstance(item, str) for item in value
            ):
                raise WidgetError(
                    "table.persistence: column order must be a string array"
                )
            if len(set(value)) != len(value):
                raise WidgetError(
                    "table.persistence: column order contains a duplicate"
                )
            by_key = {column.key: column for column in self._columns}
            reordered = [by_key[item] for item in value if item in by_key]
            selected = set(value)
            reordered.extend(
                column for column in self._columns if column.key not in selected
            )
            if reordered:
                self.set_columns(reordered)
            return
        if key == "sort":
            if not isinstance(value, list):
                raise WidgetError("table.persistence: sort must be an array")
            sorting: list[TableSortDescriptor] = []
            try:
                for item in value:
                    if not isinstance(item, dict):
                        raise self._public_argument_failure(
                            "restore_persistence_field",
                            "value",
                            "sort entry requires a column",
                        )
                    sort_column_value = item.get("column")
                    if not isinstance(sort_column_value, str):
                        raise self._public_argument_failure(
                            "restore_persistence_field",
                            "value",
                            "sort entry requires a column",
                        )
                    direction_value = item.get("direction", "asc")
                    nulls_value = item.get("nulls", "last")
                    if not isinstance(direction_value, str) or not isinstance(
                        nulls_value, str
                    ):
                        raise self._public_argument_failure(
                            "restore_persistence_field",
                            "value",
                            "sort direction and null policy must be strings",
                        )
                    sorting.append(
                        TableSortDescriptor(
                            sort_column_value,
                            TableSortDirection(direction_value),
                            TableNulls(nulls_value),
                        )
                    )
            except (TypeError, ValueError) as error:
                raise WidgetError(
                    f"table.persistence: invalid sort: {error}"
                ) from error
            if not self.set_sort(sorting, announce=False):
                raise WidgetError("table.persistence: sort restore was rejected")
            return
        if key == "selection_keys":
            if not isinstance(value, list):
                raise WidgetError("table.persistence: selection keys must be an array")
            self._row_selection.clear()
            for item in value:
                if type(item) in {bool, int, float, str}:
                    stable = cast(StableKey, item)
                    if self._model.contains_key(stable):
                        self._row_selection.select(stable)
            self._announce_selection()
            return
        super().restore_persistence_field(key, value)

    def _schedule_overflow_autowidth(self) -> None:
        if (
            self._overflow_recompute_pending
            and self._scheduler is not None
            and self._overflow_timer is not None
        ):
            self._scheduler.cancel(self._overflow_timer)
        self._overflow_recompute_pending = True
        if self._scheduler is None:
            self._overflow_recompute_pending = False
            self._widths_dirty = True
            self._resolve_widths(force_sample=True)
            self.mark_invalidated(InvalidationClass.MEASURE)
            return
        owner = weakref.ref(self)

        def recompute() -> None:
            selected = owner()
            if selected is None or not selected.mounted:
                return
            selected._overflow_timer = None
            selected._overflow_recompute_pending = False
            selected._widths_dirty = True
            selected._resolve_widths(force_sample=True)
            selected.mark_invalidated(InvalidationClass.MEASURE)

        self._overflow_timer = self._scheduler.call_later(
            OVERFLOW_DEBOUNCE_MS, recompute, self.widget_scope
        )

    def _note_visible_overflow(self) -> None:
        if not self._resolved_widths or not self._indices:
            return
        visible_range = self.visible_range
        visible = self._visible_column_indices()
        first_visible = self._columns[visible[0]].key if visible else ""
        for column_index in visible:
            column = self._columns[column_index]
            if (
                column.width.effective_kind is not LengthKind.AUTO
                or column.key in self._manual_widths
            ):
                continue
            width = self._resolved_widths[column.key]
            for row in range(visible_range.first, visible_range.end):
                if self._row_renderer.get() and column.key == first_visible:
                    value, _error = self._render_row(self._record_at(row))
                elif self._row_renderer.get():
                    value = ""
                else:
                    value, _error = self._format_cell(self._record_at(row), column)
                if text_width(value) > width + OVERFLOW_SLACK:
                    self._schedule_overflow_autowidth()
                    return

    def _painted_columns(self) -> list[_PaintedColumn]:
        content = self.content_rect
        visible = self._visible_column_indices()
        if content.empty or not visible:
            return []
        output: list[_PaintedColumn] = []
        pinned = min(self._pin_columns.get(), len(visible))
        gap = 1 if self._grid.get() else 0
        x = content.origin.x
        for position in range(pinned):
            column_index = visible[position]
            width = self._resolved_widths[self._columns[column_index].key]
            cell = Rect.from_xywh(x, content.origin.y, width, content.size.height)
            output.append(
                _PaintedColumn(column_index, x, width, cell.intersection(content), True)
            )
            x += width
            if position + 1 < len(visible):
                x += gap
        scrolling_origin = min(x, content.right)
        virtual_x = 0
        scrolling_clip = Rect.from_xywh(
            scrolling_origin,
            content.origin.y,
            max(0, content.right - scrolling_origin),
            content.size.height,
        )
        for position in range(pinned, len(visible)):
            column_index = visible[position]
            width = self._resolved_widths[self._columns[column_index].key]
            cell_x = scrolling_origin + virtual_x - self._horizontal_scroll
            cell = Rect.from_xywh(cell_x, content.origin.y, width, content.size.height)
            clip = cell.intersection(content).intersection(scrolling_clip)
            if not clip.empty:
                output.append(_PaintedColumn(column_index, cell_x, width, clip, False))
            virtual_x += width
            if position + 1 < len(visible):
                virtual_x += gap
        return output

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        self._resolve_widths()
        painter.fill(content, self.resolved_style())
        painted = self._painted_columns()
        visible = self._visible_column_indices()
        gap = 1 if self._grid.get() else 0

        if self._header.get():
            header_style = self.resolved_style().merge(
                self.resolved_part_style("header")
            )
            header_style = replace(header_style, attrs=header_style.attrs | Attr.BOLD)
            for cell in painted:
                column = self._columns[cell.index]
                label = column.header
                sort_index = next(
                    (
                        index
                        for index, descriptor in enumerate(self._sorting)
                        if descriptor.column == column.key
                    ),
                    None,
                )
                if sort_index is not None:
                    direction = self._sorting[sort_index].direction
                    label += (
                        " \N{UPWARDS ARROW}"
                        if direction is TableSortDirection.ASC
                        else " \N{DOWNWARDS ARROW}"
                    )
                    if len(self._sorting) > 1:
                        label += str(sort_index + 1)
                if self._sorting_active:
                    label += " SORTING"
                elif self._sort_error:
                    label += " SORT ERROR"
                style = (
                    header_style.merge(self.resolved_part_style("sort-badge"))
                    if sort_index is not None
                    else header_style
                )
                clipped = painter.sub_painter(cell.clip)
                clipped.fill(
                    Rect.from_xywh(cell.x, content.origin.y, cell.width, 1),
                    header_style,
                )
                clipped.write_text(
                    Point(cell.x, content.origin.y),
                    ellipsize(label, cell.width, EllipsisPlacement.END),
                    style,
                )
                painter.absorb_dropped(clipped.dropped_writes)

        visible_range = self.visible_range
        marker_offset = self._marker_rows()
        if marker_offset:
            marker_style = self.resolved_part_style("eviction")
            marker_style = replace(marker_style, attrs=marker_style.attrs | Attr.DIM)
            painter.write_text(
                Point(content.origin.x, self._rows_origin_y()),
                ellipsize(
                    EVICTION_MARKER_TEXT, content.size.width, EllipsisPlacement.END
                ),
                marker_style,
            )
        for row in range(visible_range.first, visible_range.end):
            y = self._rows_origin_y() + marker_offset + row - visible_range.first
            record = self._record_at(row)
            identity = self._identity_at(row)
            row_style = self.resolved_style()
            if self._zebra.get() and row % 2 == 1:
                row_style = row_style.merge(self.resolved_part_style("zebra"))
            if self._row_selection.contains(identity):
                selected = self.resolved_part_style("selected")
                selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                row_style = row_style.merge(selected)
            if self._cursor.identity is not None and row == self._cursor.row:
                cursor_style = self.resolved_part_style("cursor-row")
                cursor_style = replace(
                    cursor_style, attrs=cursor_style.attrs | Attr.UNDERLINE
                )
                row_style = row_style.merge(cursor_style)

            rendered_row, row_renderer_error = (
                self._render_row(record) if self._row_renderer.get() else ("", False)
            )
            for cell in painted:
                column = self._columns[cell.index]
                if self._row_renderer.get():
                    value = rendered_row if visible and cell.index == visible[0] else ""
                    error = row_renderer_error
                else:
                    value, error = self._format_cell(record, column)
                if (
                    visible
                    and cell.index == visible[-1]
                    and self._extra_cells_value is TableExtraCellPolicy.SURFACE
                ):
                    surplus = self._surplus_count(record)
                    if surplus:
                        value += f" [+{surplus}]"

                cell_style = row_style
                cell_value: JsonValue | object = (
                    record.get(column.key, _MISSING)
                    if isinstance(record, dict)
                    else _MISSING
                )
                for rule in self._conditional_styles:
                    if rule.column == column.key and self._conditional_match(
                        rule, cell_value
                    ):
                        cell_style = cell_style.merge(rule.style)
                selection_key = (_identity_token(identity), column.key)
                if selection_key in self._cell_selection:
                    selected = self.resolved_part_style("selected")
                    selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                    cell_style = cell_style.merge(selected)
                if (
                    self._selection_mode_value is TableSelectionMode.CELL
                    and self._cursor.identity is not None
                    and row == self._cursor.row
                    and self._cursor_column == column.key
                ):
                    cell_style = replace(
                        cell_style, attrs=cell_style.attrs | Attr.REVERSE
                    )
                if error:
                    failed = self.resolved_part_style("cell-error")
                    failed = replace(failed, attrs=failed.attrs | Attr.BOLD)
                    cell_style = cell_style.merge(failed)

                clipped = painter.sub_painter(cell.clip)
                clipped.fill(Rect.from_xywh(cell.x, y, cell.width, 1), cell_style)
                clipped.write_text(
                    Point(cell.x, y),
                    ellipsize(value, cell.width, EllipsisPlacement.END),
                    cell_style,
                )
                painter.absorb_dropped(clipped.dropped_writes)

        if self._grid.get() and gap:
            grid_style = self.resolved_style()
            grid_style = replace(grid_style, attrs=grid_style.attrs | Attr.DIM)
            for cell in painted:
                separator = cell.x + cell.width
                if cell.clip.origin.x <= separator < content.right:
                    painter.write_text(
                        Point(separator, content.origin.y),
                        "\N{BOX DRAWINGS LIGHT VERTICAL}",
                        grid_style,
                    )
                    for y in range(
                        self._rows_origin_y(),
                        self._rows_origin_y() + self._rows_height(),
                    ):
                        painter.write_text(
                            Point(separator, y),
                            "\N{BOX DRAWINGS LIGHT VERTICAL}",
                            grid_style,
                        )

        if self._show_counts.get() and content.size.height > 0:
            count = f"{len(self._indices)}/{self._model.row_count}"
            if self._model_dropped():
                count += f" · {self._model_dropped()} dropped"
            if self._model.malformed_count:
                count += f" · {self._model.malformed_count} malformed"
            count_style = self.resolved_style()
            count_style = replace(count_style, attrs=count_style.attrs | Attr.DIM)
            painter.write_text(
                Point(content.origin.x, content.bottom - 1),
                ellipsize(count, content.size.width, EllipsisPlacement.END),
                count_style,
            )

    def _announce_filter(self) -> None:
        if self.mounted:
            self.emit_event(
                "table.filter_changed",
                {
                    "filter": self.filter,
                    "column_filters": dict(self._column_filters),
                    "mode": self._filter_mode.get(),
                    "matched": len(self._indices),
                    "total": self._model.row_count,
                    "error": self._filter_error or None,
                },
            )

    def _sort_json(self) -> list[dict[str, str]]:
        return [
            {
                "column": descriptor.column,
                "direction": descriptor.direction.value,
                "nulls": descriptor.nulls.value,
            }
            for descriptor in self._sorting
        ]

    def _announce_sort(self) -> None:
        if self.mounted:
            self.emit_event(
                "table.sort_changed",
                cast(JsonValue, {"sort": self._sort_json()}),
            )

    def _note_model_change(self) -> None:
        # Tail-pinning is judged against the pre-update view (a viewport at
        # the newest record stays pinned across the eviction), with the
        # post-update view as the fallback.
        self._pre_update_at_tail = self._at_tail()
        self._rebuild_index()
        self._note_visible_overflow()

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, _context: LayoutContext, content: Rect) -> None:
        geometry_changed = self._resolved_for_width != content.size.width
        if geometry_changed:
            self._widths_dirty = True
        self._resolve_widths(force_sample=geometry_changed)
        self._keep_cursor_visible()
        self._note_visible_overflow()

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        if state is not PresentationState.EMPTY:
            return
        self._cursor.scroll_to(0, 0, None)
        self._scroll.scroll_to(0, 0, None)
        self.set_interaction("cursor", "none")
        if self._model.row_count == 0:
            self._hidden_cursor_identity = None
            self._row_selection.clear()
            self._cell_selection.clear()
            self.set_interaction("selected", "none")

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        from ._model_export import MODEL_EXPORT_COMMAND_SCHEMA

        commands = self._commands
        definitions = (
            (
                "table.cursor_move",
                "Move table cursor",
                (
                    ArgField("dx", ArgKind.INTEGER),
                    ArgField("dy", ArgKind.INTEGER),
                ),
            ),
            (
                "table.cursor_page",
                "Move table cursor by pages",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "table.cursor_edge",
                "Move table cursor to an edge",
                (
                    ArgField("axis", ArgKind.STRING, required=True),
                    ArgField("edge", ArgKind.STRING, required=True),
                ),
            ),
            ("table.select_toggle", "Toggle table selection", ()),
            ("table.select_all", "Select all table records", ()),
            ("table.select_clear", "Clear table selection", ()),
            (
                "table.sort",
                "Sort table",
                (
                    ArgField("column", ArgKind.STRING),
                    ArgField("key", ArgKind.STRING),
                    ArgField("direction", ArgKind.STRING),
                    ArgField("nulls", ArgKind.STRING),
                    ArgField("multi", ArgKind.BOOLEAN),
                ),
            ),
            (
                "table.filter",
                "Filter table",
                (
                    ArgField("query", ArgKind.STRING, required=True),
                    ArgField("column", ArgKind.STRING),
                ),
            ),
            (
                "table.resize_column",
                "Resize table column",
                (
                    ArgField("column", ArgKind.STRING, required=True),
                    ArgField("width", ArgKind.INTEGER, required=True),
                ),
            ),
            (
                "table.autowidth",
                "Recompute table column widths",
                (ArgField("column", ArgKind.STRING),),
            ),
            ("model.export", "Export model content", MODEL_EXPORT_COMMAND_SCHEMA),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[Table, CommandContext], CommandResult],
            enabled: Callable[[Table, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("table was destroyed")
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

        add(
            "table.cursor_move",
            lambda selected, context: selected._cursor_move_command(context),
        )
        add(
            "table.cursor_page",
            lambda selected, context: selected._cursor_page_command(context),
        )
        add(
            "table.cursor_edge",
            lambda selected, context: selected._cursor_edge_command(context),
        )
        add(
            "table.select_toggle",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.toggle_selection()
                else CommandResult.failed("table.select: selection unchanged")
            ),
            lambda selected, _context: (
                selected.selection_mode is not TableSelectionMode.NONE
                and selected._cursor.identity is not None
            ),
        )
        add(
            "table.select_all",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.select_all()
                else CommandResult.failed("table.select_all: selection disabled")
            ),
            lambda selected, _context: (
                selected.selection_mode is not TableSelectionMode.NONE
                and bool(selected._indices)
            ),
        )
        add(
            "table.select_clear",
            lambda selected, _context: selected._select_clear_command(),
        )
        add(
            "table.sort",
            lambda selected, context: selected._sort_command(context),
        )
        add(
            "table.filter",
            lambda selected, context: selected._filter_command(context),
        )
        add(
            "table.resize_column",
            lambda selected, context: selected._resize_command(context),
        )
        add(
            "table.autowidth",
            lambda selected, context: selected._autowidth_command(context),
        )
        add(
            "model.export",
            lambda selected, context: selected._export_command(context),
            lambda selected, _context: selected._export_controller.available,
        )

    @staticmethod
    def _arg_int(context: CommandContext, name: str, default: int = 0) -> int:
        value = context.args.get(name, default)
        return value if type(value) is int else default

    @staticmethod
    def _arg_string(context: CommandContext, name: str, default: str = "") -> str:
        value = context.args.get(name, default)
        return value if isinstance(value, str) else default

    def _cursor_move_command(self, context: CommandContext) -> CommandResult:
        self.move_cursor(self._arg_int(context, "dx"), self._arg_int(context, "dy"))
        return CommandResult.completed()

    def _cursor_page_command(self, context: CommandContext) -> CommandResult:
        self.move_cursor_page(self._arg_int(context, "delta"))
        return CommandResult.completed()

    def _cursor_edge_command(self, context: CommandContext) -> CommandResult:
        axis = self._arg_string(context, "axis")
        edge = self._arg_string(context, "edge")
        if axis not in {"row", "column"} or edge not in {"start", "end"}:
            return CommandResult.failed(
                "table.cursor_edge: axis must be row/column and edge start/end"
            )
        self.move_cursor_edge(axis == "row", edge == "end")
        return CommandResult.completed()

    def _select_clear_command(self) -> CommandResult:
        self.clear_selection()
        return CommandResult.completed()

    def _sort_command(self, context: CommandContext) -> CommandResult:
        column = (
            self._arg_string(context, "column")
            if "column" in context.args
            else self._arg_string(context, "key")
        )
        direction = self._arg_string(context, "direction", "cycle")
        if direction == "ascending":
            direction = "asc"
        elif direction == "descending":
            direction = "desc"
        multi_value = context.args.get("multi", False)
        multi = multi_value if type(multi_value) is bool else False
        if direction == "cycle":
            if not self.cycle_sort(column, multi):
                detail = self._sort_error or "column is not sortable"
                return CommandResult.failed(f"table.sort: {detail}")
        else:
            if direction not in {"asc", "desc", "none"}:
                return CommandResult.failed(
                    "table.sort: direction must be asc, desc, none, or cycle"
                )
            next_sort = list(self._sorting) if multi else []
            next_sort = [
                descriptor for descriptor in next_sort if descriptor.column != column
            ]
            if direction != "none":
                nulls = self._arg_string(context, "nulls", "last")
                if nulls not in {"first", "last"}:
                    return CommandResult.failed(
                        "table.sort: nulls must be first or last"
                    )
                next_sort.append(
                    TableSortDescriptor(
                        column,
                        TableSortDirection(direction),
                        TableNulls(nulls),
                    )
                )
            if not self.set_sort(next_sort, announce=True):
                detail = self._sort_error or "column is not sortable"
                return CommandResult.failed(f"table.sort: {detail}")
        if self._sorting_active:
            self._pending_sort_command = (
                self._sort_generation,
                context.trace_id,
            )
            return CommandResult.pending()
        return CommandResult.completed({"sort": self._sort_json()})

    def _filter_command(self, context: CommandContext) -> CommandResult:
        query = self._arg_string(context, "query")
        if "column" in context.args:
            ok = self.set_column_filter(self._arg_string(context, "column"), query)
        else:
            self.set_filter(query)
            ok = not self._filter_error
        return (
            CommandResult.completed({"matched": len(self._indices)})
            if ok
            else CommandResult.failed(self._filter_error)
        )

    def _resize_command(self, context: CommandContext) -> CommandResult:
        changed = self.resize_column(
            self._arg_string(context, "column"),
            self._arg_int(context, "width"),
        )
        return (
            CommandResult.completed()
            if changed
            else CommandResult.failed(
                "table.resize_column: unknown or unchanged column"
            )
        )

    def _autowidth_command(self, context: CommandContext) -> CommandResult:
        column = (
            self._arg_string(context, "column") if "column" in context.args else None
        )
        return (
            CommandResult.completed({"widths": self.resolved_widths})
            if self.request_autowidth(column)
            else CommandResult.failed("table.autowidth: unknown column")
        )

    def _export_command(self, context: CommandContext) -> CommandResult:
        from avui.persistence.export import ExportDataset, ExportScope

        def dataset(scope: ExportScope) -> ExportDataset:
            lazy = self.lazy_model
            if scope is ExportScope.WHAT_I_SEE:
                if lazy is not None:
                    records = tuple(
                        deepcopy(lazy.record_at(index))
                        for index in self._indices
                    )
                else:
                    records = tuple(
                        deepcopy(self._eager_model._record_ref(index))
                        for index in self._indices
                    )
                return ExportDataset(
                    records,
                    tuple(
                        self._columns[index].key
                        for index in self._visible_column_indices()
                    ),
                )
            if lazy is not None:
                # Export is an explicit user command: the full sweep
                # materializes every logical row.
                return ExportDataset(
                    tuple(
                        deepcopy(lazy.record_at(index))
                        for index in range(lazy.row_count)
                    ),
                    tuple(column.name for column in lazy.columns),
                )
            return ExportDataset(
                tuple(
                    deepcopy(item.record) for item in self._eager_model.rows
                ),
                tuple(column.name for column in self._eager_model.columns),
            )

        return self._export_controller.start(context, self.address, dataset)

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            key = _payload_string(context, "key")
            command: tuple[str, dict[str, Any] | None] | None = None
            if key == "Up":
                command = ("table.cursor_move", {"dy": -1})
            elif key == "Down":
                command = ("table.cursor_move", {"dy": 1})
            elif key == "Left":
                command = ("table.cursor_move", {"dx": -1})
            elif key == "Right":
                command = ("table.cursor_move", {"dx": 1})
            elif key == "PageUp":
                command = ("table.cursor_page", {"delta": -1})
            elif key == "PageDown":
                command = ("table.cursor_page", {"delta": 1})
            elif key == "Home":
                command = (
                    "table.cursor_edge",
                    {"axis": "column", "edge": "start"},
                )
            elif key == "End":
                command = (
                    "table.cursor_edge",
                    {"axis": "column", "edge": "end"},
                )
            elif key == "Ctrl+Home":
                selected.move_cursor_edge(False, False)
                selected.move_cursor_edge(True, False)
            elif key == "Ctrl+End":
                selected.move_cursor_edge(False, True)
                selected.move_cursor_edge(True, True)
            elif key == "Space":
                command = ("table.select_toggle", None)
            elif key == "Enter":
                selected.activate_cursor()
            elif key == "Ctrl+A":
                command = ("table.select_all", None)
            elif key == "=":
                command = ("table.autowidth", None)
            else:
                return
            if command is not None:
                context.dispatch_command(command[0], command[1])
            context.mark_handled()

        def wheel_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            dy = _payload_int(context, "delta_y")
            dx = _payload_int(context, "delta_x")
            if dy:
                selected.scroll_rows(-dy * _WHEEL_ROWS)
                context.mark_handled()
            elif dx:
                selected.scroll_columns(-dx * _WHEEL_ROWS)
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            x = _payload_int(context, "x")
            y = _payload_int(context, "y")
            painted = selected._painted_columns()
            for cell in painted:
                if (
                    x == cell.x + cell.width
                    and selected.content_rect.origin.y
                    <= y
                    < selected.content_rect.bottom
                ):
                    selected._resizing_column = cell.index
                    selected._resize_start_x = x
                    selected._resize_start_width = cell.width
                    context.mark_handled()
                    return
            for cell in painted:
                if not cell.clip.left <= x < cell.clip.right:
                    continue
                if selected._header.get() and y == selected.content_rect.origin.y:
                    selected.cycle_sort(selected._columns[cell.index].key)
                    context.mark_handled()
                    return
                if (
                    selected._rows_origin_y()
                    <= y
                    < selected._rows_origin_y() + selected._rows_height()
                ):
                    row = selected._scroll.row + y - selected._rows_origin_y()
                    if row < len(selected._indices):
                        selected.click_cell(row, selected._columns[cell.index].key)
                        context.mark_handled()
                    return

        def pointer_moved(context: EventContext) -> None:
            selected = owner()
            if selected is None or selected._resizing_column is None:
                return
            x = _payload_int(context, "x")
            selected.resize_column(
                selected._columns[selected._resizing_column].key,
                selected._resize_start_width + x - selected._resize_start_x,
            )
            context.mark_handled()

        def pointer_released(context: EventContext) -> None:
            selected = owner()
            if selected is not None and selected._resizing_column is not None:
                selected._resizing_column = None
                context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.mouse.wheel", wheel_input),
            ("input.mouse.pressed", pointer_pressed),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.released", pointer_released),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._scheduler = owner.scheduler
        if self._sort_executor is None:
            self._sort_executor = _default_sort_executor()
        self._renderers = owner.item_renderer_registry
        self._commands = owner.command_registry
        self._router = owner.router
        if self._commands is not None:
            self._export_controller.attach(
                owner.queue,
                self._commands,
                owner.export_service,
                owner.operator_audit,
                owner.scheduler,
                self.widget_scope,
                "table",
            )
        self._register_commands()
        self._register_input_handlers()
        self._rebuild_index()

    def _detach_runtime_services(self) -> None:
        self._export_controller.detach("table was unmounted")
        scheduler, self._scheduler = self._scheduler, None
        sort_timeout_timer, self._sort_timeout_timer = (
            self._sort_timeout_timer,
            None,
        )
        overflow_timer, self._overflow_timer = self._overflow_timer, None
        commands, self._commands = self._commands, None
        pending_sort_command, self._pending_sort_command = (
            self._pending_sort_command,
            None,
        )
        command_handlers = tuple(self._command_handlers)
        self._command_handlers.clear()
        router, self._router = self._router, None
        router_handlers = tuple(self._router_handlers)
        self._router_handlers.clear()
        self._renderers = None
        self._overflow_recompute_pending = False
        if self._sorting_active:
            self._bump_sort_counter("late_discarded")
        self._sort_generation += 1
        self._sorting_active = False
        self._resizing_column = None
        errors: list[BaseException] = []
        if scheduler is not None and sort_timeout_timer is not None:
            try:
                scheduler.cancel(sort_timeout_timer)
            except BaseException as error:
                errors.append(error)
        if scheduler is not None and overflow_timer is not None:
            try:
                scheduler.cancel(overflow_timer)
            except BaseException as error:
                errors.append(error)
        if commands is not None and pending_sort_command is not None:
            try:
                commands.complete(
                    pending_sort_command[1],
                    CommandResult.failed("table was unmounted"),
                )
            except BaseException as error:
                errors.append(error)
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
            self.set_interaction("sorting", "idle")
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("table runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            if self._model_finalizer.alive:
                self._model_finalizer()
        except BaseException as error:
            errors.append(error)
        self._model_subscription = 0
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("table disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        column_json: list[dict[str, object]] = []
        for column in self._columns:
            column_json.append(
                {
                    "key": column.key,
                    "header": column.header,
                    "type": column.type,
                    "width": str(column.width),
                    "min_width": column.min_width,
                    "max_width": column.max_width,
                    "resolved_width": self._resolved_widths.get(column.key),
                    "manual_width": self._manual_widths.get(column.key),
                    "hidden": column.hidden,
                    "sortable": column.sortable,
                    "filterable": column.filterable,
                    "cell_renderer": column.cell_renderer,
                }
            )

        visible_range = self.visible_range
        visible_columns = self._visible_column_indices()
        rows: list[dict[str, object]] = []
        for row in range(visible_range.first, visible_range.end):
            record = self._record_at(row)
            identity = self._identity_at(row)
            row_key = _identity_json(identity)
            cells: list[dict[str, object]] = []
            for position, column_index in enumerate(visible_columns):
                column = self._columns[column_index]
                value, error = self._format_cell(record, column)
                cells.append(
                    {
                        "role": "cell",
                        "column": column.key,
                        "column_header": column.header,
                        "column_index": position + 1,
                        "label": value,
                        "error": error,
                        "selected": (_identity_token(identity), column.key)
                        in self._cell_selection,
                        "cursor": self._cursor.identity is not None
                        and row == self._cursor.row
                        and self._cursor_column == column.key,
                    }
                )
            rows.append(
                {
                    "role": "row",
                    "name": row_key if isinstance(row_key, str) else "",
                    "row_key": row_key,
                    "row_index": row + 1,
                    "row_count": len(self._indices),
                    "position_in_set": row + 1,
                    "set_size": len(self._indices),
                    "selected": self._row_selection.contains(identity),
                    "cursor": self._cursor.identity is not None
                    and row == self._cursor.row,
                    "cells": cells,
                }
            )

        headers: list[dict[str, object]] = []
        for position, column_index in enumerate(visible_columns):
            column = self._columns[column_index]
            descriptor = next(
                (sort for sort in self._sorting if sort.column == column.key),
                None,
            )
            headers.append(
                {
                    "role": "column-header",
                    "column": column.key,
                    "label": column.header,
                    "column_index": position + 1,
                    "sort": (
                        None
                        if descriptor is None
                        else "ascending"
                        if descriptor.direction is TableSortDirection.ASC
                        else "descending"
                    ),
                }
            )

        output["accessibility"] = {
            "role": "grid",
            "row_count": len(self._indices),
            "column_count": len(visible_columns),
            "headers": headers,
            "rows": rows,
            "description": (
                None
                if not self.filter and not self._column_filters
                else f"{len(self._indices)} of {self._model.row_count} rows"
            ),
        }
        lazy = self.lazy_model
        if lazy is not None:
            model_counters: dict[str, object] = {
                "capacity": None,
                "eviction": "none",
                "dropped": 0,
                "ingested": 0,
                "summarized": 0,
                "malformed": 0,
                "key_collisions": 0,
                "materialized": lazy.materialized_total,
            }
        else:
            eager = self._eager_model
            model_counters = {
                "capacity": eager.buffer.capacity,
                "eviction": eager.buffer.policy.value,
                "dropped": eager.buffer.dropped,
                "ingested": eager.buffer.ingested,
                "summarized": eager.buffer.summarized,
                "malformed": eager.malformed_count,
                "key_collisions": eager.key_collisions,
            }

        output["table"] = {
            "model": self._model.id,
            "row_key": self._model.declared_key,
            "model_size": self._model.row_count,
            "visible_size": len(self._indices),
            "columns": column_json,
            "header": self._header.get(),
            "grid": self._grid.get(),
            "zebra": self._zebra.get(),
            "selection_mode": self._selection_mode.get(),
            "sort": self._sort_json(),
            "sorting_active": self._sorting_active,
            "sort_error": self._sort_error or None,
            "sort_worker": {
                "timeout_ms": self._sort_timeout_ms,
                "submitted": self.sort_counters.submitted,
                "rejected": self.sort_counters.rejected,
                "completed": self.sort_counters.completed,
                "queue_rejected": self.sort_counters.queue_rejected,
                "timed_out": self.sort_counters.timed_out,
                "late_discarded": self.sort_counters.late_discarded,
            },
            "filter": self.filter,
            "filter_mode": self._filter_mode.get(),
            "column_filters": dict(self._column_filters),
            "filter_error": self._filter_error or None,
            "renderer_configuration_error": self._renderer_configuration_error,
            "pin_columns": self._pin_columns.get(),
            "show_counts": self._show_counts.get(),
            "model_counters": model_counters,
            "row_renderer": self._row_renderer.get(),
            "extra_cells": self._extra_cells.get(),
            "cursor_key": self.cursor_identity,
            "cursor_visible_key": self.cursor_key,
            "cursor_row": self._cursor.row,
            "cursor_column": self._cursor_column,
            "row_selection": list(self.row_selection),
            "cell_selection": [
                {"row": cell.row, "column": cell.column} for cell in self.cell_selection
            ],
            "scroll_key": (
                None
                if self._scroll.identity is None
                else _identity_json(self._scroll.identity)
            ),
            "scroll_row": self._scroll.row,
            "eviction_marker": {
                "active": self._eviction_marker.active,
                "text": EVICTION_MARKER_TEXT,
                "anchor_key": self._eviction_marker.anchor_key,
                "events": self._eviction_marker.events,
                "under_scroll": self._eviction_marker.under_scroll,
            },
            "horizontal_scroll": self._horizontal_scroll,
            "auto_sample_bound": self._auto_sample_bound,
            "sampled_rows": self._sampled_row_count,
            "overflow_recompute_pending": self._overflow_recompute_pending,
            "conditional_style_rules": len(self._conditional_styles),
            "visible_range": {
                "first": visible_range.first,
                "count": visible_range.count,
                "overscan_first": visible_range.overscan_first,
                "overscan_count": visible_range.overscan_count,
            },
        }
        return output


__all__ = [
    "CELL_ERROR_GLYPH",
    "DEFAULT_AUTO_SAMPLE_BOUND",
    "LazyTableModel",
    "MAX_RENDERED_CELL_BYTES",
    "MAX_TABLE_FILTER_BYTES",
    "REGEX_ROW_BUDGET",
    "Table",
    "TableCellKey",
    "TableColumnSpec",
    "TableConditionalStyle",
    "TableExtraCellPolicy",
    "TableFilterMode",
    "TableNulls",
    "TablePredicateOp",
    "TableSelectionMode",
    "TableSortDescriptor",
    "TableSortDirection",
]
