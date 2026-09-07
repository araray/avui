"""Application-scoped plugin lifecycle hooks (AVUI-PLG-011).

Plugins participate in the application lifecycle through the six
application-scoped hooks of spec file 13 Table 14.12 — ``on_register``,
``on_validate``, ``on_compat_check``, ``on_app_start``, ``on_reload``, and
``on_app_stop`` — in that order, with the stated failure semantics:

- ``on_register`` failure rejects the registration;
- ``on_validate`` failure accumulates as a validation error;
- ``on_compat_check`` failure refuses the load (terminal untouched);
- ``on_app_start`` failure disables the plugin and lets the application
  continue without it, unless the plugin was declared required, in which case
  the partial start is rolled back in reverse start order;
- ``on_reload`` failure rejects the reload for that plugin's contributions
  and retains prior state;
- ``on_app_stop`` failure is logged and shutdown continues.

Hooks are never process-global: a coordinator instance is owned by exactly
one application, so coexisting applications run independent plugin
lifecycles. Ordinary callback failures are contained at this boundary;
process-fatal Python exceptions (``is_process_fatal``) propagate untouched.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from avui.errors import PluginError, is_process_fatal
from avui.plugins.registry import PluginStatus, UnifiedPluginRegistry

HOOK_NAMES: Final = (
    "on_register",
    "on_validate",
    "on_compat_check",
    "on_app_start",
    "on_reload",
    "on_app_stop",
)
DEFAULT_MAX_TARGETS: Final = 256
DEFAULT_HOOK_TIMEOUT_S: Final = 30.0
MAX_SUMMARY_BYTES: Final = 512

HookCallback = Callable[[], None]
CancelProbe = Callable[[], bool]
Clock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class HookTarget:
    """One plugin's lifecycle participation for one application."""

    name: str
    hooks: Mapping[str, HookCallback]
    priority: int = 0
    required: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise PluginError(
                "hook target name must be non-empty text",
                code="capability.plugin_hook_invalid",
                context={"field": "name"},
            )
        if not isinstance(self.hooks, Mapping):
            raise PluginError(
                "hook target hooks must be a mapping",
                code="capability.plugin_hook_invalid",
                context={"plugin": self.name},
            )
        for hook, callback in self.hooks.items():
            if hook not in HOOK_NAMES:
                raise PluginError(
                    "hook target names an unknown lifecycle hook",
                    code="capability.plugin_hook_invalid",
                    context={"plugin": self.name, "hook": str(hook)},
                )
            if not callable(callback):
                raise PluginError(
                    "hook callback must be callable",
                    code="capability.plugin_hook_invalid",
                    context={"plugin": self.name, "hook": hook},
                )
        if type(self.priority) is not int:
            raise PluginError(
                "hook target priority must be an integer",
                code="capability.plugin_hook_invalid",
                context={"plugin": self.name},
            )


@dataclass(frozen=True, slots=True)
class HookOutcome:
    """One bounded, sanitized hook result for one plugin."""

    plugin: str
    hook: str
    status: str  # invoked | failed | timeout | skipped | refused
    error_code: str | None = None
    summary: str | None = None


@dataclass(frozen=True, slots=True)
class LifecycleRunReport:
    """Deterministic accounting for one hook pass over the plugin set."""

    hook: str
    outcomes: tuple[HookOutcome, ...]
    skipped: int
    failed: int
    rolled_back: bool

    @property
    def ok(self) -> bool:
        return self.failed == 0 and not self.rolled_back


def _bounded_summary(error: BaseException) -> str:
    """Bounded sanitized one-line provenance for a contained hook failure.

    Plugin exception text is never trusted; the wrapped structured error's
    stable code and classification survive, arbitrary text is collapsed.
    """

    if isinstance(error, PluginError):
        return f"{type(error).__name__} code={error.code}"
    return f"{type(error).__name__}"


def _wrap(plugin: str, hook: str, error: BaseException) -> PluginError:
    """Wrap — never replace — a plugin hook failure (AVUI-PLG-024)."""

    if isinstance(error, PluginError):
        return PluginError(
            f"plugin hook {hook} failed for {plugin}",
            code=error.code,
            context={"plugin": plugin, "hook": hook, **dict(error.context)},
            remediation=(
                "Fix the plugin hook failure; the plugin is disabled for this "
                "application instance."
            ),
        )
    return PluginError(
        f"plugin hook {hook} failed for {plugin}",
        code="capability.plugin_hook_failed",
        context={
            "plugin": plugin,
            "hook": hook,
            "classification": type(error).__name__,
        },
        remediation=(
            "Fix the plugin hook failure; the plugin is disabled for this "
            "application instance."
        ),
    )


class LifecycleCoordinator:
    """Runs one application's plugin hooks with isolation and accounting."""

    def __init__(
        self,
        *,
        clock: Clock = time.monotonic,
        hook_timeout_s: float = DEFAULT_HOOK_TIMEOUT_S,
        max_targets: int = DEFAULT_MAX_TARGETS,
    ) -> None:
        if not callable(clock):
            raise PluginError(
                "lifecycle clock must be callable",
                code="capability.plugin_hook_invalid",
            )
        if (
            type(hook_timeout_s) is not float
            and type(hook_timeout_s) is not int
            or hook_timeout_s <= 0
        ):
            raise PluginError(
                "hook timeout must be a positive number",
                code="capability.plugin_hook_invalid",
            )
        if type(max_targets) is not int or not 1 <= max_targets <= 4096:
            raise PluginError(
                "lifecycle target bound is invalid",
                code="capability.plugin_hook_invalid",
            )
        self._clock = clock
        self._hook_timeout_s = float(hook_timeout_s)
        self._max_targets = max_targets
        self._started: list[str] = []

    @staticmethod
    def ordered_targets(targets: Iterable[HookTarget]) -> tuple[HookTarget, ...]:
        """Deterministic (priority, name) execution order."""

        return tuple(sorted(targets, key=lambda target: (target.priority, target.name)))

    def targets_from_registry(
        self,
        registry: UnifiedPluginRegistry,
        hooks_by_name: Mapping[str, Mapping[str, HookCallback]],
        *,
        required: frozenset[str] = frozenset(),
    ) -> tuple[HookTarget, ...]:
        """Project registry metadata into ordered hook targets.

        Consumes the unified plugin registry (P2) for plugin identity,
        ordering, and lifecycle state: disabled and quarantined entries are
        excluded from the application lifecycle, and no factory is executed.
        """

        targets: list[HookTarget] = []
        for entry in registry.listing():
            status = registry.status(entry.name)
            if status is not PluginStatus.ENABLED:
                continue
            hooks = hooks_by_name.get(entry.name)
            if hooks is None:
                continue
            targets.append(
                HookTarget(
                    entry.name,
                    dict(hooks),
                    entry.priority,
                    entry.name in required,
                )
            )
        if len(targets) > self._max_targets:
            raise PluginError(
                "lifecycle target bound exceeded",
                code="capability.plugin_hook_bound",
                context={"bound": self._max_targets},
            )
        return self.ordered_targets(targets)

    def run(
        self,
        hook: str,
        targets: Sequence[HookTarget],
        *,
        cancel_requested: CancelProbe = lambda: False,
    ) -> LifecycleRunReport:
        """Run one hook over the targets in deterministic order."""

        if hook not in HOOK_NAMES:
            raise PluginError(
                "unknown lifecycle hook",
                code="capability.plugin_hook_invalid",
                context={"hook": hook},
            )
        if len(targets) > self._max_targets:
            raise PluginError(
                "lifecycle target bound exceeded",
                code="capability.plugin_hook_bound",
                context={"bound": self._max_targets},
            )
        outcomes: list[HookOutcome] = []
        failed = 0
        skipped = 0
        rolled_back = False
        ordered = self.ordered_targets(targets)
        if hook == "on_app_stop":
            ordered = tuple(reversed(self._started_order(ordered)))
        for target in ordered:
            callback = target.hooks.get(hook)
            if callback is None:
                continue
            if cancel_requested():
                outcomes.append(HookOutcome(target.name, hook, "skipped"))
                skipped += 1
                continue
            if hook == "on_app_start" and target.name in self._started:
                continue
            outcome, contained = self._invoke(target, hook, callback)
            outcomes.append(outcome)
            if contained is None:
                if hook == "on_app_start":
                    self._started.append(target.name)
                continue
            failed += 1
            if hook == "on_register":
                raise contained
            if hook == "on_app_start":
                if target.required:
                    rolled_back = True
                    self._rollback(ordered, outcomes)
                    raise PluginError(
                        f"required plugin {target.name} failed {hook}; "
                        "start rolled back",
                        code="capability.plugin_start_rolled_back",
                        context={
                            "plugin": target.name,
                            "hook": hook,
                            "failed_code": contained.code,
                            "rollback": [
                                {"plugin": item.plugin, "status": item.status}
                                for item in outcomes
                                if item.hook == "on_app_stop"
                            ],
                        },
                        remediation=(
                            "Fix or remove the required plugin before the "
                            "next application start."
                        ),
                    ) from contained
                # The application continues without the failed plugin
                # (Table 14.12); it is disabled for this instance.
                self._started = [
                    name for name in self._started if name != target.name
                ]
        if hook == "on_app_stop":
            stopped = {target.name for target in ordered}
            self._started = [name for name in self._started if name not in stopped]
        return LifecycleRunReport(
            hook,
            tuple(outcomes),
            skipped,
            failed,
            rolled_back,
        )

    def _started_order(
        self, targets: Sequence[HookTarget]
    ) -> tuple[HookTarget, ...]:
        started = set(self._started)
        return tuple(target for target in targets if target.name in started)

    def _invoke(
        self,
        target: HookTarget,
        hook: str,
        callback: HookCallback,
    ) -> tuple[HookOutcome, PluginError | None]:
        start = self._clock()
        try:
            callback()
        except BaseException as error:  # noqa: BLE001 - isolation boundary
            if is_process_fatal(error):
                raise
            wrapped = _wrap(target.name, hook, error)
            wrapped.__cause__ = error
            return (
                HookOutcome(
                    target.name,
                    hook,
                    "failed",
                    wrapped.code,
                    _bounded_summary(error),
                ),
                wrapped,
            )
        elapsed = self._clock() - start
        if elapsed > self._hook_timeout_s:
            # Deadline enforcement is cooperative: the hook ran to
            # completion and is accounted as an isolated timeout failure.
            return (
                HookOutcome(
                    target.name,
                    hook,
                    "timeout",
                    "capability.plugin_hook_timeout",
                    f"hook exceeded {self._hook_timeout_s:g}s budget",
                ),
                PluginError(
                    f"plugin hook {hook} exceeded its time budget",
                    code="capability.plugin_hook_timeout",
                    context={"plugin": target.name, "hook": hook},
                ),
            )
        return HookOutcome(target.name, hook, "invoked"), None

    def _rollback(
        self,
        ordered: Sequence[HookTarget],
        outcomes: list[HookOutcome],
    ) -> None:
        """Reverse the partial ``on_app_start`` pass, newest first.

        Rollback invokes each started plugin's ``on_app_stop`` hook in exact
        reverse start order; a rollback-stop failure is contained and
        accounted, never allowed to mask the original start failure.
        """

        by_name = {target.name: target for target in ordered}
        for name in reversed(self._started):
            target = by_name.get(name)
            callback = target.hooks.get("on_app_stop") if target else None
            if target is None or callback is None:
                outcomes.append(HookOutcome(name, "on_app_stop", "skipped"))
                continue
            outcome, _contained = self._invoke(target, "on_app_stop", callback)
            outcomes.append(outcome)
        self._started.clear()

    @property
    def started_plugins(self) -> tuple[str, ...]:
        return tuple(self._started)

    def reset(self) -> None:
        self._started.clear()


__all__ = [
    "DEFAULT_HOOK_TIMEOUT_S",
    "DEFAULT_MAX_TARGETS",
    "HOOK_NAMES",
    "HookOutcome",
    "HookTarget",
    "LifecycleCoordinator",
    "LifecycleRunReport",
]
