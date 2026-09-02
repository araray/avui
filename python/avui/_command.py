"""Side-effect-free public metadata decorator for semantic commands."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from avui.errors import ArgumentError

if TYPE_CHECKING:
    from avui.commands.registry import ArgField, CommandExposure


P = ParamSpec("P")
R = TypeVar("R")
COMMAND_DECLARATIONS_ATTRIBUTE = "__avui_command_declarations__"


@dataclass(frozen=True, slots=True)
class CommandDeclaration:
    id: str
    title: str
    arg_schema: tuple[ArgField, ...]
    exposure: CommandExposure
    capabilities: tuple[str, ...]


def command(
    command_id: str,
    *,
    title: str = "",
    arg_schema: Sequence[ArgField] = (),
    exposure: CommandExposure | None = None,
    capabilities: Sequence[str] = (),
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Attach validated command metadata without registering or running it."""

    from avui.commands.registry import (
        ArgField,
        CommandExposure,
        valid_capability_id,
        valid_command_id,
    )

    if not valid_command_id(command_id):
        raise ArgumentError(
            "command id must be a lowercase dotted identifier",
            parameter="command_id",
            source="avui.command",
        )
    if not isinstance(title, str):
        raise ArgumentError(
            "command title must be text",
            parameter="title",
            source="avui.command",
        )
    if isinstance(arg_schema, (str, bytes)) or any(
        not isinstance(field, ArgField) for field in arg_schema
    ):
        raise ArgumentError(
            "command arg_schema must contain ArgField values",
            parameter="arg_schema",
            source="avui.command",
        )
    selected_exposure = CommandExposure() if exposure is None else exposure
    if not isinstance(selected_exposure, CommandExposure):
        raise ArgumentError(
            "command exposure must be a CommandExposure or None",
            parameter="exposure",
            source="avui.command",
        )
    if isinstance(capabilities, (str, bytes)):
        raise ArgumentError(
            "command capabilities must be a sequence",
            parameter="capabilities",
            source="avui.command",
        )
    selected_capabilities = tuple(capabilities)
    if len(selected_capabilities) > 64 or any(
        not valid_capability_id(item) for item in selected_capabilities
    ):
        raise ArgumentError(
            "command capabilities contain an invalid capability id",
            parameter="capabilities",
            source="avui.command",
        )
    declaration = CommandDeclaration(
        command_id,
        title or command_id,
        tuple(arg_schema),
        selected_exposure,
        selected_capabilities,
    )

    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        if not callable(function):
            raise ArgumentError(
                "command decorator target must be callable",
                parameter="function",
                source="avui.command.decorate",
            )
        existing = getattr(function, COMMAND_DECLARATIONS_ATTRIBUTE, ())
        if not isinstance(existing, tuple) or any(
            not isinstance(item, CommandDeclaration) for item in existing
        ):
            raise ArgumentError(
                "command decorator metadata was corrupted",
                parameter=COMMAND_DECLARATIONS_ATTRIBUTE,
                source="avui.command.decorate",
                remediation=(
                    "Remove application mutation of AVUI command metadata and "
                    "redeclare the command."
                ),
            )
        if any(item.id == command_id for item in existing):
            raise ArgumentError(
                f"command {command_id!r} is declared more than once",
                parameter="command_id",
                context={"command_id": command_id},
                source="avui.command.decorate",
            )
        setattr(
            function,
            COMMAND_DECLARATIONS_ATTRIBUTE,
            (*existing, declaration),
        )
        return function

    return decorate


def command_declarations(function: object) -> tuple[CommandDeclaration, ...]:
    """Return immutable metadata collected on a decorated callable."""

    declarations = getattr(function, COMMAND_DECLARATIONS_ATTRIBUTE, ())
    if not isinstance(declarations, tuple) or any(
        not isinstance(item, CommandDeclaration) for item in declarations
    ):
        raise ArgumentError(
            "command decorator metadata was corrupted",
            parameter=COMMAND_DECLARATIONS_ATTRIBUTE,
            source="avui.command_declarations",
            remediation=(
                "Remove application mutation of AVUI command metadata and "
                "redeclare the command."
            ),
        )
    return declarations


__all__ = [
    "COMMAND_DECLARATIONS_ATTRIBUTE",
    "CommandDeclaration",
    "command",
    "command_declarations",
]
