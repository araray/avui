"""Runtime-only service contracts consumed by baseline widgets."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, Protocol, runtime_checkable

from avui.commands import valid_command_id
from avui.errors import ArgumentError


TextValidator = Callable[[str], str | None]
ItemRenderer = Callable[[dict[str, Any]], str]
MAX_ITEM_RENDERERS = 1024
MAX_ITEM_RENDERER_NAME_BYTES = 128
_MAX_UNSIGNED_64 = (1 << 64) - 1


class ItemRendererRegistry:
    """Closed registered-name callbacks for list and table item text."""

    MAX_RENDERERS = MAX_ITEM_RENDERERS
    MAX_NAME_BYTES = MAX_ITEM_RENDERER_NAME_BYTES

    def __init__(self) -> None:
        self._renderers: dict[str, ItemRenderer] = {}
        self._rejected = 0

    def _reject(self) -> None:
        self._rejected = min(_MAX_UNSIGNED_64, self._rejected + 1)

    def add(
        self,
        name: str,
        renderer: ItemRenderer,
        *,
        overwrite: bool = False,
    ) -> bool:
        if type(overwrite) is not bool:
            raise ArgumentError(
                "renderer overwrite flag must be a boolean",
                parameter="overwrite",
                source="avui.widget.ItemRendererRegistry.add",
            )
        if (
            type(name) is not str
            or len(name) > MAX_ITEM_RENDERER_NAME_BYTES
            or not valid_command_id(name)
            or not callable(renderer)
        ):
            self._reject()
            return False
        replacing = name in self._renderers
        if replacing and not overwrite:
            self._reject()
            return False
        if not replacing and len(self._renderers) >= MAX_ITEM_RENDERERS:
            self._reject()
            return False
        self._renderers[name] = renderer
        return True

    def lookup(self, name: str) -> ItemRenderer | None:
        if type(name) is not str:
            raise ArgumentError(
                "renderer name must be a string",
                parameter="name",
                source="avui.widget.ItemRendererRegistry.lookup",
            )
        if len(name) > MAX_ITEM_RENDERER_NAME_BYTES:
            return None
        return self._renderers.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._renderers))

    @property
    def size(self) -> int:
        return len(self._renderers)

    @property
    def rejected(self) -> int:
        return self._rejected


class TextValidatorRegistry:
    """Closed registered-name validation callbacks for editable text."""

    def __init__(self) -> None:
        self._validators: dict[str, TextValidator] = {}

    def add(
        self,
        name: str,
        validator: TextValidator,
        *,
        overwrite: bool = False,
    ) -> bool:
        if type(overwrite) is not bool:
            raise TypeError("validator overwrite flag must be a boolean")
        if not valid_command_id(name) or not callable(validator):
            return False
        if name in self._validators and not overwrite:
            return False
        self._validators[name] = validator
        return True

    def lookup(self, name: str) -> TextValidator | None:
        if not isinstance(name, str):
            raise TypeError("validator name must be a string")
        return self._validators.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._validators))


@runtime_checkable
class ClipboardService(Protocol):
    def write(self, text: str) -> bool: ...

    def read(self) -> str | None: ...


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
