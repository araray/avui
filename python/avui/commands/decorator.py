"""Command decorator compatibility import within the command package."""

from avui._command import (
    COMMAND_DECLARATIONS_ATTRIBUTE,
    CommandDeclaration,
    command,
    command_declarations,
)


__all__ = [
    "COMMAND_DECLARATIONS_ATTRIBUTE",
    "CommandDeclaration",
    "command",
    "command_declarations",
]
