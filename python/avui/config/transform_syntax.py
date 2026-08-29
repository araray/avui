"""Configuration-facing validation for the shared value-transform grammar."""

from __future__ import annotations

from dataclasses import dataclass

from avui.data.transform_expression import (
    TransformCompileError,
    TransformGrammarLimits,
    compile_transform_expression,
)


@dataclass(frozen=True, slots=True)
class TransformSyntaxResult:
    ok: bool
    message: str = ""
    position: int = 0


def validate_transform_syntax(
    source: str, max_source_chars: int = 512, max_nodes: int = 64
) -> TransformSyntaxResult:
    """Recognize the safe shared grammar without evaluating the expression."""

    if not isinstance(source, str):
        raise TypeError("transform syntax source must be a string")
    try:
        compile_transform_expression(
            source,
            TransformGrammarLimits(
                max_source_chars=max_source_chars,
                max_nodes=max_nodes,
            ),
        )
    except TransformCompileError as error:
        return TransformSyntaxResult(False, error.message, error.position)
    return TransformSyntaxResult(True)


__all__ = ["TransformSyntaxResult", "validate_transform_syntax"]
