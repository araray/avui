"""Bounded agent/task dependency graph (AVUI-AGT-003/015)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, cast
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Point, Rect, Size, Visibility
from avui.data import IncrementalParserSanitizer, TreeModel
from avui.errors import ArgumentError, LifecycleError, WidgetError
from avui.events import EventContext, EventRouter
from avui.focus import FocusManager
from avui.layout import LayoutContext
from avui.render import Painter
from avui.runtime import Scheduler
from avui.tags import Provenance, Tag, TagAssignment, validate_assignment
from avui.text._unicode import scalar_text
from avui.widget import DataWidget, InvalidationClass, PresentationState, Widget, WidgetConfig

from .text_buffer import TextBuffer, TextBufferConfig
from .text_view import TextView
from .tree_view import TreeView


DEFAULT_AGENT_GRAPH_MAX_NODES = 10_000
DEFAULT_AGENT_GRAPH_MAX_EDGES = 100_000
DEFAULT_AGENT_GRAPH_MAX_NODE_BYTES = 64 * 1024
DEFAULT_AGENT_GRAPH_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_MAX_NODES = 100_000
_MAX_EDGES = 1_000_000
_MAX_NODE_BYTES = 4 * 1024 * 1024
_MAX_TOTAL_BYTES = 256 * 1024 * 1024
_MAX_IDENTITY_BYTES = 4096
_MAX_TAGS_PER_NODE = 4096
_MAX_MODEL_OBSERVERS = 4096
_MAX_UNSIGNED_64 = (1 << 64) - 1
_TEXT_CHUNK_CHARACTERS = 1024
_DETAIL_BUFFER_MAX_LINES = 10_000
_DETAIL_BUFFER_MIN_LINE_BYTES = 64


def _agent_graph_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: dict[str, object] | None = None,
    address: str | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
        address=address,
    )


def _bounded_safe_text(
    value: str,
    maximum: int,
    *,
    label: str,
    parameter: str,
    source: str,
    one_line: bool = False,
) -> tuple[str, int, int]:
    """Own and sanitize text without a whole-input transient allocation."""

    if type(value) is not str:
        raise _agent_graph_argument(
            f"{label} must be a string",
            parameter,
            source,
        )
    sanitizer = IncrementalParserSanitizer()
    fragments: list[str] = []
    input_bytes = 0
    output_bytes = 0
    for offset in range(0, len(value), _TEXT_CHUNK_CHARACTERS):
        fragment = scalar_text(value[offset : offset + _TEXT_CHUNK_CHARACTERS])
        input_bytes += len(fragment.encode("utf-8"))
        if input_bytes > maximum:
            raise _agent_graph_argument(
                f"{label} exceeds {maximum} input bytes",
                parameter,
                source,
                context={"maximum_bytes": maximum},
            )
        safe = sanitizer.feed(fragment)
        if one_line:
            safe = safe.replace("\n", " ").replace("\r", " ")
        output_bytes += len(safe.encode("utf-8"))
        if output_bytes > maximum:
            raise _agent_graph_argument(
                f"{label} exceeds {maximum} bytes after sanitization",
                parameter,
                source,
                context={"maximum_bytes": maximum},
            )
        fragments.append(safe)
    tail = sanitizer.finish()
    if tail:
        if one_line:
            tail = tail.replace("\n", " ").replace("\r", " ")
        output_bytes += len(tail.encode("utf-8"))
        if output_bytes > maximum:
            raise _agent_graph_argument(
                f"{label} exceeds {maximum} bytes after sanitization",
                parameter,
                source,
                context={"maximum_bytes": maximum},
            )
        fragments.append(tail)
    return "".join(fragments), input_bytes, output_bytes


def _next_counter(value: int, resource: str, source: str) -> int:
    if value >= _MAX_UNSIGNED_64:
        raise LifecycleError(
            f"{resource} exhausted its unsigned 64-bit domain",
            code="runtime.agent_graph_counter_exhausted",
            source=source,
            context={"resource": resource, "maximum": _MAX_UNSIGNED_64},
            remediation="Create a fresh agent graph model or widget.",
        )
    return value + 1


def _saturating_counter(value: int) -> int:
    return min(_MAX_UNSIGNED_64, value + 1)


class AgentTaskState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting-approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentGraphNodeKind(str, Enum):
    AGENT = "agent"
    TASK = "task"


_STATE_MARKERS = {
    AgentTaskState.PENDING: "[ ]",
    AgentTaskState.RUNNING: "[>]",
    AgentTaskState.WAITING_APPROVAL: "[?]",
    AgentTaskState.SUCCEEDED: "[+]",
    AgentTaskState.FAILED: "[!]",
    AgentTaskState.CANCELLED: "[-]",
}


def agent_task_state_marker(state: AgentTaskState) -> str:
    if not isinstance(state, AgentTaskState):
        raise _agent_graph_argument(
            "agent task state marker requires AgentTaskState",
            "state",
            "avui.widgets.agent_task_state_marker",
        )
    return _STATE_MARKERS[state]


@dataclass(frozen=True, slots=True)
class AgentGraphConfig:
    max_nodes: int = DEFAULT_AGENT_GRAPH_MAX_NODES
    max_edges: int = DEFAULT_AGENT_GRAPH_MAX_EDGES
    max_node_bytes: int = DEFAULT_AGENT_GRAPH_MAX_NODE_BYTES
    max_total_bytes: int = DEFAULT_AGENT_GRAPH_MAX_TOTAL_BYTES

    def __post_init__(self) -> None:
        source = "avui.widgets.AgentGraphConfig"
        bounds = (
            ("max_nodes", self.max_nodes, 1, _MAX_NODES),
            ("max_edges", self.max_edges, 1, _MAX_EDGES),
            ("max_node_bytes", self.max_node_bytes, 1, _MAX_NODE_BYTES),
            (
                "max_total_bytes",
                self.max_total_bytes,
                self.max_node_bytes,
                _MAX_TOTAL_BYTES,
            ),
        )
        for name, value, minimum, maximum in bounds:
            if type(value) is not int or not minimum <= value <= maximum:
                raise _agent_graph_argument(
                    f"agent-graph {name} must be in [{minimum}, {maximum}]",
                    name,
                    source,
                    context={"minimum": minimum, "maximum": maximum},
                )


@dataclass(frozen=True, slots=True)
class AgentGraphNode:
    task_id: str
    label: str
    kind: AgentGraphNodeKind = AgentGraphNodeKind.TASK
    state: AgentTaskState = AgentTaskState.PENDING
    delegated_by: str | None = None
    dependencies: tuple[str, ...] = ()
    log_link: str = ""
    origin: str = ""
    approval_id: str = ""
    detail: str = ""
    tags: tuple[TagAssignment, ...] = ()
    started_ms: int | None = None
    finished_ms: int | None = None

    def __post_init__(self) -> None:
        source = "avui.widgets.AgentGraphNode"
        if not isinstance(self.kind, AgentGraphNodeKind):
            raise _agent_graph_argument(
                "agent graph node kind must be AgentGraphNodeKind",
                "kind",
                source,
            )
        if not isinstance(self.state, AgentTaskState):
            raise _agent_graph_argument(
                "agent graph node state must be AgentTaskState",
                "state",
                source,
            )
        if type(self.dependencies) is not tuple:
            raise _agent_graph_argument(
                "agent graph dependencies must be a tuple",
                "dependencies",
                source,
            )
        if len(self.dependencies) > _MAX_EDGES:
            raise _agent_graph_argument(
                "agent graph dependencies exceed their declared ceiling",
                "dependencies",
                source,
                context={"maximum": _MAX_EDGES},
            )
        if type(self.tags) is not tuple:
            raise _agent_graph_argument(
                "agent graph tags must be a tuple",
                "tags",
                source,
            )
        if len(self.tags) > _MAX_TAGS_PER_NODE:
            raise _agent_graph_argument(
                "agent graph tags exceed their declared ceiling",
                "tags",
                source,
                context={"maximum": _MAX_TAGS_PER_NODE},
            )

        remaining_input = _MAX_NODE_BYTES
        total_output = 0

        def own_text(
            value: str,
            maximum: int,
            *,
            label: str,
            parameter: str,
            one_line: bool = False,
        ) -> str:
            nonlocal remaining_input, total_output
            selected, input_bytes, output_bytes = _bounded_safe_text(
                value,
                min(maximum, remaining_input),
                label=label,
                parameter=parameter,
                source=source,
                one_line=one_line,
            )
            remaining_input -= input_bytes
            total_output += output_bytes
            if total_output > _MAX_NODE_BYTES:
                raise _agent_graph_argument(
                    "agent graph node text exceeds its aggregate byte ceiling",
                    parameter,
                    source,
                    context={"maximum_bytes": _MAX_NODE_BYTES},
                )
            return selected

        task_id = own_text(
            self.task_id,
            _MAX_IDENTITY_BYTES,
            label="agent graph task ID",
            parameter="task_id",
            one_line=True,
        )
        if not task_id:
            raise _agent_graph_argument(
                "agent graph task ID must be non-empty",
                "task_id",
                source,
            )
        label = own_text(
            self.label,
            _MAX_NODE_BYTES,
            label="agent graph label",
            parameter="label",
            one_line=True,
        )
        if not label:
            raise _agent_graph_argument(
                "agent graph label must be non-empty",
                "label",
                source,
            )
        delegated_by = (
            None
            if self.delegated_by is None
            else own_text(
                self.delegated_by,
                _MAX_IDENTITY_BYTES,
                label="agent graph delegation parent",
                parameter="delegated_by",
                one_line=True,
            )
            or None
        )
        dependencies = tuple(
            own_text(
                value,
                _MAX_IDENTITY_BYTES,
                label="agent graph dependency ID",
                parameter="dependencies",
                one_line=True,
            )
            for value in self.dependencies
        )
        if any(not value for value in dependencies):
            raise _agent_graph_argument(
                "agent graph dependency IDs must be non-empty",
                "dependencies",
                source,
            )
        if len(set(dependencies)) != len(dependencies):
            raise _agent_graph_argument(
                "agent graph dependency IDs must be unique",
                "dependencies",
                source,
            )
        log_link = own_text(
            self.log_link,
            _MAX_NODE_BYTES,
            label="agent graph log link",
            parameter="log_link",
            one_line=True,
        )
        origin = own_text(
            self.origin,
            _MAX_NODE_BYTES,
            label="agent graph origin",
            parameter="origin",
            one_line=True,
        )
        approval_id = own_text(
            self.approval_id,
            _MAX_IDENTITY_BYTES,
            label="agent graph approval ID",
            parameter="approval_id",
            one_line=True,
        )
        detail = own_text(
            self.detail,
            _MAX_NODE_BYTES,
            label="agent graph detail",
            parameter="detail",
        )

        tags: list[TagAssignment] = []
        for item in self.tags:
            if not isinstance(item, TagAssignment):
                raise _agent_graph_argument(
                    "agent graph tags must be TagAssignment values",
                    "tags",
                    source,
                )
            try:
                validate_assignment(item.tag, item.provenance)
            except Exception as error:
                raise _agent_graph_argument(
                    "agent graph tag assignment is invalid",
                    "tags",
                    source,
                ) from error
            tag_bytes = len(item.tag.text.encode("utf-8")) + 1
            if tag_bytes > remaining_input or total_output + tag_bytes > _MAX_NODE_BYTES:
                raise _agent_graph_argument(
                    "agent graph node tags exceed the aggregate byte ceiling",
                    "tags",
                    source,
                    context={"maximum_bytes": _MAX_NODE_BYTES},
                )
            remaining_input -= tag_bytes
            total_output += tag_bytes
            tags.append(item)

        for name, value in (
            ("started_ms", self.started_ms),
            ("finished_ms", self.finished_ms),
        ):
            if value is not None and (
                type(value) is not int or not 0 <= value <= (1 << 63) - 1
            ):
                raise _agent_graph_argument(
                    f"agent graph {name} must be a non-negative signed-64 integer",
                    name,
                    source,
                    context={"minimum": 0, "maximum": (1 << 63) - 1},
                )
        if self.finished_ms is not None and (
            self.started_ms is None or self.finished_ms < self.started_ms
        ):
            raise _agent_graph_argument(
                "agent graph finished_ms must follow started_ms",
                "finished_ms",
                source,
            )

        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "delegated_by", delegated_by)
        object.__setattr__(self, "dependencies", dependencies)
        object.__setattr__(self, "log_link", log_link)
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "approval_id", approval_id)
        object.__setattr__(self, "detail", detail)
        object.__setattr__(self, "tags", tuple(tags))


class AgentGraphError(WidgetError, ValueError):
    default_code = "runtime.agent_graph_invalid"
    default_remediation = "Correct the agent graph node or operation and retry."


def _agent_graph_error(
    message: str,
    operation: str,
    *,
    context: dict[str, object] | None = None,
) -> AgentGraphError:
    return AgentGraphError(
        message,
        source=f"avui.widgets.AgentGraphModel.{operation}",
        context=context,
    )


def _terminal(state: AgentTaskState) -> bool:
    return state in {
        AgentTaskState.SUCCEEDED,
        AgentTaskState.FAILED,
        AgentTaskState.CANCELLED,
    }


class AgentGraphModel:
    """Bounded hierarchy plus validated cross-dependency DAG."""

    def __init__(self, config: AgentGraphConfig | None = None) -> None:
        if config is not None and not isinstance(config, AgentGraphConfig):
            raise _agent_graph_argument(
                "agent graph config must be AgentGraphConfig",
                "config",
                "avui.widgets.AgentGraphModel",
            )
        self._config = AgentGraphConfig() if config is None else config
        self._nodes: list[AgentGraphNode] = []
        self._index: dict[str, int] = {}
        self._tree_model = TreeModel("agent-graph.tasks", "id")
        self._dependency_edges = 0
        self._delegation_edges = 0
        self._retained_bytes = 0
        self._revision = 0
        self._rejected_nodes = 0
        self._rejected_edges = 0
        self._observers: dict[int, Callable[[], None]] = {}
        self._next_observer = 1

    @property
    def config(self) -> AgentGraphConfig:
        return self._config

    @property
    def nodes(self) -> tuple[AgentGraphNode, ...]:
        return tuple(self._nodes)

    @property
    def tree_model(self) -> TreeModel:
        return self._tree_model

    @property
    def dependency_edges(self) -> int:
        return self._dependency_edges

    @property
    def delegation_edges(self) -> int:
        return self._delegation_edges

    @property
    def retained_bytes(self) -> int:
        return self._retained_bytes

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def rejected_nodes(self) -> int:
        return self._rejected_nodes

    @property
    def rejected_edges(self) -> int:
        return self._rejected_edges

    def __len__(self) -> int:
        return len(self._nodes)

    def node(self, task_id: str) -> AgentGraphNode | None:
        owned_id, _input_bytes, _output_bytes = _bounded_safe_text(
            task_id,
            _MAX_IDENTITY_BYTES,
            label="agent graph task ID",
            parameter="task_id",
            source="avui.widgets.AgentGraphModel.node",
            one_line=True,
        )
        return self._node_for_owned_id(owned_id)

    def _node_for_owned_id(self, task_id: str) -> AgentGraphNode | None:
        offset = self._index.get(task_id)
        return None if offset is None else self._nodes[offset]

    @staticmethod
    def _legal_transition(from_state: AgentTaskState, to: AgentTaskState) -> bool:
        if from_state is to:
            return True
        if from_state is AgentTaskState.SUCCEEDED:
            return False
        if from_state in {AgentTaskState.FAILED, AgentTaskState.CANCELLED}:
            return to in {AgentTaskState.PENDING, AgentTaskState.RUNNING}
        return True

    @staticmethod
    def _node_bytes(node: AgentGraphNode) -> int:
        values = (
            node.task_id,
            node.label,
            node.delegated_by or "",
            *node.dependencies,
            node.log_link,
            node.origin,
            node.approval_id,
            node.detail,
            *(assignment.tag.text for assignment in node.tags),
        )
        return sum(len(value.encode()) for value in values) + len(node.tags)

    def _normalize(self, node: AgentGraphNode) -> AgentGraphNode:
        if not isinstance(node, AgentGraphNode):
            raise _agent_graph_argument(
                "agent graph model requires AgentGraphNode values",
                "node",
                "avui.widgets.AgentGraphModel",
            )
        if len(node.dependencies) > self._config.max_edges:
            raise _agent_graph_error(
                "agent-graph node dependencies exceed max_edges",
                "add_or_replace_node",
                context={"maximum": self._config.max_edges},
            )
        tags = tuple(
            sorted(
                set(node.tags),
                key=lambda item: (item.tag.text, item.provenance.value),
            )
        )
        for assignment in tags:
            validate_assignment(assignment.tag, assignment.provenance)
        selected = replace(
            node,
            delegated_by=node.delegated_by or None,
            tags=tags,
        )
        if self._node_bytes(selected) > self._config.max_node_bytes:
            raise _agent_graph_error(
                "agent-graph node exceeds max_node_bytes",
                "add_or_replace_node",
                context={"maximum_bytes": self._config.max_node_bytes},
            )
        return selected

    def _dependency_reaches(self, source: str, target: str) -> bool:
        stack = [source]
        visited: set[str] = set()
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            if current == target:
                return True
            selected = self._node_for_owned_id(current)
            if selected is not None:
                stack.extend(selected.dependencies)
        return False

    def _validate_links(self, node: AgentGraphNode, *, replacing: bool) -> None:
        if node.delegated_by is not None:
            if node.delegated_by == node.task_id:
                raise _agent_graph_error(
                    "agent-graph node cannot delegate itself",
                    "validate_links",
                    context={"task_id": node.task_id},
                )
            if self._node_for_owned_id(node.delegated_by) is None:
                raise _agent_graph_error(
                    "agent-graph delegation parent not found",
                    "validate_links",
                    context={
                        "task_id": node.task_id,
                        "delegated_by": node.delegated_by,
                    },
                )
        for dependency in node.dependencies:
            if dependency == node.task_id:
                raise _agent_graph_error(
                    "agent-graph node cannot depend on itself",
                    "validate_links",
                    context={"task_id": node.task_id},
                )
            if self._node_for_owned_id(dependency) is None:
                raise _agent_graph_error(
                    f"agent-graph dependency not found: {dependency}",
                    "validate_links",
                    context={"task_id": node.task_id, "dependency": dependency},
                )
            if replacing and self._dependency_reaches(dependency, node.task_id):
                raise _agent_graph_error(
                    "agent-graph dependency update would create a cycle",
                    "validate_links",
                    context={"task_id": node.task_id, "dependency": dependency},
                )

    @staticmethod
    def _tree_value(node: AgentGraphNode) -> dict[str, object]:
        label = (
            f"{agent_task_state_marker(node.state)} {node.state.value} · "
            f"{node.label}"
        )
        if node.dependencies:
            label += "  ← " + ", ".join(node.dependencies)
        return {
            "id": node.task_id,
            "label": label,
            "state": node.state.value,
            "kind": node.kind.value,
            "dependencies": list(node.dependencies),
            "origin": node.origin,
            "log_link": node.log_link,
            "tags": [assignment.tag.text for assignment in node.tags],
        }

    def _ensure_change_capacity(self, operation: str) -> None:
        _next_counter(
            self._revision,
            "agent graph model revision",
            f"avui.widgets.AgentGraphModel.{operation}",
        )

    def _reject_node(self) -> None:
        self._rejected_nodes = _saturating_counter(self._rejected_nodes)

    def _reject_edge(self) -> None:
        self._rejected_edges = _saturating_counter(self._rejected_edges)

    def _changed(self) -> None:
        self._index = {node.task_id: offset for offset, node in enumerate(self._nodes)}
        self._dependency_edges = sum(len(node.dependencies) for node in self._nodes)
        self._delegation_edges = sum(
            node.delegated_by is not None for node in self._nodes
        )
        self._retained_bytes = sum(self._node_bytes(node) for node in self._nodes)
        self._revision += 1
        for observer in tuple(self._observers.values()):
            observer()

    def add_node(self, node: AgentGraphNode) -> bool:
        if len(self._nodes) >= self._config.max_nodes:
            self._reject_node()
            raise _agent_graph_error(
                "agent-graph node bound reached",
                "add_node",
                context={"maximum": self._config.max_nodes},
            )
        try:
            selected = self._normalize(node)
        except Exception:
            self._reject_node()
            raise
        if selected.task_id in self._index:
            self._reject_node()
            raise _agent_graph_error(
                "agent-graph duplicate task_id",
                "add_node",
                context={"task_id": selected.task_id},
            )
        try:
            self._validate_links(selected, replacing=False)
        except AgentGraphError:
            self._reject_edge()
            raise
        edges = (
            self._dependency_edges
            + self._delegation_edges
            + len(selected.dependencies)
            + (selected.delegated_by is not None)
        )
        if edges > self._config.max_edges:
            self._reject_edge()
            raise _agent_graph_error(
                "agent-graph edge bound reached",
                "add_node",
                context={"maximum": self._config.max_edges},
            )
        if (
            self._retained_bytes + self._node_bytes(selected)
            > self._config.max_total_bytes
        ):
            self._reject_node()
            raise _agent_graph_error(
                "agent-graph total byte bound reached",
                "add_node",
                context={"maximum_bytes": self._config.max_total_bytes},
            )
        self._ensure_change_capacity("add_node")
        self._tree_model.add_node(
            self._tree_value(selected), selected.delegated_by
        )
        self._nodes.append(selected)
        self._changed()
        return True

    def replace_node(self, node: AgentGraphNode) -> bool:
        try:
            selected = self._normalize(node)
        except Exception:
            self._reject_node()
            raise
        offset = self._index.get(selected.task_id)
        if offset is None:
            self._reject_node()
            raise _agent_graph_error(
                "agent-graph task_id not found",
                "replace_node",
                context={"task_id": selected.task_id},
            )
        old = self._nodes[offset]
        if not self._legal_transition(old.state, selected.state):
            raise _agent_graph_error(
                "agent-graph illegal terminal state transition",
                "replace_node",
                context={
                    "task_id": selected.task_id,
                    "from_state": old.state.value,
                    "to_state": selected.state.value,
                },
            )
        if old == selected:
            return False
        try:
            self._validate_links(selected, replacing=True)
        except AgentGraphError:
            self._reject_edge()
            raise
        old_edges = len(old.dependencies) + (old.delegated_by is not None)
        new_edges = len(selected.dependencies) + (selected.delegated_by is not None)
        if (
            self._dependency_edges
            + self._delegation_edges
            - old_edges
            + new_edges
            > self._config.max_edges
        ):
            self._reject_edge()
            raise _agent_graph_error(
                "agent-graph edge bound reached",
                "replace_node",
                context={"maximum": self._config.max_edges},
            )
        if (
            self._retained_bytes
            - self._node_bytes(old)
            + self._node_bytes(selected)
            > self._config.max_total_bytes
        ):
            self._reject_node()
            raise _agent_graph_error(
                "agent-graph total byte bound reached",
                "replace_node",
                context={"maximum_bytes": self._config.max_total_bytes},
            )
        self._ensure_change_capacity("replace_node")
        if old.delegated_by != selected.delegated_by:
            self._tree_model.move_node(selected.task_id, selected.delegated_by)
        self._tree_model.update_node(selected.task_id, self._tree_value(selected))
        self._nodes[offset] = selected
        self._changed()
        return True

    def set_state(
        self, task_id: str, state: AgentTaskState, monotonic_ms: int
    ) -> bool:
        if not isinstance(state, AgentTaskState):
            raise _agent_graph_argument(
                "agent graph state must be AgentTaskState",
                "state",
                "avui.widgets.AgentGraphModel.set_state",
            )
        if type(monotonic_ms) is not int or not 0 <= monotonic_ms <= (1 << 63) - 1:
            raise _agent_graph_argument(
                "agent graph monotonic time must be a non-negative signed-64 integer",
                "monotonic_ms",
                "avui.widgets.AgentGraphModel.set_state",
                context={"minimum": 0, "maximum": (1 << 63) - 1},
            )
        selected = self.node(task_id)
        if selected is None:
            raise _agent_graph_error(
                "agent-graph task_id not found",
                "set_state",
                context={"task_id": task_id},
            )
        if not self._legal_transition(selected.state, state):
            raise _agent_graph_error(
                "agent-graph illegal terminal state transition",
                "set_state",
                context={
                    "task_id": selected.task_id,
                    "from_state": selected.state.value,
                    "to_state": state.value,
                },
            )
        started = selected.started_ms
        finished = selected.finished_ms
        if state is AgentTaskState.PENDING:
            started = None
            finished = None
        elif state is AgentTaskState.RUNNING:
            if started is None or _terminal(selected.state):
                started = monotonic_ms
            finished = None
        elif _terminal(state):
            if started is None:
                started = monotonic_ms
            finished = monotonic_ms
        return self.replace_node(
            replace(selected, state=state, started_ms=started, finished_ms=finished)
        )

    def remove_node(self, task_id: str) -> int:
        selected = self.node(task_id)
        if selected is None:
            return 0
        self._ensure_change_capacity("remove_node")
        doomed: set[str] = set()
        stack = [selected.task_id]
        while stack:
            current = stack.pop()
            if current in doomed:
                continue
            doomed.add(current)
            stack.extend(
                child
                for child in self._tree_model.children_of(current)
                if isinstance(child, str)
            )
        self._tree_model.remove_node(selected.task_id)
        self._nodes = [
            replace(
                node,
                dependencies=tuple(
                    dependency
                    for dependency in node.dependencies
                    if dependency not in doomed
                ),
            )
            for node in self._nodes
            if node.task_id not in doomed
        ]
        for node in self._nodes:
            self._tree_model.update_node(node.task_id, self._tree_value(node))
        self._changed()
        return len(doomed)

    def clear(self) -> None:
        if not self._nodes:
            return
        self._ensure_change_capacity("clear")
        for root in self._tree_model.roots:
            self._tree_model.remove_node(root)
        self._nodes.clear()
        self._changed()

    @staticmethod
    def duration_ms(node: AgentGraphNode, now_ms: int) -> int:
        source = "avui.widgets.AgentGraphModel.duration_ms"
        if not isinstance(node, AgentGraphNode):
            raise _agent_graph_argument(
                "agent graph duration requires AgentGraphNode",
                "node",
                source,
            )
        if type(now_ms) is not int or not 0 <= now_ms <= (1 << 63) - 1:
            raise _agent_graph_argument(
                "agent graph duration time must be a non-negative signed-64 integer",
                "now_ms",
                source,
                context={"minimum": 0, "maximum": (1 << 63) - 1},
            )
        if node.started_ms is None:
            return 0
        end = node.finished_ms if node.finished_ms is not None else now_ms
        return max(0, end - node.started_ms)

    def add_observer(self, observer: Callable[[], None]) -> int:
        if not callable(observer):
            raise _agent_graph_argument(
                "agent graph observer must be callable",
                "observer",
                "avui.widgets.AgentGraphModel.add_observer",
            )
        if len(self._observers) >= _MAX_MODEL_OBSERVERS:
            raise LifecycleError(
                "agent graph observer capacity is exhausted",
                code="runtime.agent_graph_observer_capacity",
                source="avui.widgets.AgentGraphModel.add_observer",
                context={"maximum": _MAX_MODEL_OBSERVERS},
                remediation="Remove an existing observer before adding another.",
            )
        identifier = self._next_observer
        self._next_observer = _next_counter(
            self._next_observer,
            "agent graph observer ID",
            "avui.widgets.AgentGraphModel.add_observer",
        )
        self._observers[identifier] = observer
        return identifier

    def remove_observer(self, identifier: int) -> bool:
        if type(identifier) is not int or not 0 <= identifier <= _MAX_UNSIGNED_64:
            raise _agent_graph_argument(
                "agent graph observer ID must be an unsigned 64-bit integer",
                "identifier",
                "avui.widgets.AgentGraphModel.remove_observer",
                context={"minimum": 0, "maximum": _MAX_UNSIGNED_64},
            )
        return self._observers.pop(identifier, None) is not None

    def inspect(self) -> dict[str, object]:
        states = {state.value: 0 for state in AgentTaskState}
        nodes: list[dict[str, object]] = []
        for node in self._nodes:
            states[node.state.value] += 1
            nodes.append(
                {
                    "task_id": node.task_id,
                    "label": node.label,
                    "kind": node.kind.value,
                    "state": node.state.value,
                    "delegated_by": node.delegated_by,
                    "dependencies": list(node.dependencies),
                    "log_link": node.log_link,
                    "origin": node.origin,
                    "approval_id": node.approval_id,
                    "tags": [
                        {
                            "tag": assignment.tag.text,
                            "provenance": assignment.provenance.value,
                        }
                        for assignment in node.tags
                    ],
                }
            )
        return {
            "node_count": len(self._nodes),
            "dependency_edges": self._dependency_edges,
            "delegation_edges": self._delegation_edges,
            "retained_bytes": self._retained_bytes,
            "revision": self._revision,
            "rejected_nodes": self._rejected_nodes,
            "rejected_edges": self._rejected_edges,
            "observer_count": len(self._observers),
            "states": states,
            "nodes": nodes,
            "bounds": {
                "max_nodes": self._config.max_nodes,
                "max_edges": self._config.max_edges,
                "max_node_bytes": self._config.max_node_bytes,
                "max_total_bytes": self._config.max_total_bytes,
                "max_identity_bytes": _MAX_IDENTITY_BYTES,
                "max_tags_per_node": _MAX_TAGS_PER_NODE,
                "max_observers": _MAX_MODEL_OBSERVERS,
                "detail_max_lines": _DETAIL_BUFFER_MAX_LINES,
                "detail_min_line_bytes": _DETAIL_BUFFER_MIN_LINE_BYTES,
            },
        }


class AgentTaskActionService(ABC):
    @abstractmethod
    def can_cancel(self, node: AgentGraphNode, context: CommandContext) -> bool: ...

    @abstractmethod
    def can_retry(self, node: AgentGraphNode, context: CommandContext) -> bool: ...

    @abstractmethod
    def can_open_log(self, node: AgentGraphNode, context: CommandContext) -> bool: ...

    @abstractmethod
    def can_raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> bool: ...

    @abstractmethod
    def cancel(self, node: AgentGraphNode, context: CommandContext) -> CommandResult: ...

    @abstractmethod
    def retry(self, node: AgentGraphNode, context: CommandContext) -> CommandResult: ...

    @abstractmethod
    def open_log(self, node: AgentGraphNode, context: CommandContext) -> CommandResult: ...

    @abstractmethod
    def raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> CommandResult: ...


class _GraphTreePane(TreeView):
    def on_mount(self) -> None:
        return None

    def on_unmount(self) -> None:
        return None


class _AgentTaskTarget(Widget):
    def __init__(self, config: WidgetConfig, node: AgentGraphNode) -> None:
        super().__init__(config)
        self._task_id = node.task_id
        self._state = node.state
        self._managed: tuple[TagAssignment, ...] = ()
        self.set_visibility(Visibility.COLLAPSED)
        self.sync(node)

    @property
    def task_id(self) -> str:
        return self._task_id

    def sync(self, node: AgentGraphNode) -> None:
        desired = tuple(
            sorted(
                set(
                    node.tags
                    + (
                        TagAssignment(
                            Tag.parse(f"task-state:{node.state.value}"),
                            Provenance.CODE,
                        ),
                        TagAssignment(
                            Tag.parse(f"task-kind:{node.kind.value}"),
                            Provenance.CODE,
                        ),
                    )
                ),
                key=lambda item: (item.tag.text, item.provenance.value),
            )
        )
        for old in self._managed:
            if old not in desired:
                self.unassign_tag(old.tag, old.provenance)
        for assignment in desired:
            if assignment not in self._managed:
                self.assign_tag(assignment.tag, assignment.provenance)
        self._managed = desired
        self._state = node.state

    def on_measure(self, _context: LayoutContext, _available: Size) -> Size:
        return Size(0, 0)

    def on_arrange(self, _context: LayoutContext, _content: Rect) -> None:
        return None

    def inspect(self) -> dict[str, Any]:
        result = super().inspect()
        result.update(
            {
                "logical_task_id": self._task_id,
                "task_state": self._state.value,
                "render_target": False,
            }
        )
        return result


def _graph_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _agent_graph_argument(
            "AgentGraph requires a WidgetConfig",
            "config",
            "avui.widgets.AgentGraph",
        )
    return replace(
        config,
        type_name="AgentGraph" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "agent-graph",
        focusable=True,
    )


class AgentGraph(DataWidget):
    def __init__(
        self,
        config: WidgetConfig,
        model: AgentGraphModel | None = None,
        *,
        model_config: AgentGraphConfig | None = None,
    ) -> None:
        if model is not None and model_config is not None:
            raise _agent_graph_argument(
                "agent graph model and model_config are mutually exclusive",
                "model_config",
                "avui.widgets.AgentGraph",
            )
        if model is not None and not isinstance(model, AgentGraphModel):
            raise _agent_graph_argument(
                "agent graph model must be AgentGraphModel",
                "model",
                "avui.widgets.AgentGraph",
            )
        super().__init__(_graph_config(config))
        self._owned_model = model is None
        self.model = AgentGraphModel(model_config) if model is None else model
        self.detail_buffer = TextBuffer(
            TextBufferConfig(
                max_lines=_DETAIL_BUFFER_MAX_LINES,
                max_line_bytes=max(
                    _DETAIL_BUFFER_MIN_LINE_BYTES,
                    self.model.config.max_node_bytes,
                ),
            )
        )
        self.tree_view = cast(
            _GraphTreePane,
            self.add_child(
                _GraphTreePane(
                    WidgetConfig(
                        id=f"{self.identifier}.tree",
                        type_name="TreeView",
                        style_role="agent-graph-tree",
                        focusable=False,
                    ),
                    self.model.tree_model,
                )
            ),
        )
        self.detail_view = cast(
            TextView,
            self.add_child(
                TextView(
                    WidgetConfig(
                        id=f"{self.identifier}.detail",
                        type_name="TextView",
                        style_role="agent-graph-detail",
                        focusable=False,
                    ),
                    self.detail_buffer,
                )
            ),
        )
        self.declare_interaction_dimension(
            "detail", ("inactive", "focused"), "inactive"
        )
        self._next_target_id = 1
        self._task_targets: dict[str, _AgentTaskTarget] = {}
        self._target_tasks: dict[int, tuple[_AgentTaskTarget, str]] = {}
        self._detail_focused = False
        self._scheduler: Scheduler | None = None
        self._duration_timer: int | None = None
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._focus: FocusManager | None = None
        self._actions: AgentTaskActionService | None = None
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []
        owner = weakref.ref(self)

        def changed() -> None:
            selected = owner()
            if selected is not None:
                selected._model_changed()

        self._model_observer = self.model.add_observer(changed)
        self._model_finalizer = weakref.finalize(
            self, self.model.remove_observer, self._model_observer
        )
        self._reconcile_targets()
        self._model_changed()

    @property
    def owns_model(self) -> bool:
        return self._owned_model

    @property
    def detail_focused(self) -> bool:
        return self._detail_focused

    @property
    def selected_node(self) -> AgentGraphNode | None:
        key = self.tree_view.cursor_key
        return self.model.node(key) if isinstance(key, str) else None

    @property
    def selected_task_ids(self) -> tuple[str, ...]:
        return tuple(
            key
            for key in self.tree_view.selection.keys
            if isinstance(key, str) and self.model.node(key) is not None
        )

    def task_target(self, task_id: str) -> Widget | None:
        owned_id, _input_bytes, _output_bytes = _bounded_safe_text(
            task_id,
            _MAX_IDENTITY_BYTES,
            label="agent graph task ID",
            parameter="task_id",
            source="avui.widgets.AgentGraph.task_target",
            one_line=True,
        )
        return self._task_targets.get(owned_id)

    def _reconcile_targets(self) -> None:
        retained = {node.task_id for node in self.model.nodes}
        for node in self.model.nodes:
            target = self._task_targets.get(node.task_id)
            if target is not None:
                target.sync(node)
                continue
            next_target_id = _next_counter(
                self._next_target_id,
                "agent graph logical target ID",
                "avui.widgets.AgentGraph._reconcile_targets",
            )
            target = _AgentTaskTarget(
                WidgetConfig(
                    id=f"{self.identifier}.target.{self._next_target_id}",
                    type_name="AgentTaskTarget",
                    style_role="agent-task-target",
                    focusable=False,
                ),
                node,
            )
            if self.tree is None:
                self.add_child(target)
            else:
                self.tree.mount(self, target)
            self._next_target_id = next_target_id
            self._task_targets[node.task_id] = target
            self._target_tasks[id(target)] = (target, node.task_id)
        for task_id, target in tuple(self._task_targets.items()):
            if task_id in retained:
                continue
            self._target_tasks.pop(id(target), None)
            if self.tree is not None:
                self.tree._retire_framework_owned(target.identifier)
            del self._task_targets[task_id]

    def _model_changed(self) -> None:
        self._reconcile_targets()
        if len(self.model) == 0:
            self.set_presentation_state(PresentationState.EMPTY, "No agents or tasks")
        elif self.presentation_state is PresentationState.EMPTY:
            self.set_presentation_state(PresentationState.NORMAL)
        self._rebuild_detail()
        self.mark_invalidated(InvalidationClass.PAINT)

    def _rebuild_detail(self) -> None:
        node = self.selected_node
        if node is None:
            self.detail_view.set_text("No task selected")
            return
        now = (
            self._scheduler.now_ms
            if self._scheduler is not None
            else node.started_ms or 0
        )
        tags = ", ".join(item.tag.text for item in node.tags) or "(none)"
        dependencies = ", ".join(node.dependencies) or "(none)"
        text = (
            f"{node.label}\n"
            f"State: {agent_task_state_marker(node.state)} {node.state.value}\n"
            f"Kind: {node.kind.value}\n"
            f"Duration: {self.model.duration_ms(node, now)} ms\n"
            f"Origin: {node.origin or '(empty)'}\n"
            f"Delegated by: {node.delegated_by or '(root)'}\n"
            f"Dependencies: {dependencies}\n"
            f"Log: {node.log_link or '(empty)'}\n"
            f"Approval: {node.approval_id or '(none)'}\n"
            f"Tags: {tags}"
        )
        if node.detail:
            text += "\n\n" + node.detail
        self.detail_view.set_text(text)

    def focus_detail(self) -> bool:
        self._rebuild_detail()
        self.detail_view.set_focusable(True)
        if self._focus is not None and not self._focus.request_focus(
            self.detail_view, "agent-graph-detail"
        ):
            self.detail_view.set_focusable(False)
            return False
        self._detail_focused = True
        self.set_interaction("detail", "focused")
        return True

    def focus_graph(self) -> bool:
        if self._focus is not None and not self._focus.request_focus(
            self, "agent-graph-return"
        ):
            return False
        self.detail_view.set_focusable(False)
        self._detail_focused = False
        self.set_interaction("detail", "inactive")
        return True

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "tree",
            "detail",
            "pending",
            "running",
            "waiting-approval",
            "succeeded",
            "failed",
            "cancelled",
            "dependency",
            "delegation",
            "log-link",
        )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, _context: LayoutContext, content: Rect) -> None:
        if content.size.width >= 60:
            detail_width = max(20, content.size.width // 3)
            tree_width = content.size.width - detail_width
            self.tree_view.arrange(
                Rect(content.origin, Size(tree_width, content.size.height))
            )
            self.detail_view.arrange(
                Rect(
                    Point(content.origin.x + tree_width, content.origin.y),
                    Size(detail_width, content.size.height),
                )
            )
        else:
            detail_height = (
                max(1, content.size.height // 3) if content.size.height > 3 else 0
            )
            tree_height = content.size.height - detail_height
            self.tree_view.arrange(
                Rect(content.origin, Size(content.size.width, tree_height))
            )
            self.detail_view.arrange(
                Rect(
                    Point(content.origin.x, content.origin.y + tree_height),
                    Size(content.size.width, detail_height),
                )
            )

    def paint_content(self, _painter: Painter) -> None:
        return None

    def paint_children(self, painter: Painter) -> None:
        if self.presentation_state is PresentationState.NORMAL:
            self.tree_view.paint(painter)
            self.detail_view.paint(painter)

    def _target_from_context(self, context: CommandContext) -> AgentGraphNode | None:
        entry = self._target_tasks.get(id(context.target))
        if entry is None or entry[0] is not context.target:
            return None
        return self.model.node(entry[1])

    def _command_targets(self, context: CommandContext) -> tuple[AgentGraphNode, ...]:
        direct = self._target_from_context(context)
        if direct is not None:
            return (direct,)
        if isinstance(context.args, dict) and "task_ids" in context.args:
            values = context.args["task_ids"]
            if not isinstance(values, list) or len(values) > self.model.config.max_nodes:
                return ()
            output: list[AgentGraphNode] = []
            seen: set[str] = set()
            for value in values:
                if type(value) is not str:
                    continue
                try:
                    owned_id, _input_bytes, _output_bytes = _bounded_safe_text(
                        value,
                        _MAX_IDENTITY_BYTES,
                        label="agent graph command task ID",
                        parameter="task_ids",
                        source="avui.widgets.AgentGraph._command_targets",
                        one_line=True,
                    )
                except ArgumentError:
                    return ()
                if owned_id in seen:
                    continue
                seen.add(owned_id)
                node = self.model.node(owned_id)
                if node is not None:
                    output.append(node)
            return tuple(output)
        selected = tuple(
            node
            for task_id in self.selected_task_ids
            if (node := self.model.node(task_id)) is not None
        )
        if selected:
            return selected
        node = self.selected_node
        return () if node is None else (node,)

    def _action_enabled(self, action: str, context: CommandContext) -> bool:
        for node in self._command_targets(context):
            if (
                action == "cancel"
                and node.state
                in {
                    AgentTaskState.PENDING,
                    AgentTaskState.RUNNING,
                    AgentTaskState.WAITING_APPROVAL,
                }
                and self._actions is not None
                and self._actions.can_cancel(node, context)
            ):
                return True
            if (
                action == "retry"
                and node.state in {AgentTaskState.FAILED, AgentTaskState.CANCELLED}
                and self._actions is not None
                and self._actions.can_retry(node, context)
            ):
                return True
            if (
                action == "approval"
                and node.state is AgentTaskState.WAITING_APPROVAL
                and bool(node.approval_id)
                and self._actions is not None
                and self._actions.can_raise_approval(node, context)
            ):
                return True
            if action == "log" and bool(node.log_link):
                return True
        return False

    def _act(self, action: str, context: CommandContext) -> CommandResult:
        targets = self._command_targets(context)
        if not targets:
            return CommandResult.failed(f"agent-graph.{action}: no task selected")
        direct = self._target_from_context(context) is not None
        records: list[dict[str, object]] = []
        applied = skipped = failed = 0
        for node in targets:
            enabled = False
            result = CommandResult.failed("action unavailable")
            if action == "log":
                enabled = bool(node.log_link)
                if enabled:
                    self.focus_detail()
                    if self._actions is not None and self._actions.can_open_log(
                        node, context
                    ):
                        result = self._actions.open_log(node, context)
                    else:
                        result = CommandResult.completed(
                            {"detail": True, "log_link": node.log_link}
                        )
            elif action == "cancel":
                enabled = (
                    node.state
                    in {
                        AgentTaskState.PENDING,
                        AgentTaskState.RUNNING,
                        AgentTaskState.WAITING_APPROVAL,
                    }
                    and self._actions is not None
                    and self._actions.can_cancel(node, context)
                )
                if enabled:
                    assert self._actions is not None
                    result = self._actions.cancel(node, context)
            elif action == "retry":
                enabled = (
                    node.state in {AgentTaskState.FAILED, AgentTaskState.CANCELLED}
                    and self._actions is not None
                    and self._actions.can_retry(node, context)
                )
                if enabled:
                    assert self._actions is not None
                    result = self._actions.retry(node, context)
            elif action == "approval":
                enabled = (
                    node.state is AgentTaskState.WAITING_APPROVAL
                    and bool(node.approval_id)
                    and self._actions is not None
                    and self._actions.can_raise_approval(node, context)
                )
                if enabled:
                    assert self._actions is not None
                    result = self._actions.raise_approval(node, context)
            if not enabled:
                skipped += 1
                records.append(
                    {
                        "task_id": node.task_id,
                        "status": "skipped",
                        "message": "state, capability, or approval unavailable",
                    }
                )
                continue
            if direct:
                return result
            if result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}:
                applied += 1
                records.append(
                    {
                        "task_id": node.task_id,
                        "status": "applied",
                        "message": "pending"
                        if result.status is CommandStatus.PENDING
                        else "completed",
                    }
                )
            elif result.status is CommandStatus.DISABLED:
                skipped += 1
                records.append(
                    {
                        "task_id": node.task_id,
                        "status": "skipped",
                        "message": result.error,
                    }
                )
            else:
                failed += 1
                records.append(
                    {
                        "task_id": node.task_id,
                        "status": "failed",
                        "message": result.error,
                    }
                )
        return CommandResult.completed(
            {
                "requested": len(targets),
                "applied": applied,
                "skipped": skipped,
                "failed": failed,
                "records": records,
            }
        )

    def _register_commands(self) -> None:
        commands = self._commands
        if commands is None:
            return
        targets = (ArgField("task_ids", ArgKind.ARRAY),)
        definitions = (
            ("task.cancel", "Cancel selected task", targets),
            ("task.retry", "Retry selected task", targets),
            ("task.log.open", "Open selected task log", targets),
            ("task.approval.open", "Open selected task approval", targets),
            (
                "task.cursor.move",
                "Move task cursor",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "task.cursor.page",
                "Move task cursor by page",
                (ArgField("pages", ArgKind.INTEGER, required=True),),
            ),
            ("task.cursor.parent", "Move to delegating task", ()),
            ("task.cursor.child", "Move to delegated task", ()),
            ("task.branch.toggle", "Toggle task delegation branch", ()),
            ("task.selection.toggle", "Toggle task selection", ()),
            ("task.selection.clear", "Clear task selection", ()),
            ("task.detail.open", "Focus task detail", ()),
            ("task.detail.close", "Return focus to task graph", ()),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)
        owner = weakref.ref(self)

        def owns(selected: AgentGraph, context: CommandContext) -> bool:
            return (
                context.target in {selected, selected.tree_view, selected.detail_view}
                or selected._target_from_context(context) is not None
            )

        def add(
            command_id: str,
            handler: Callable[[AgentGraph, CommandContext], CommandResult],
            enabled: Callable[[AgentGraph, CommandContext], bool] | None = None,
        ) -> None:
            def can_run(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and owns(selected, context) and (
                    enabled is None or enabled(selected, context)
                )

            def run(context: CommandContext) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("agent graph destroyed")
                    if selected is None
                    else handler(selected, context)
                )

            self._command_handlers.append(
                commands.add_handler(
                    command_id, HandlerTier.WIDGET_LOCAL, "", can_run, run
                )
            )

        for action, command_id in (
            ("cancel", "task.cancel"),
            ("retry", "task.retry"),
            ("log", "task.log.open"),
            ("approval", "task.approval.open"),
        ):
            def action_handler(
                selected: AgentGraph,
                context: CommandContext,
                selected_action: str = action,
            ) -> CommandResult:
                return selected._act(selected_action, context)

            def action_enabled(
                selected: AgentGraph,
                context: CommandContext,
                selected_action: str = action,
            ) -> bool:
                return selected._action_enabled(selected_action, context)

            add(
                command_id,
                action_handler,
                action_enabled,
            )
        add(
            "task.cursor.move",
            lambda selected, context: selected._move_cursor(
                int(context.args.get("delta", 0))
            ),
        )
        add(
            "task.cursor.page",
            lambda selected, context: selected._move_cursor_page(
                int(context.args.get("pages", 0))
            ),
        )
        add("task.cursor.parent", lambda selected, _ctx: selected._move_parent())
        add("task.cursor.child", lambda selected, _ctx: selected._move_child())
        add("task.branch.toggle", lambda selected, _ctx: selected._toggle_branch())
        add(
            "task.selection.toggle",
            lambda selected, _ctx: selected._toggle_selection(),
        )
        add(
            "task.selection.clear", lambda selected, _ctx: selected._clear_selection()
        )
        add(
            "task.detail.open",
            lambda selected, _ctx: CommandResult.completed()
            if selected.focus_detail()
            else CommandResult.failed("agent-graph: detail focus rejected"),
        )
        add(
            "task.detail.close",
            lambda selected, _ctx: CommandResult.completed()
            if selected.focus_graph()
            else CommandResult.failed("agent-graph: graph focus rejected"),
        )

    def _move_cursor(self, delta: int) -> CommandResult:
        self.tree_view.move_cursor(delta)
        self._rebuild_detail()
        return CommandResult.completed()

    def _move_cursor_page(self, pages: int) -> CommandResult:
        self.tree_view.move_cursor_page(pages)
        self._rebuild_detail()
        return CommandResult.completed()

    def _move_parent(self) -> CommandResult:
        self.tree_view.move_cursor_parent()
        self._rebuild_detail()
        return CommandResult.completed()

    def _move_child(self) -> CommandResult:
        self.tree_view.move_cursor_child()
        self._rebuild_detail()
        return CommandResult.completed()

    def _toggle_branch(self) -> CommandResult:
        self.tree_view.toggle_cursor()
        self._rebuild_detail()
        return CommandResult.completed()

    def _toggle_selection(self) -> CommandResult:
        self.tree_view.toggle_selection()
        return CommandResult.completed({"selected": list(self.selected_task_ids)})

    def _clear_selection(self) -> CommandResult:
        self.tree_view.clear_selection()
        return CommandResult.completed()

    def _register_input_handlers(self) -> None:
        router = self._router
        if router is None:
            return
        owner = weakref.ref(self)

        def graph_key(context: EventContext) -> None:
            selected = owner()
            if selected is None or selected.detail_focused or context.handled:
                return
            event = context.event
            payload = event.payload
            if not isinstance(payload, dict):
                return
            if event.type == "input.text":
                # Terminals deliver printable shortcuts as individual graphemes.
                key = payload.get("text")
                if key == " ":
                    key = "Space"
                elif key not in ("c", "r", "a", "l"):
                    return
            else:
                key = payload.get("key", "")
            command: tuple[str, dict[str, int] | None] | None = None
            if key == "Up":
                command = ("task.cursor.move", {"delta": -1})
            elif key == "Down":
                command = ("task.cursor.move", {"delta": 1})
            elif key == "PageUp":
                command = ("task.cursor.page", {"pages": -1})
            elif key == "PageDown":
                command = ("task.cursor.page", {"pages": 1})
            elif key == "Left":
                command = ("task.cursor.parent", None)
            elif key == "Right":
                command = ("task.cursor.child", None)
            elif key == "Enter":
                command = ("task.detail.open", None)
            elif key == "Space":
                command = ("task.selection.toggle", None)
            elif key == "c":
                command = ("task.cancel", {})
            elif key == "r":
                command = ("task.retry", {})
            elif key == "a":
                command = ("task.approval.open", {})
            elif key == "l":
                command = ("task.log.open", {})
            if command is not None:
                context.dispatch_command(*command)
                context.mark_handled()

        def detail_key(context: EventContext) -> None:
            payload = context.event.payload
            if isinstance(payload, dict) and payload.get("key") == "Esc":
                context.dispatch_command("task.detail.close")
                context.mark_handled()

        self._router_handlers.append(
            router.add_handler(self, "input.key.pressed", graph_key)
        )
        self._router_handlers.append(
            router.add_handler(self, "input.text", graph_key)
        )
        self._router_handlers.append(
            router.add_handler(self.detail_view, "input.key.pressed", detail_key)
        )

    def on_mount(self) -> None:
        if self.tree is None:
            return
        self._scheduler = self.tree.scheduler
        self._commands = self.tree.command_registry
        self._router = self.tree.router
        self._focus = self.tree.focus_manager
        self._actions = self.tree.agent_task_action_service
        self._register_commands()
        self._register_input_handlers()
        if self._scheduler is not None:
            owner = weakref.ref(self)

            def tick() -> None:
                selected = owner()
                if selected is not None and any(
                    node.state is AgentTaskState.RUNNING
                    for node in selected.model.nodes
                ):
                    selected._rebuild_detail()

            self._duration_timer = self._scheduler.call_every(250, tick)
        self._reconcile_targets()
        self._rebuild_detail()

    def _detach_runtime_services(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        duration_timer, self._duration_timer = self._duration_timer, None
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        owned_runtime = (
            scheduler is not None
            or duration_timer is not None
            or commands is not None
            or router is not None
            or self._focus is not None
            or self._actions is not None
            or bool(command_handlers)
            or bool(router_handlers)
            or self._detail_focused
            or self.detail_view.focusable
        )
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._focus = None
        self._actions = None
        self._detail_focused = False
        self._task_targets.clear()
        self._target_tasks.clear()
        errors: list[BaseException] = []
        if scheduler is not None and duration_timer is not None:
            try:
                scheduler.cancel(duration_timer)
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
        if owned_runtime:
            try:
                self.detail_view.set_focusable(False)
            except BaseException as error:
                errors.append(error)
            try:
                self.set_interaction("detail", "inactive")
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent graph runtime detach failed", errors)

    def _detach_model_observer(self) -> None:
        finalizer = self._model_finalizer
        self._model_observer = 0
        if finalizer.alive:
            finalizer()

    def on_unmount(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            self._detach_model_observer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent graph unmount failed", errors)

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            self._detach_model_observer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent graph disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        result = super().inspect()
        result.update(
            {
                "model": self.model.inspect(),
                "selected_task": self.selected_node.task_id
                if self.selected_node is not None
                else None,
                "selected_tasks": list(self.selected_task_ids),
                "detail_focused": self._detail_focused,
                "actions_available": self._actions is not None,
                "logical_targets": len(self._task_targets),
                "tag_selection_interop": True,
                "accessibility": {
                    "role": "tree",
                    "label": "Agent and task dependency graph",
                    "node_count": len(self.model),
                    "selected_count": self.tree_view.selection.size,
                    "detail_role": "document",
                },
            }
        )
        return result

__all__ = [
    "AgentGraph",
    "AgentGraphConfig",
    "AgentGraphError",
    "AgentGraphModel",
    "AgentGraphNode",
    "AgentGraphNodeKind",
    "AgentTaskActionService",
    "AgentTaskState",
    "agent_task_state_marker",
]
