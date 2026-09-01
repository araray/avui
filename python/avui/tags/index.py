"""Incrementally maintained document-order tag index (AVUI-TAG-013...015)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from avui.runtime.queue import Lane, Message, PostResult, RuntimeQueue

from .model import Provenance, Tag, TagAssignment
from .predicate import AtomKind, Expr, ExprKind, Matcher, TaggableNode, TypeRegistry
from .predicate import describe as describe_predicate


@dataclass(frozen=True, slots=True)
class QueryPlan:
    driving_term: str = ""
    term_candidates: tuple[tuple[str, int], ...] = ()
    residual_filters: tuple[str, ...] = ()
    generation: int = 0
    tree_scan_fallback: bool = False
    result_count: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "driving_term": self.driving_term or None,
            "generation": self.generation,
            "residual_filters": list(self.residual_filters),
            "result_count": self.result_count,
            "term_candidates": [
                {"term": term, "candidates": count}
                for term, count in self.term_candidates
            ],
            "tree_scan_fallback": self.tree_scan_fallback,
        }


@dataclass(frozen=True, slots=True)
class QueryResult:
    nodes: tuple[TaggableNode, ...]
    plan: QueryPlan

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(node.identifier for node in self.nodes)


@dataclass(frozen=True, slots=True)
class _Planned:
    candidates: tuple[TaggableNode, ...]
    term: str


def _identity_contains(nodes: list[TaggableNode], target: TaggableNode) -> bool:
    return any(node is target for node in nodes)


def _identity_remove(nodes: list[TaggableNode], target: TaggableNode) -> None:
    nodes[:] = [node for node in nodes if node is not target]


def _unique_nodes(nodes: list[TaggableNode]) -> tuple[TaggableNode, ...]:
    seen: set[int] = set()
    output: list[TaggableNode] = []
    for node in nodes:
        key = id(node)
        if key in seen:
            continue
        seen.add(key)
        output.append(node)
    return tuple(output)


class TagIndex:
    """Live indexes plus bounded query planning over mounted forests."""

    def __init__(self) -> None:
        self.types = TypeRegistry()
        self._roots: list[TaggableNode] = []
        self._by_node: dict[int, tuple[TaggableNode, list[TagAssignment]]] = {}
        self._by_tag: dict[str, list[TaggableNode]] = {}
        self._namespace_members: dict[str, list[str]] = {}
        self._by_id: dict[str, TaggableNode] = {}
        self._by_type: dict[str, list[TaggableNode]] = {}
        self._generation = 0
        self._order_dirty = True
        self._document_order: tuple[TaggableNode, ...] = ()
        self._rank: dict[int, int] = {}

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def mounted_count(self) -> int:
        return len(self._by_node)

    def is_mounted(self, node: TaggableNode) -> bool:
        entry = self._by_node.get(id(node))
        return entry is not None and entry[0] is node

    def find(self, identifier: str) -> TaggableNode | None:
        if not isinstance(identifier, str):
            raise TypeError("widget identifier must be a string")
        return self._by_id.get(identifier)

    def assignments(self, node: TaggableNode) -> tuple[TagAssignment, ...] | None:
        entry = self._by_node.get(id(node))
        if entry is None or entry[0] is not node:
            return None
        return tuple(entry[1])

    def tag_cardinality(self, normalized_tag: str) -> int:
        if not isinstance(normalized_tag, str):
            raise TypeError("normalized tag must be a string")
        return len(self._by_tag.get(normalized_tag, ()))

    @property
    def tag_names(self) -> tuple[str, ...]:
        """Return every live normalized tag in deterministic order."""

        return tuple(sorted(self._by_tag))

    def tag_members(self, normalized_tag: str) -> tuple[TaggableNode, ...]:
        """Return the live holders of one normalized tag in document order."""

        if not isinstance(normalized_tag, str):
            raise TypeError("normalized tag must be a string")
        self._ensure_order()
        return tuple(
            sorted(
                self._by_tag.get(normalized_tag, ()),
                key=lambda node: self._rank[id(node)],
            )
        )

    def _index_tag(self, node: TaggableNode, tag: Tag) -> None:
        holders = self._by_tag.setdefault(tag.text, [])
        if _identity_contains(holders, node):
            return
        holders.append(node)
        if tag.bare:
            return
        members = self._namespace_members.setdefault(tag.namespace, [])
        if tag.text not in members:
            members.append(tag.text)

    def _unindex_tag(self, node: TaggableNode, tag: Tag) -> None:
        holders = self._by_tag.get(tag.text)
        if holders is None:
            return
        _identity_remove(holders, node)
        if holders:
            return
        del self._by_tag[tag.text]
        if tag.bare:
            return
        members = self._namespace_members.get(tag.namespace)
        if members is None:
            return
        members[:] = [member for member in members if member != tag.text]
        if not members:
            del self._namespace_members[tag.namespace]

    def _register_node(self, node: TaggableNode) -> None:
        assignments = list(node.tag_assignments)
        self._by_node[id(node)] = (node, assignments)
        self._by_id[node.identifier] = node
        type_members = self._by_type.setdefault(node.type_name, [])
        if not _identity_contains(type_members, node):
            type_members.append(node)
        for assignment in assignments:
            self._index_tag(node, assignment.tag)
        for child in node.children:
            self._register_node(child)

    def _unregister_node(self, node: TaggableNode) -> None:
        entry = self._by_node.get(id(node))
        if entry is None or entry[0] is not node:
            return
        distinct = {assignment.tag for assignment in entry[1]}
        for tag in distinct:
            self._unindex_tag(node, tag)
        del self._by_node[id(node)]
        if self._by_id.get(node.identifier) is node:
            del self._by_id[node.identifier]
        type_members = self._by_type.get(node.type_name)
        if type_members is not None:
            _identity_remove(type_members, node)
            if not type_members:
                del self._by_type[node.type_name]
        for child in node.children:
            self._unregister_node(child)

    def notify_mounted(self, root: TaggableNode) -> None:
        if self.is_mounted(root):
            return
        if root.parent is None and not _identity_contains(self._roots, root):
            self._roots.append(root)
        self._register_node(root)
        self._order_dirty = True
        self._generation += 1

    def notify_unmounted(self, root: TaggableNode) -> None:
        if not self.is_mounted(root):
            return
        if root.parent is None:
            _identity_remove(self._roots, root)
        self._unregister_node(root)
        self._order_dirty = True
        self._generation += 1

    def notify_tag_added(
        self,
        node: TaggableNode,
        tag: Tag,
        provenance: Provenance,
    ) -> None:
        if not isinstance(tag, Tag) or not isinstance(provenance, Provenance):
            raise TypeError("tag notification requires Tag and Provenance values")
        entry = self._by_node.get(id(node))
        if entry is None or entry[0] is not node:
            return
        entry[1].append(TagAssignment(tag, provenance))
        self._index_tag(node, tag)
        self._generation += 1

    def notify_tag_removed(
        self,
        node: TaggableNode,
        tag: Tag,
        provenance: Provenance,
    ) -> None:
        if not isinstance(tag, Tag) or not isinstance(provenance, Provenance):
            raise TypeError("tag notification requires Tag and Provenance values")
        entry = self._by_node.get(id(node))
        if entry is None or entry[0] is not node:
            return
        assignment = TagAssignment(tag, provenance)
        try:
            entry[1].remove(assignment)
        except ValueError:
            return
        if not any(item.tag == tag for item in entry[1]):
            self._unindex_tag(node, tag)
        self._generation += 1

    def _post(self, queue: RuntimeQueue, callback: Callable[[], None]) -> PostResult:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("tag index post requires a RuntimeQueue")
        if not callable(callback):
            raise TypeError("tag index callback must be callable")
        return queue.post(Message(Lane.INTERNAL, callback))

    def post_mounted(self, queue: RuntimeQueue, root: TaggableNode) -> PostResult:
        return self._post(queue, lambda: self.notify_mounted(root))

    def post_unmounted(self, queue: RuntimeQueue, root: TaggableNode) -> PostResult:
        return self._post(queue, lambda: self.notify_unmounted(root))

    def post_tag_added(
        self,
        queue: RuntimeQueue,
        node: TaggableNode,
        tag: Tag,
        provenance: Provenance,
    ) -> PostResult:
        return self._post(
            queue,
            lambda: self.notify_tag_added(node, tag, provenance),
        )

    def post_tag_removed(
        self,
        queue: RuntimeQueue,
        node: TaggableNode,
        tag: Tag,
        provenance: Provenance,
    ) -> PostResult:
        return self._post(
            queue,
            lambda: self.notify_tag_removed(node, tag, provenance),
        )

    def _ensure_order(self) -> None:
        if not self._order_dirty:
            return
        ordered: list[TaggableNode] = []
        rank: dict[int, int] = {}
        stack: list[TaggableNode] = []
        for root in self._roots:
            stack.append(root)
            while stack:
                node = stack.pop()
                if not self.is_mounted(node):
                    continue
                rank[id(node)] = len(ordered)
                ordered.append(node)
                stack.extend(reversed(node.children))
        self._document_order = tuple(ordered)
        self._rank = rank
        self._order_dirty = False

    def document_rank(self, node: TaggableNode) -> int | None:
        self._ensure_order()
        return self._rank.get(id(node))

    def _plan_for(self, expr: Expr) -> _Planned | None:
        if expr.kind is ExprKind.ATOM:
            atom = expr.atom
            term = describe_predicate(atom)
            if atom.kind is AtomKind.TAG:
                return _Planned(tuple(self._by_tag.get(atom.value, ())), term)
            if atom.kind is AtomKind.PREFIX:
                prefix_candidates: list[TaggableNode] = []
                for member in self._namespace_members.get(atom.value, ()):
                    prefix_candidates.extend(self._by_tag.get(member, ()))
                return _Planned(_unique_nodes(prefix_candidates), term)
            if atom.kind is AtomKind.ID:
                node = self._by_id.get(atom.value)
                return _Planned(() if node is None else (node,), term)
            if atom.kind is AtomKind.TYPE:
                type_candidates: tuple[TaggableNode, ...] = (
                    tuple(self._by_type.get(atom.value, ())) if atom.type_known else ()
                )
                return _Planned(type_candidates, term)
            if atom.kind is AtomKind.ANY:
                return _Planned(self._document_order, term)
            return None
        if expr.kind is ExprKind.NOT:
            return None
        if expr.kind is ExprKind.AND:
            planned = [
                candidate
                for child in expr.children
                if (candidate := self._plan_for(child)) is not None
            ]
            return (
                min(planned, key=lambda item: len(item.candidates)) if planned else None
            )
        branches: list[_Planned] = []
        for child in expr.children:
            branch = self._plan_for(child)
            if branch is None:
                return None
            branches.append(branch)
        union_candidates = _unique_nodes(
            [node for branch in branches for node in branch.candidates]
        )
        term = f"or({','.join(branch.term for branch in branches)})"
        return _Planned(union_candidates, term)

    def query(self, matcher: Matcher) -> QueryResult:
        if not isinstance(matcher, Matcher):
            raise TypeError("tag index query requires a compiled Matcher")
        self._ensure_order()
        root = matcher.root
        term_candidates: list[tuple[str, int]] = []
        residual_filters: list[str] = []
        driving_term = ""
        fallback = False

        if root.kind is ExprKind.AND:
            plans = [self._plan_for(child) for child in root.children]
            indexed = [
                (position, plan)
                for position, plan in enumerate(plans)
                if plan is not None
            ]
            term_candidates.extend(
                (plan.term, len(plan.candidates)) for _, plan in indexed
            )
            if indexed:
                best_position, best = min(
                    indexed,
                    key=lambda item: len(item[1].candidates),
                )
                driving_term = best.term
                candidates = best.candidates
                residual_filters.extend(
                    describe_predicate(child)
                    for position, child in enumerate(root.children)
                    if position != best_position
                )
            else:
                fallback = True
                candidates = self._document_order
                residual_filters.extend(
                    describe_predicate(child) for child in root.children
                )
        else:
            root_plan = self._plan_for(root)
            if root_plan is not None:
                driving_term = root_plan.term
                term_candidates.append((root_plan.term, len(root_plan.candidates)))
                candidates = root_plan.candidates
            else:
                fallback = True
                candidates = self._document_order
                residual_filters.append(describe_predicate(root))

        survivors = [node for node in candidates if matcher.matches(node)]
        survivors.sort(key=lambda node: self._rank.get(id(node), 2**63 - 1))
        query_plan = QueryPlan(
            driving_term=driving_term,
            term_candidates=tuple(term_candidates),
            residual_filters=tuple(residual_filters),
            generation=self._generation,
            tree_scan_fallback=fallback,
            result_count=len(survivors),
        )
        return QueryResult(tuple(survivors), query_plan)
