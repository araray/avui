"""Pure-data theme loading and bounded live file reload."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
import json
from pathlib import Path
from threading import Lock
from typing import Any

from avui.runtime import (
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
    ThreadExecutor,
)
from avui.style import CompiledTheme, GlyphSetKind, Theme, compile_theme
from avui.style.tokens import DiagnosticSeverity as StyleDiagnosticSeverity
from avui.tags import TypeRegistry

from .source import (
    Diagnostic,
    Severity,
    SourceLimits,
    SourceLocation,
    load_data_source,
)


THEME_STRUCTURE_CODE = "AVC-THEME-STRUCTURE"
THEME_RELOAD_EXECUTOR_CODE = "AVC-THEME-RELOAD-EXECUTOR"
THEME_RELOAD_QUEUE_CODE = "AVC-THEME-RELOAD-QUEUE"


def _fingerprint(value: Any) -> int:
    try:
        raw = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raw = repr(value).encode("utf-8", errors="replace")
    result = 14695981039346656037
    for byte in raw:
        result ^= byte
        result = result * 1099511628211 & ((1 << 64) - 1)
    return result


def _diagnostic(
    code: str,
    message: str,
    source_name: str,
    severity: Severity = Severity.ERROR,
    suggestion: str | None = None,
) -> Diagnostic:
    return Diagnostic(
        code,
        severity,
        message,
        SourceLocation(source_name, 1, 1),
        suggestion=suggestion,
    )


def format_theme_diagnostic(diagnostic: Diagnostic) -> str:
    if not isinstance(diagnostic, Diagnostic):
        raise TypeError("theme diagnostic formatter requires a Diagnostic")
    location = diagnostic.location
    prefix = (
        f"{location.file}:{location.line}:{location.column}: "
        if location.file
        else ""
    )
    message = (
        f"{prefix}{diagnostic.severity.value} {diagnostic.code}: "
        f"{diagnostic.message}"
    )
    if diagnostic.suggestion is not None:
        message += f"; suggestion: {diagnostic.suggestion}"
    return message


@dataclass(frozen=True, slots=True)
class ThemeLoadOptions:
    source_limits: SourceLimits = SourceLimits()
    force_ascii: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.source_limits, SourceLimits):
            raise TypeError("theme source limits have the wrong type")
        if type(self.force_ascii) is not bool:
            raise TypeError("theme force-ASCII option must be a boolean")


@dataclass(frozen=True, slots=True)
class ThemeLoadResult:
    theme: CompiledTheme | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    source_fingerprint: int = 0
    environment_error: bool = False

    @property
    def has_errors(self) -> bool:
        return any(item.severity is Severity.ERROR for item in self.diagnostics)

    @property
    def ok(self) -> bool:
        return self.theme is not None and not self.has_errors


def compile_theme_document(
    value: Any,
    source_name: str,
    types: TypeRegistry,
    options: ThemeLoadOptions = ThemeLoadOptions(),
) -> ThemeLoadResult:
    if not isinstance(source_name, str):
        raise TypeError("theme source name must be a string")
    if not isinstance(types, TypeRegistry):
        raise TypeError("theme compilation requires a TypeRegistry")
    if not isinstance(options, ThemeLoadOptions):
        raise TypeError("theme load options have the wrong type")
    fingerprint = _fingerprint(value)
    try:
        authoring = Theme.from_json(value)
        if options.force_ascii:
            authoring.requested_glyph_set = GlyphSetKind.ASCII
        compiled = compile_theme(authoring, types)
    except (TypeError, ValueError) as error:
        return ThemeLoadResult(
            diagnostics=(
                _diagnostic(THEME_STRUCTURE_CODE, str(error), source_name),
            ),
            source_fingerprint=fingerprint,
        )

    diagnostics = tuple(
        _diagnostic(
            item.code,
            (
                f"{item.message} ({item.context})"
                if item.context
                else item.message
            ),
            source_name,
            (
                Severity.ERROR
                if item.severity is StyleDiagnosticSeverity.ERROR
                else Severity.WARNING
            ),
            item.hint or None,
        )
        for item in compiled.diagnostics
    )
    return ThemeLoadResult(
        compiled.theme,
        diagnostics,
        fingerprint,
    )


def load_theme_file(
    path: str | Path,
    types: TypeRegistry,
    options: ThemeLoadOptions = ThemeLoadOptions(),
) -> ThemeLoadResult:
    if not isinstance(path, (str, Path)):
        raise TypeError("theme file path must be a string or Path")
    if not isinstance(types, TypeRegistry):
        raise TypeError("theme file loading requires a TypeRegistry")
    if not isinstance(options, ThemeLoadOptions):
        raise TypeError("theme load options have the wrong type")
    selected = Path(path)
    source = load_data_source(selected, options.source_limits)
    if not source.ok or source.document is None:
        return ThemeLoadResult(
            diagnostics=tuple(source.diagnostics),
            source_fingerprint=source.source_fingerprint,
            environment_error=source.environment_error,
        )
    compiled = compile_theme_document(
        source.document.value,
        str(selected),
        types,
        options,
    )
    return replace(
        compiled,
        diagnostics=tuple(source.diagnostics) + compiled.diagnostics,
        source_fingerprint=source.source_fingerprint,
        environment_error=source.environment_error,
    )


@dataclass(frozen=True, slots=True)
class ThemeFileWatcherConfig:
    path: Path
    poll_interval_ms: int = 250
    load: ThemeLoadOptions = ThemeLoadOptions()
    executor: ThreadExecutor | None = None
    apply: Callable[[CompiledTheme], None] | None = None
    diagnostic: Callable[[Diagnostic], None] | None = None
    scope: Scope | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            raise TypeError("theme watcher path must be a Path")
        if not str(self.path):
            raise ValueError("theme watcher path must not be empty")
        if type(self.poll_interval_ms) is not int or self.poll_interval_ms <= 0:
            raise ValueError("theme watcher poll interval must be positive")
        if not isinstance(self.load, ThemeLoadOptions):
            raise TypeError("theme watcher load options have the wrong type")
        if self.executor is not None and not isinstance(
            self.executor, ThreadExecutor
        ):
            raise TypeError("theme watcher executor has the wrong type")
        if self.apply is None or not callable(self.apply):
            raise TypeError("theme watcher apply callback is required")
        if self.diagnostic is not None and not callable(self.diagnostic):
            raise TypeError("theme watcher diagnostic sink must be callable")
        if self.scope is not None and not isinstance(self.scope, Scope):
            raise TypeError("theme watcher scope has the wrong type")


@dataclass(frozen=True, slots=True)
class ThemeFileWatcherCounters:
    checks_submitted: int = 0
    checks_skipped: int = 0
    unchanged: int = 0
    reloads_applied: int = 0
    reload_failures: int = 0
    completion_rejections: int = 0


class ThemeFileWatcher:
    """Poll one theme file, compile off-thread, and deliver on Lane.INTERNAL."""

    def __init__(
        self,
        scheduler: Scheduler,
        queue: RuntimeQueue,
        types: TypeRegistry,
        config: ThemeFileWatcherConfig,
    ) -> None:
        if not isinstance(scheduler, Scheduler):
            raise TypeError("theme watcher requires a Scheduler")
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("theme watcher requires a RuntimeQueue")
        if not isinstance(types, TypeRegistry):
            raise TypeError("theme watcher requires a TypeRegistry")
        if not isinstance(config, ThemeFileWatcherConfig):
            raise TypeError("theme watcher config has the wrong type")
        self._scheduler = scheduler
        self._queue = queue
        self._types = deepcopy(types)
        self._config = config
        self._executor = config.executor or ThreadExecutor(1, 1)
        self._owns_executor = config.executor is None
        self._lock = Lock()
        self._timer = 0
        self._counters = ThemeFileWatcherCounters()
        self._last_fingerprint = 0
        self._active = False
        self._ever_started = False
        self._in_flight = False
        self._rescan_requested = False
        self._completion_rejected = False
        self._executor_rejection_reported = False
        self._apply = config.apply
        self._diagnostic_sink = config.diagnostic
        self._closed = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._active

    @property
    def counters(self) -> ThemeFileWatcherCounters:
        with self._lock:
            return self._counters

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def start(self, initial_fingerprint: int) -> None:
        if type(initial_fingerprint) is not int or initial_fingerprint < 0:
            raise ValueError("initial theme fingerprint must be non-negative")
        with self._lock:
            if self._closed:
                raise RuntimeError("theme watcher is closed")
            if self._active:
                return
            if self._ever_started:
                raise RuntimeError("theme watcher cannot restart after stop")
            self._active = True
            self._ever_started = True
            self._last_fingerprint = initial_fingerprint
            self._rescan_requested = False
        try:
            timer = self._scheduler.call_every(
                self._config.poll_interval_ms,
                self.poll_now,
                self._config.scope,
            )
        except BaseException:
            with self._lock:
                self._active = False
                if not self._closed:
                    self._ever_started = False
            raise
        cancel_timer = False
        with self._lock:
            if self._closed or not self._active:
                cancel_timer = True
            else:
                self._timer = timer
        if cancel_timer:
            self._scheduler.cancel(timer)

    def stop(self) -> None:
        with self._lock:
            timer = self._timer
            self._timer = 0
            self._active = False
            self._rescan_requested = False
            self._apply = None
            self._diagnostic_sink = None
        if timer:
            self._scheduler.cancel(timer)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        errors: list[BaseException] = []
        try:
            self.stop()
        except BaseException as error:
            errors.append(error)
        if self._owns_executor:
            try:
                self._executor.shutdown()
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("theme watcher close failed", errors)

    def poll_now(self) -> None:
        delayed: Diagnostic | None = None
        sink: Callable[[Diagnostic], None] | None
        with self._lock:
            if not self._active:
                return
            sink = self._diagnostic_sink
            if self._completion_rejected:
                self._completion_rejected = False
                delayed = _diagnostic(
                    THEME_RELOAD_QUEUE_CODE,
                    "theme reload completion was rejected by the runtime queue; "
                    "the active theme was preserved and the watcher will retry",
                    str(self._config.path),
                )
            if self._in_flight:
                self._rescan_requested = True
                return
            self._in_flight = True
        if delayed is not None:
            self._deliver_diagnostic(sink, delayed)

        accepted = self._executor.try_submit(self._check_worker)
        rejection_sink: Callable[[Diagnostic], None] | None = None
        report_rejection = False
        with self._lock:
            if accepted:
                self._counters = replace(
                    self._counters,
                    checks_submitted=self._counters.checks_submitted + 1,
                )
                self._executor_rejection_reported = False
            else:
                self._in_flight = False
                self._counters = replace(
                    self._counters,
                    checks_skipped=self._counters.checks_skipped + 1,
                )
                if self._active and not self._executor_rejection_reported:
                    self._executor_rejection_reported = True
                    report_rejection = True
                    rejection_sink = self._diagnostic_sink
        if report_rejection:
            self._deliver_diagnostic(
                rejection_sink,
                _diagnostic(
                    THEME_RELOAD_EXECUTOR_CODE,
                    "theme reload check was skipped because the bounded executor "
                    "could not accept work; the active theme was preserved",
                    str(self._config.path),
                ),
            )

    def _check_worker(self) -> None:
        with self._lock:
            if not self._active:
                self._in_flight = False
                return
        forced_failure = False
        try:
            result = load_theme_file(
                self._config.path,
                self._types,
                self._config.load,
            )
        except BaseException as error:
            forced_failure = True
            result = ThemeLoadResult(
                diagnostics=(
                    _diagnostic(
                        THEME_STRUCTURE_CODE,
                        "theme reload check failed: "
                        f"{type(error).__name__}: {error}",
                        str(self._config.path),
                    ),
                )
            )
        with self._lock:
            if not self._active:
                self._in_flight = False
                return
        posted = self._queue.post(
            Message(
                Lane.INTERNAL,
                lambda: self._complete(result, forced_failure),
                coalesce_key=f"theme-reload:{self._config.path}",
                replace_on_coalesce=True,
            )
        )
        if posted is PostResult.REJECTED:
            with self._lock:
                self._in_flight = False
                if self._active:
                    self._counters = replace(
                        self._counters,
                        completion_rejections=(
                            self._counters.completion_rejections + 1
                        ),
                    )
                    self._completion_rejected = True

    def _complete(
        self,
        result: ThemeLoadResult,
        forced_failure: bool = False,
    ) -> None:
        with self._lock:
            self._in_flight = False
            if not self._active:
                return
            rescan = self._rescan_requested
            self._rescan_requested = False
            changed = (
                forced_failure
                or result.source_fingerprint != self._last_fingerprint
            )
            if changed:
                if not forced_failure:
                    self._last_fingerprint = result.source_fingerprint
                self._counters = replace(
                    self._counters,
                    **(
                        {
                            "reloads_applied": self._counters.reloads_applied
                            + 1
                        }
                        if result.ok
                        else {
                            "reload_failures": self._counters.reload_failures
                            + 1
                        }
                    ),
                )
            else:
                self._counters = replace(
                    self._counters,
                    unchanged=self._counters.unchanged + 1,
                )
            apply = self._apply
            sink = self._diagnostic_sink

        if changed:
            for diagnostic in result.diagnostics:
                self._deliver_diagnostic(sink, diagnostic)
            if result.ok and result.theme is not None and apply is not None:
                apply(result.theme)
        if rescan:
            self.poll_now()

    @staticmethod
    def _deliver_diagnostic(
        sink: Callable[[Diagnostic], None] | None,
        diagnostic: Diagnostic,
    ) -> None:
        if sink is None:
            return
        try:
            sink(diagnostic)
        except BaseException:
            pass

    def __enter__(self) -> ThemeFileWatcher:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


__all__ = [
    "THEME_RELOAD_EXECUTOR_CODE",
    "THEME_RELOAD_QUEUE_CODE",
    "THEME_STRUCTURE_CODE",
    "ThemeFileWatcher",
    "ThemeFileWatcherConfig",
    "ThemeFileWatcherCounters",
    "ThemeLoadOptions",
    "ThemeLoadResult",
    "compile_theme_document",
    "format_theme_diagnostic",
    "load_theme_file",
]
