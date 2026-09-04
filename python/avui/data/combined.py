"""Provider-derived latest snapshot aggregation (AVUI-DAT-010)."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum
from typing import Any

from avui.errors import ArgumentError

from .manager import ProviderManager
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderState,
)
from .sample import Sample


class CombinedSyncPolicy(str, Enum):
    LATEST_ALL = "latest-all"
    LATEST_ANY = "latest-any"


_MISSING = object()
_OPERATIONAL_STATES = {
    ProviderState.READY,
    ProviderState.STALE,
    ProviderState.DEGRADED,
}


class CombinedProvider(Provider):
    """Derive a mapping of member IDs to their latest sample values."""

    def __init__(
        self,
        config: ProviderConfig,
        manager: ProviderManager,
        member_ids: tuple[str, ...],
        policy: CombinedSyncPolicy,
        mode: ProviderMode = ProviderMode.PUSH,
    ) -> None:
        if not isinstance(manager, ProviderManager):
            raise ArgumentError(
                "combined provider requires a ProviderManager",
                parameter="manager",
                source="avui.data.CombinedProvider",
                context={"actual_type": type(manager).__name__},
            )
        if not isinstance(member_ids, tuple) or any(
            not isinstance(member, str) or not member for member in member_ids
        ):
            raise ArgumentError(
                "combined provider members must be non-empty strings",
                parameter="member_ids",
                source="avui.data.CombinedProvider",
            )
        if len(member_ids) < 2:
            raise ProviderError(
                ProviderState.CREATED,
                "configure (combined requires >= 2 members)",
                config.id,
            )
        if not isinstance(policy, CombinedSyncPolicy):
            raise ArgumentError(
                "combined provider policy must be a CombinedSyncPolicy",
                parameter="policy",
                source="avui.data.CombinedProvider",
                context={"actual_type": type(policy).__name__},
            )
        if not isinstance(mode, ProviderMode):
            raise ArgumentError(
                "combined provider mode must be a ProviderMode",
                parameter="mode",
                source="avui.data.CombinedProvider",
                context={"actual_type": type(mode).__name__},
            )
        selected = replace(config, mode=mode)
        if selected.default_merge == "append":
            selected = replace(selected, coalesce=CoalesceMode.NONE)
        super().__init__(selected)
        self._manager = manager
        self._member_ids = member_ids
        self._policy = policy
        self._subscriptions: list[int] = []
        self._latest: list[Any] = [_MISSING for _member in member_ids]
        self._produced_count = 0

    @property
    def member_ids(self) -> tuple[str, ...]:
        return self._member_ids

    @property
    def policy(self) -> CombinedSyncPolicy:
        return self._policy

    @property
    def produced_count(self) -> int:
        return self._produced_count

    def poll(self) -> PollResult:
        if self._policy is CombinedSyncPolicy.LATEST_ALL and not self._all_ready():
            return PollResult(no_sample=True)
        value = {
            member: None if latest is _MISSING else latest
            for member, latest in zip(self._member_ids, self._latest, strict=True)
        }
        return PollResult.good(value, self.config.default_merge != "append")

    def on_start(self) -> None:
        installed: list[int] = []
        try:
            for index, member in enumerate(self._member_ids):

                def accept(sample: Sample, selected: int = index) -> None:
                    self._on_member_sample(selected, sample)

                installed.append(self._manager.subscribe(member, accept))
        except Exception:
            for identifier in installed:
                self._manager.unsubscribe(identifier)
            raise
        self._subscriptions.extend(installed)

    def on_stop(self) -> None:
        for identifier in self._subscriptions:
            self._manager.unsubscribe(identifier)
        self._subscriptions.clear()

    def _all_ready(self) -> bool:
        return all(value is not _MISSING for value in self._latest)

    def _on_member_sample(self, member_index: int, sample: Sample) -> None:
        if self.state not in _OPERATIONAL_STATES:
            return
        self._latest[member_index] = sample.value
        self._produced_count += 1
        if self.mode is ProviderMode.PULL:
            return
        if self._policy is CombinedSyncPolicy.LATEST_ALL and not self._all_ready():
            return
        result = self.poll()
        result.metadata["trigger"] = self._member_ids[member_index]
        self._deliver(result)


__all__ = [
    "CombinedProvider",
    "CombinedSyncPolicy",
]
