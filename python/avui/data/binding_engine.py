"""Application-owned binding graph, addresses, and cycle checks."""

from __future__ import annotations

from urllib.parse import quote

from avui.runtime import AppState, Application, Scope, ScopeKind

from .binding import (
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingErrorRecord,
    BindingRef,
    BindingRefKind,
)
from .binding_resolution import BindingContext, ResolvedBinding, resolve_binding
from .binding_runtime import Binding, BindingErrorSink, BindingServices
from .transforms import TransformRegistry


def _encode_segment(value: str, *, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be a string")
    if not value or value in {".", ".."}:
        raise BindingError(f"{context} cannot form an address segment")
    try:
        return quote(value, safe="-._~", encoding="utf-8", errors="strict")
    except UnicodeError as error:
        raise BindingError(f"{context} is not valid Unicode") from error


def _path_prefix(prefix: str, path: str) -> bool:
    return (
        not prefix
        or prefix == path
        or (
            len(path) > len(prefix)
            and path.startswith(prefix)
            and path[len(prefix)] in ".["
        )
    )


def _overlaps(left: BindingRef, right: BindingRef) -> bool:
    return (
        left.kind is right.kind
        and left.id == right.id
        and (_path_prefix(left.path, right.path) or _path_prefix(right.path, left.path))
    )


class BindingEngine:
    """Own the live binding graph for one application."""

    def __init__(
        self,
        application: Application,
        context: BindingContext,
        transforms: TransformRegistry | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("binding engine requires an Application")
        if not isinstance(context, BindingContext):
            raise TypeError("binding engine requires a BindingContext")
        selected = (
            TransformRegistry.with_builtins() if transforms is None else transforms
        )
        if not isinstance(selected, TransformRegistry):
            raise TypeError("binding engine transforms must be a TransformRegistry")
        self._application = application
        self._context = context
        self._transforms = selected
        self._bindings: dict[str, Binding] = {}
        self._scopes: dict[str, Scope] = {}
        self._error_sink: BindingErrorSink | None = None
        self._error_boundary: BindingErrorSink | None = self._default_error_boundary
        self._closed = False

    @property
    def application(self) -> Application:
        return self._application

    @property
    def size(self) -> int:
        return len(self._bindings)

    @property
    def binding_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._bindings))

    def __len__(self) -> int:
        return self.size

    def lookup(self, identifier: str) -> Binding | None:
        if not isinstance(identifier, str):
            raise TypeError("binding lookup id must be a string")
        return self._bindings.get(identifier)

    def address_of(self, identifier: str) -> str:
        binding = self.lookup(identifier)
        if binding is None:
            raise BindingError(f"binding engine: unknown binding {identifier!r}")
        return binding.address

    def set_error_sink(self, sink: BindingErrorSink | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("binding error sink must be callable or None")
        self._error_sink = sink

    def set_error_boundary(self, boundary: BindingErrorSink | None) -> None:
        if boundary is not None and not callable(boundary):
            raise TypeError("binding error boundary must be callable or None")
        self._error_boundary = boundary

    def _default_error_boundary(self, record: BindingErrorRecord) -> None:
        if self._application.can_transition(AppState.FAILED):
            self._application.transition(
                AppState.FAILED,
                f"binding {record.binding_id} failed: {record.message}",
            )

    def validate(self, declaration: BindingDeclaration) -> None:
        resolved = self._resolve_candidate(declaration)
        cycle = self._detect_cycle(declaration, resolved)
        if cycle is not None:
            raise BindingError(cycle)
        self._candidate_address(declaration)

    def _resolve_candidate(self, declaration: BindingDeclaration) -> ResolvedBinding:
        if not isinstance(declaration, BindingDeclaration):
            raise TypeError("binding engine requires a BindingDeclaration")
        if declaration.id in self._bindings:
            raise BindingError(
                f"binding engine: duplicate binding id {declaration.id!r}"
            )
        return resolve_binding(declaration, self._context, self._transforms)

    def _candidate_address(self, declaration: BindingDeclaration) -> str:
        application_segment = _encode_segment(
            self._application.app_id, context="binding application id"
        )
        binding_segment = _encode_segment(
            declaration.id, context=f"binding {declaration.id!r} id"
        )
        return f"avui://app/{application_segment}/binding/{binding_segment}"

    def add(self, declaration: BindingDeclaration) -> Binding:
        if self._closed:
            raise BindingError("binding engine: add after close")
        resolved = self._resolve_candidate(declaration)
        cycle = self._detect_cycle(declaration, resolved)
        if cycle is not None:
            raise BindingError(cycle)
        address = self._candidate_address(declaration)
        try:
            scope = self._application.root_scope.create_child(
                ScopeKind.BINDING, f"binding:{declaration.id}"
            )
        except RuntimeError as error:
            raise BindingError(
                f"binding {declaration.id!r}: application scope is torn down"
            ) from error
        try:
            binding = Binding(
                declaration,
                self._context,
                BindingServices(
                    self._application.queue,
                    self._application.clock,
                    scope,
                    scheduler=self._application.scheduler,
                    error_sink=self._error_sink,
                    error_boundary=self._error_boundary,
                ),
                self._transforms,
            )
            binding._set_address(address)
        except Exception:
            if not scope.torn_down:
                scope.teardown()
            raise
        self._bindings[declaration.id] = binding
        self._scopes[declaration.id] = scope
        return binding

    def synchronize(self) -> None:
        """Queue each current model/widget source in stable binding order."""

        for identifier in self.binding_ids:
            self._bindings[identifier].synchronize()

    def remove(self, identifier: str) -> bool:
        if not isinstance(identifier, str):
            raise TypeError("binding removal id must be a string")
        binding = self._bindings.get(identifier)
        if binding is None:
            return False
        binding.detach()
        scope = self._scopes.pop(identifier)
        if not scope.torn_down:
            scope.teardown()
        del self._bindings[identifier]
        return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        root_torn_down = self._application.root_scope.torn_down
        for identifier in self.binding_ids:
            binding = self._bindings[identifier]
            binding.detach()
            scope = self._scopes[identifier]
            if not root_torn_down and not scope.torn_down:
                scope.teardown()
        self._bindings.clear()
        self._scopes.clear()

    def provider_ids_bound_to_widget(self, widget_id: str) -> tuple[str, ...]:
        if not isinstance(widget_id, str):
            raise TypeError("binding widget id must be a string")
        pending = [BindingRef(BindingRefKind.WIDGET, widget_id)]
        visited = {pending[0].node()}
        providers: set[str] = set()
        for demand in pending:
            for identifier in self.binding_ids:
                binding = self._bindings[identifier]
                if not binding.enabled:
                    continue

                def add_upstream(endpoint: BindingRef, upstream: BindingRef) -> None:
                    if not _overlaps(endpoint, demand):
                        return
                    if upstream.kind is BindingRefKind.PROVIDER:
                        providers.add(upstream.id)
                    elif upstream.node() not in visited:
                        visited.add(upstream.node())
                        pending.append(upstream)

                if (
                    binding.declaration.direction
                    is not BindingDirection.ONE_WAY_TO_SOURCE
                ):
                    add_upstream(binding.resolved.target, binding.resolved.source)
                if binding.declaration.direction is not BindingDirection.ONE_WAY:
                    add_upstream(binding.resolved.source, binding.resolved.target)
        return tuple(sorted(providers))

    def _detect_cycle(
        self,
        candidate: BindingDeclaration,
        candidate_resolved: ResolvedBinding,
    ) -> str | None:
        edges: dict[str, list[tuple[str, str]]] = {}

        def add_edges(
            declaration: BindingDeclaration, resolved: ResolvedBinding
        ) -> None:
            source = resolved.source.node()
            target = resolved.target.node()
            edges.setdefault(source, []).append((target, declaration.id))
            if declaration.direction is not BindingDirection.ONE_WAY:
                edges.setdefault(target, []).append((source, declaration.id))

        for identifier in self.binding_ids:
            binding = self._bindings[identifier]
            add_edges(binding.declaration, binding.resolved)
        add_edges(candidate, candidate_resolved)
        for outgoing in edges.values():
            outgoing.sort(key=lambda edge: (edge[0], edge[1]))

        color: dict[str, int] = {}
        stack: list[str] = []
        incoming: list[str] = []
        cycle: str | None = None

        def visit(node: str) -> None:
            nonlocal cycle
            if cycle is not None:
                return
            color[node] = 1
            stack.append(node)
            for following, binding_id in edges.get(node, ()):
                if color.get(following, 0) == 1:
                    start = stack.index(following)
                    binding_ids = incoming[start:] + [binding_id]
                    if len(set(binding_ids)) == 1:
                        continue
                    path = stack[start:] + [following]
                    cycle = (
                        "binding.cycle: dependency cycle via binding "
                        f"{binding_id!r}: {' -> '.join(path)} "
                        "(AVUI-DAT-033: cycles are rejected at graph build)"
                    )
                    return
                if color.get(following, 0) == 0:
                    incoming.append(binding_id)
                    visit(following)
                    incoming.pop()
                    if cycle is not None:
                        return
            stack.pop()
            color[node] = 2

        nodes = set(edges)
        nodes.update(target for outgoing in edges.values() for target, _ in outgoing)
        for node in sorted(nodes):
            if color.get(node, 0) == 0:
                visit(node)
                if cycle is not None:
                    break
        return cycle


__all__ = ["BindingEngine"]
