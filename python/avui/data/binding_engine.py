"""Application-owned binding graph, addresses, and cycle checks."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from avui.errors import ArgumentError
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
from .transform_executor import TransformExecutor
from .transforms import TransformPlacement, TransformRegistry


def _encode_segment(value: str, *, context: str) -> str:
    if not isinstance(value, str):
        raise ArgumentError(
            f"{context} must be a string",
            parameter="address_segment",
            source="avui.data.BindingEngine",
        )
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


@dataclass(frozen=True, slots=True)
class _BindingFlow:
    source: BindingRef
    target: BindingRef
    binding_id: str


class BindingEngine:
    """Own the live binding graph for one application."""

    def __init__(
        self,
        application: Application,
        context: BindingContext,
        transforms: TransformRegistry | None = None,
        transform_executor: TransformExecutor | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise ArgumentError(
                "binding engine requires an Application",
                parameter="application",
                source="avui.data.BindingEngine",
            )
        if not isinstance(context, BindingContext):
            raise ArgumentError(
                "binding engine requires a BindingContext",
                parameter="context",
                source="avui.data.BindingEngine",
            )
        selected = (
            TransformRegistry.with_builtins() if transforms is None else transforms
        )
        if not isinstance(selected, TransformRegistry):
            raise ArgumentError(
                "binding engine transforms must be a TransformRegistry",
                parameter="transforms",
                source="avui.data.BindingEngine",
            )
        if transform_executor is not None and not isinstance(
            transform_executor, TransformExecutor
        ):
            raise ArgumentError(
                "binding engine transform executor must be a TransformExecutor or None",
                parameter="transform_executor",
                source="avui.data.BindingEngine",
            )
        self._application: Application | None = application
        self._context: BindingContext | None = context
        self._transforms: TransformRegistry | None = selected
        self._transform_executor = transform_executor
        self._owns_transform_executor = False
        self._bindings: dict[str, Binding] = {}
        self._scopes: dict[str, Scope] = {}
        self._error_sink: BindingErrorSink | None = None
        self._error_boundary: BindingErrorSink | None = self._default_error_boundary
        self._closed = False

    @property
    def application(self) -> Application:
        application = self._application
        if application is None:
            raise BindingError("binding engine: access application after close")
        return application

    @property
    def size(self) -> int:
        return len(self._bindings)

    @property
    def binding_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._bindings))

    @property
    def transform_executor(self) -> TransformExecutor | None:
        return self._transform_executor

    @property
    def closed(self) -> bool:
        return self._closed

    def __len__(self) -> int:
        return self.size

    def lookup(self, identifier: str) -> Binding | None:
        if not isinstance(identifier, str):
            raise ArgumentError(
                "binding lookup id must be a string",
                parameter="identifier",
                source="avui.data.BindingEngine",
            )
        return self._bindings.get(identifier)

    def address_of(self, identifier: str) -> str:
        binding = self.lookup(identifier)
        if binding is None:
            raise BindingError(f"binding engine: unknown binding {identifier!r}")
        return binding.address

    def set_error_sink(self, sink: BindingErrorSink | None) -> None:
        if sink is not None and not callable(sink):
            raise ArgumentError(
                "binding error sink must be callable or None",
                parameter="sink",
                source="avui.data.BindingEngine",
            )
        if self._closed:
            if sink is None:
                return
            raise BindingError("binding engine: set error sink after close")
        self._error_sink = sink

    def set_error_boundary(self, boundary: BindingErrorSink | None) -> None:
        if boundary is not None and not callable(boundary):
            raise ArgumentError(
                "binding error boundary must be callable or None",
                parameter="boundary",
                source="avui.data.BindingEngine",
            )
        if self._closed:
            if boundary is None:
                return
            raise BindingError("binding engine: set error boundary after close")
        self._error_boundary = boundary

    def _default_error_boundary(self, record: BindingErrorRecord) -> None:
        application = self._application
        if application is not None and application.can_transition(AppState.FAILED):
            application.transition(
                AppState.FAILED,
                f"binding {record.binding_id} failed: {record.message}",
            )

    def validate(self, declaration: BindingDeclaration) -> None:
        if self._closed:
            raise BindingError("binding engine: validate after close")
        resolved = self._resolve_candidate(declaration)
        cycle = self._detect_cycle(declaration, resolved)
        if cycle is not None:
            raise BindingError(cycle)
        self._candidate_address(declaration)

    def _resolve_candidate(self, declaration: BindingDeclaration) -> ResolvedBinding:
        if not isinstance(declaration, BindingDeclaration):
            raise ArgumentError(
                "binding engine requires a BindingDeclaration",
                parameter="declaration",
                source="avui.data.BindingEngine",
            )
        if declaration.id in self._bindings:
            raise BindingError(
                f"binding engine: duplicate binding id {declaration.id!r}"
            )
        context = self._context
        transforms = self._transforms
        if context is None or transforms is None:
            raise BindingError("binding engine: resolve after close")
        return resolve_binding(declaration, context, transforms)

    def _candidate_address(self, declaration: BindingDeclaration) -> str:
        application_segment = _encode_segment(
            self.application.app_id, context="binding application id"
        )
        binding_segment = _encode_segment(
            declaration.id, context=f"binding {declaration.id!r} id"
        )
        return f"avui://app/{application_segment}/binding/{binding_segment}"

    def add(self, declaration: BindingDeclaration) -> Binding:
        if self._closed:
            raise BindingError("binding engine: add after close")
        application = self.application
        context = self._context
        transforms = self._transforms
        if context is None or transforms is None:
            raise BindingError("binding engine: add after close")
        resolved = self._resolve_candidate(declaration)
        cycle = self._detect_cycle(declaration, resolved)
        if cycle is not None:
            raise BindingError(cycle)
        address = self._candidate_address(declaration)
        created_executor = False
        if self._transform_executor is None and any(
            transform.placement is TransformPlacement.MANAGED_WORKER
            for transform in resolved.chain
        ):
            self._transform_executor = TransformExecutor()
            self._owns_transform_executor = True
            created_executor = True
        try:
            scope = application.root_scope.create_child(
                ScopeKind.BINDING, f"binding:{declaration.id}"
            )
        except RuntimeError as error:
            failure = BindingError(
                f"binding {declaration.id!r}: application scope is torn down"
            )
            cleanup_errors: list[BaseException] = []
            if created_executor and self._transform_executor is not None:
                executor, self._transform_executor = self._transform_executor, None
                self._owns_transform_executor = False
                try:
                    executor.shutdown()
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "binding add and cleanup failed",
                    [failure, *cleanup_errors],
                )
            raise failure from error
        try:
            binding = Binding(
                declaration,
                context,
                BindingServices(
                    application.queue,
                    application.clock,
                    scope,
                    scheduler=application.scheduler,
                    transform_executor=self._transform_executor,
                    error_sink=self._error_sink,
                    error_boundary=self._error_boundary,
                ),
                transforms,
            )
            binding._set_address(address)
            self._bindings[declaration.id] = binding
            self._scopes[declaration.id] = scope
        except BaseException as error:
            self._bindings.pop(declaration.id, None)
            self._scopes.pop(declaration.id, None)
            cleanup_errors = []
            if not scope.torn_down:
                try:
                    scope.teardown()
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            if created_executor and self._transform_executor is not None:
                executor, self._transform_executor = self._transform_executor, None
                self._owns_transform_executor = False
                try:
                    executor.shutdown()
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "binding add and cleanup failed",
                    [error, *cleanup_errors],
                )
            raise
        return binding

    def synchronize(self) -> None:
        """Queue each current model/widget source in stable binding order."""

        for identifier in self.binding_ids:
            self._bindings[identifier].synchronize()

    def remove(self, identifier: str) -> bool:
        if not isinstance(identifier, str):
            raise ArgumentError(
                "binding removal id must be a string",
                parameter="identifier",
                source="avui.data.BindingEngine",
            )
        binding = self._bindings.pop(identifier, None)
        if binding is None:
            return False
        scope = self._scopes.pop(identifier)
        errors: list[BaseException] = []
        try:
            binding.detach()
        except BaseException as error:
            errors.append(error)
        if not scope.torn_down:
            try:
                scope.teardown()
            except BaseException as error:
                errors.append(error)
        self._raise_cleanup_errors("binding removal failed", errors)
        return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        application = self._application
        root_torn_down = (
            True if application is None else application.root_scope.torn_down
        )
        owned = tuple(
            (self._bindings[identifier], self._scopes[identifier])
            for identifier in self.binding_ids
        )
        executor = self._transform_executor if self._owns_transform_executor else None
        self._bindings.clear()
        self._scopes.clear()
        self._application = None
        self._context = None
        self._transforms = None
        self._transform_executor = None
        self._owns_transform_executor = False
        self._error_sink = None
        self._error_boundary = None
        errors: list[BaseException] = []
        for binding, scope in owned:
            try:
                binding.detach()
            except BaseException as error:
                errors.append(error)
            if not root_torn_down and not scope.torn_down:
                try:
                    scope.teardown()
                except BaseException as error:
                    errors.append(error)
        if executor is not None:
            try:
                executor.shutdown()
            except BaseException as error:
                errors.append(error)
        self._raise_cleanup_errors("binding engine close failed", errors)

    @staticmethod
    def _raise_cleanup_errors(message: str, errors: list[BaseException]) -> None:
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(message, errors)

    def provider_ids_bound_to_widget(self, widget_id: str) -> tuple[str, ...]:
        if not isinstance(widget_id, str):
            raise ArgumentError(
                "binding widget id must be a string",
                parameter="widget_id",
                source="avui.data.BindingEngine",
            )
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
        declarations = {
            identifier: binding.declaration
            for identifier, binding in self._bindings.items()
        }
        declarations[candidate.id] = candidate
        flows: list[_BindingFlow] = []

        def add_flows(
            declaration: BindingDeclaration, resolved: ResolvedBinding
        ) -> None:
            if declaration.direction is not BindingDirection.ONE_WAY_TO_SOURCE:
                flows.append(
                    _BindingFlow(resolved.source, resolved.target, declaration.id)
                )
            if declaration.direction is not BindingDirection.ONE_WAY:
                flows.append(
                    _BindingFlow(resolved.target, resolved.source, declaration.id)
                )

        for identifier in self.binding_ids:
            binding = self._bindings[identifier]
            add_flows(binding.declaration, binding.resolved)
        add_flows(candidate, candidate_resolved)
        flows.sort(
            key=lambda flow: (
                flow.binding_id,
                flow.source.node(),
                flow.target.node(),
            )
        )
        adjacency = tuple(
            tuple(
                following
                for following, downstream in enumerate(flows)
                if _overlaps(flow.target, downstream.source)
            )
            for flow in flows
        )

        color = [0] * len(flows)
        stack: list[int] = []
        cycle: str | None = None

        def legitimate_single_binding(indices: list[int]) -> bool:
            binding_ids = {flows[index].binding_id for index in indices}
            if len(binding_ids) != 1 or len(indices) != 2:
                return False
            declaration = declarations[next(iter(binding_ids))]
            first = flows[indices[0]]
            second = flows[indices[1]]
            return (
                declaration.direction is BindingDirection.TWO_WAY
                and first.source == second.target
                and first.target == second.source
                and not _overlaps(first.source, first.target)
            )

        def visit(index: int) -> None:
            nonlocal cycle
            if cycle is not None:
                return
            color[index] = 1
            stack.append(index)
            for following in adjacency[index]:
                if color[following] == 1:
                    start = stack.index(following)
                    indices = stack[start:]
                    if legitimate_single_binding(indices):
                        continue
                    binding_ids = sorted(
                        {flows[flow_index].binding_id for flow_index in indices}
                    )
                    path = " ~ ".join(
                        f"{flows[flow_index].source.node()} -> "
                        f"{flows[flow_index].target.node()}"
                        for flow_index in indices
                    )
                    cycle = (
                        "binding.cycle: dependency cycle via binding(s) "
                        f"{', '.join(repr(identifier) for identifier in binding_ids)}: "
                        f"{path} "
                        "(AVUI-DAT-033: cycles are rejected at graph build)"
                    )
                    return
                if color[following] == 0:
                    visit(following)
                    if cycle is not None:
                        return
            stack.pop()
            color[index] = 2

        for index in range(len(flows)):
            if color[index] == 0:
                visit(index)
                if cycle is not None:
                    break
        return cycle


__all__ = ["BindingEngine"]
