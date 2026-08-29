"""Runtime-only service contracts consumed by baseline widgets."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ConfirmationRequest:
    owner_id: str
    prompt: str
    command: str
    args: dict[str, Any]

    def __post_init__(self) -> None:
        for name in ("owner_id", "prompt", "command"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"confirmation request {name} must be a string")
        if not self.owner_id or not self.prompt or not self.command:
            raise ValueError("confirmation owner, prompt, and command must be non-empty")
        if not isinstance(self.args, dict):
            raise TypeError("confirmation arguments must be an object")
        if any(not isinstance(key, str) for key in self.args):
            raise ValueError("confirmation argument keys must be strings")
        copied = deepcopy(self.args)
        try:
            json.dumps(copied, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("confirmation arguments must be exact JSON") from error
        object.__setattr__(self, "args", copied)


ConfirmationResolution = Callable[[bool], None]


@runtime_checkable
class ModalConfirmationService(Protocol):
    def request(
        self,
        request: ConfirmationRequest,
        resolution: ConfirmationResolution,
    ) -> bool: ...

    def cancel(self, owner_id: str) -> bool: ...
