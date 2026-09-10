"""Resolved command execution and parser integration (AVUI-DAT-012..016/020)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
import os
import re
import signal
import threading
from types import MappingProxyType

from avui.errors import ArgumentError, CommandError
from avui.i18n import Argument
from avui.secrets import (
    SecretError,
    SecretProvider,
    SecretResolutionFailure,
    SecretResolutionLimits,
    SecretResolver,
)

from .execution import (
    DEFAULT_MAX_OUTPUT,
    MAX_EXEC_MS,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    ProcessCancellation,
    SandboxHookError,
    SandboxHookRegistry,
    StderrDisposition,
    StderrLogSink,
    run_process,
    run_process_async,
    shlex_quote,
    shlex_split,
)
from .messages import translate
from .models import JsonObject
from .parsers import (
    DEFAULT_MAX_PARSE_BYTES,
    MAX_PARSE_BYTES,
    ParserPipeline,
    ParserSpec,
    RecordParser,
    sanitize_for_parsing,
)
from .provider import PollResult
from .redaction import ExplicitValueStreamRedactor, RedactionPolicy, Redactor


_PARAM_PREFIX = "{params."
_SECRET_PREFIX = "${secret:"
_SANDBOX_NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_MAX_COMMAND_TEXT_BYTES = 16 * 1024
_MAX_SANDBOX_HOOK_BYTES = 256
_MAX_PARALLEL = 2**32 - 1
_MAX_COMMAND_WORKERS = 256
_MAX_COMMAND_PENDING = 65_536
_MAX_COMMAND_ARGV_ITEMS = 4_096
_MAX_COMMAND_DECLARATION_BYTES = 16 * 1024 * 1024
_MAX_COMMAND_PARAMS = 256
_MAX_COMMAND_PARAMETER_NAME_BYTES = 256
_MAX_COMMAND_PARAMETER_VALUE_BYTES = 1024 * 1024
_MAX_COMMAND_PARAMETER_TOTAL_BYTES = 16 * 1024 * 1024


def _command_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _valid_bounded_text(value: object, maximum: int) -> bool:
    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    try:
        return len(value.encode("utf-8")) <= maximum
    except UnicodeEncodeError:
        return False


def _validate_resolution_arguments(
    timeout_ms: object,
    secret_provider: object,
    secret_limits: object,
    source: str,
) -> None:
    if type(timeout_ms) is not int or not 0 <= timeout_ms <= MAX_EXEC_MS:
        raise _command_argument(
            "command timeout must be a non-negative int64 duration",
            "timeout_ms",
            source,
            context={"minimum": 0, "maximum": MAX_EXEC_MS},
        )
    if secret_provider is not None and not isinstance(secret_provider, SecretProvider):
        raise _command_argument(
            "command secret provider has the wrong type",
            "secret_provider",
            source,
        )
    if not isinstance(secret_limits, SecretResolutionLimits):
        raise _command_argument(
            "command secret limits have the wrong type",
            "secret_limits",
            source,
        )


def _validate_run_services(
    sandbox_hooks: object,
    stderr_log: object,
    source: str,
    *,
    execute: object | None = None,
) -> None:
    if sandbox_hooks is not None and not isinstance(sandbox_hooks, SandboxHookRegistry):
        raise _command_argument(
            "command sandbox hook registry has the wrong type",
            "sandbox_hooks",
            source,
        )
    if stderr_log is not None and not callable(stderr_log):
        raise _command_argument(
            "command stderr log sink must be callable or None",
            "stderr_log",
            source,
        )
    if execute is not None and not callable(execute):
        raise _command_argument(
            "command execute callback must be callable or None",
            "execute",
            source,
        )


class CommandErrorKind(str, Enum):
    PARAMETER = "parameter"
    SECRET = "secret"
    TEMPLATE = "template"
    SANDBOX = "sandbox"
    INTERNAL = "internal"


class CommandResolutionError(CommandError):
    def __init__(
        self,
        kind: CommandErrorKind,
        message: str,
        *,
        secret_error: SecretError = SecretError.NONE,
    ) -> None:
        source = "avui.data.CommandResolutionError"
        if not isinstance(kind, CommandErrorKind):
            raise _command_argument(
                "command resolution error kind must be typed",
                "kind",
                source,
            )
        if not _valid_bounded_text(message, _MAX_COMMAND_TEXT_BYTES):
            raise _command_argument(
                "command resolution error message must be bounded non-empty text",
                "message",
                source,
                context={"maximum_utf8_bytes": _MAX_COMMAND_TEXT_BYTES},
            )
        if not isinstance(secret_error, SecretError):
            raise _command_argument(
                "command resolution secret error must be typed",
                "secret_error",
                source,
            )
        self.kind = kind
        self.secret_error = secret_error
        super().__init__(message)


def _text_tuple(value: object, name: str, source: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _command_argument(
            f"command {name} must be a sequence of strings",
            name,
            source,
        )
    selected: list[str] = []
    bytes_used = 0
    try:
        for index, item in enumerate(value):
            if index >= _MAX_COMMAND_ARGV_ITEMS:
                raise _command_argument(
                    f"command {name} exceeds its item bound",
                    name,
                    source,
                    context={"maximum_items": _MAX_COMMAND_ARGV_ITEMS},
                )
            if not isinstance(item, str):
                raise _command_argument(
                    f"command {name} must contain only strings",
                    name,
                    source,
                    context={"index": index},
                )
            if "\x00" in item:
                raise _command_argument(
                    f"command {name} must not contain NUL",
                    name,
                    source,
                    context={"index": index},
                )
            try:
                bytes_used += len(item.encode("utf-8"))
            except UnicodeEncodeError as error:
                raise _command_argument(
                    f"command {name} must contain valid Unicode text",
                    name,
                    source,
                    context={"index": index},
                ) from error
            if bytes_used > _MAX_COMMAND_DECLARATION_BYTES:
                raise _command_argument(
                    f"command {name} exceeds its byte bound",
                    name,
                    source,
                    context={"maximum_utf8_bytes": _MAX_COMMAND_DECLARATION_BYTES},
                )
            selected.append(item)
    except ArgumentError:
        raise
    except Exception as error:
        raise _command_argument(
            f"command {name} sequence could not be read",
            name,
            source,
        ) from error
    return tuple(selected)


@dataclass(frozen=True, slots=True)
class CommandSpec:
    argv: tuple[str, ...] = ()
    shell: bool = False
    shell_command: str = ""
    cwd: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    env_clear: bool = False
    max_output: int = DEFAULT_MAX_OUTPUT
    stderr_mode: StderrDisposition = StderrDisposition.CAPTURE
    ok_exit_codes: tuple[int, ...] = (0,)
    kill_signal: int = signal.SIGTERM
    kill_grace_ms: int = 2_000
    parser: ParserSpec = ParserSpec()
    encoding: str = "utf-8"
    errors: str = "replace"
    tab_width: int = 8
    max_parse_bytes: int = DEFAULT_MAX_PARSE_BYTES
    sandbox_hook: str = ""
    redaction: RedactionPolicy = RedactionPolicy()
    max_parallel: int | None = None

    def __post_init__(self) -> None:
        source = "avui.data.CommandSpec"
        argv = _text_tuple(self.argv, "argv", source)
        if not isinstance(self.parser, ParserSpec):
            raise _command_argument(
                "command parser must be a ParserSpec", "parser", source
            )
        if not isinstance(self.redaction, RedactionPolicy):
            raise _command_argument(
                "command redaction must be a RedactionPolicy",
                "redaction",
                source,
            )
        if not isinstance(self.sandbox_hook, str) or (
            self.sandbox_hook
            and (
                len(self.sandbox_hook) > _MAX_SANDBOX_HOOK_BYTES
                or _SANDBOX_NAME.fullmatch(self.sandbox_hook) is None
            )
        ):
            raise _command_argument(
                "command sandbox_hook must be a bounded stable lowercase name",
                "sandbox_hook",
                source,
                context={"maximum_utf8_bytes": _MAX_SANDBOX_HOOK_BYTES},
            )
        if type(self.max_parse_bytes) is not int or not (
            1 <= self.max_parse_bytes <= MAX_PARSE_BYTES
        ):
            raise _command_argument(
                "command max_parse_bytes is outside its supported range",
                "max_parse_bytes",
                source,
                context={"minimum": 1, "maximum": MAX_PARSE_BYTES},
            )
        if self.max_parallel is not None and (
            type(self.max_parallel) is not int
            or not 1 <= self.max_parallel <= _MAX_PARALLEL
        ):
            raise _command_argument(
                "command max_parallel is outside its supported range",
                "max_parallel",
                source,
                context={"minimum": 1, "maximum": _MAX_PARALLEL},
            )

        # ExecSpec owns the common closed execution declaration and performs
        # its defensive copy/validation. Placeholders remain inert text here.
        execution = ExecSpec(
            argv=argv,
            shell=self.shell,
            shell_command=self.shell_command,
            cwd=self.cwd,
            env=self.env,
            env_clear=self.env_clear,
            max_output=self.max_output,
            stderr_mode=self.stderr_mode,
            ok_exit_codes=self.ok_exit_codes,
            kill_signal=self.kill_signal,
            kill_grace_ms=self.kill_grace_ms,
        )
        # Declaration-time parser/codec/tab validation. No bytes are consumed.
        ParserPipeline(
            self.parser,
            encoding=self.encoding,
            errors=self.errors,
            tab_width=self.tab_width,
            max_bytes=self.max_parse_bytes,
        )
        RecordParser.create(self.parser)
        object.__setattr__(self, "argv", execution.argv)
        object.__setattr__(self, "shell", execution.shell)
        object.__setattr__(self, "shell_command", execution.shell_command)
        object.__setattr__(self, "cwd", execution.cwd)
        object.__setattr__(self, "env", MappingProxyType(dict(execution.env)))
        object.__setattr__(self, "env_clear", execution.env_clear)
        object.__setattr__(self, "max_output", execution.max_output)
        object.__setattr__(self, "stderr_mode", execution.stderr_mode)
        object.__setattr__(self, "ok_exit_codes", execution.ok_exit_codes)
        object.__setattr__(self, "kill_signal", execution.kill_signal)
        object.__setattr__(self, "kill_grace_ms", execution.kill_grace_ms)

    @classmethod
    def from_cmd(
        cls,
        command: str,
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        env_clear: bool = False,
        max_output: int = DEFAULT_MAX_OUTPUT,
        stderr_mode: StderrDisposition = StderrDisposition.CAPTURE,
        ok_exit_codes: tuple[int, ...] = (0,),
        kill_signal: int = signal.SIGTERM,
        kill_grace_ms: int = 2_000,
        parser: ParserSpec = ParserSpec(),
        encoding: str = "utf-8",
        errors: str = "replace",
        tab_width: int = 8,
        max_parse_bytes: int = DEFAULT_MAX_PARSE_BYTES,
        sandbox_hook: str = "",
        redaction: RedactionPolicy = RedactionPolicy(),
        max_parallel: int | None = None,
    ) -> CommandSpec:
        argv = shlex_split(command)
        if not argv:
            raise _command_argument(
                "cmd declaration resolves to empty argv",
                "command",
                "avui.data.CommandSpec.from_cmd",
            )
        return cls(
            argv=argv,
            cwd=cwd,
            env={} if env is None else env,
            env_clear=env_clear,
            max_output=max_output,
            stderr_mode=stderr_mode,
            ok_exit_codes=ok_exit_codes,
            kill_signal=kill_signal,
            kill_grace_ms=kill_grace_ms,
            parser=parser,
            encoding=encoding,
            errors=errors,
            tab_width=tab_width,
            max_parse_bytes=max_parse_bytes,
            sandbox_hook=sandbox_hook,
            redaction=redaction,
            max_parallel=max_parallel,
        )

    @classmethod
    def from_shell(
        cls,
        command: str,
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        env_clear: bool = False,
        max_output: int = DEFAULT_MAX_OUTPUT,
        stderr_mode: StderrDisposition = StderrDisposition.CAPTURE,
        ok_exit_codes: tuple[int, ...] = (0,),
        kill_signal: int = signal.SIGTERM,
        kill_grace_ms: int = 2_000,
        parser: ParserSpec = ParserSpec(),
        encoding: str = "utf-8",
        errors: str = "replace",
        tab_width: int = 8,
        max_parse_bytes: int = DEFAULT_MAX_PARSE_BYTES,
        sandbox_hook: str = "",
        redaction: RedactionPolicy = RedactionPolicy(),
        max_parallel: int | None = None,
    ) -> CommandSpec:
        return cls(
            shell=True,
            shell_command=command,
            cwd=cwd,
            env={} if env is None else env,
            env_clear=env_clear,
            max_output=max_output,
            stderr_mode=stderr_mode,
            ok_exit_codes=ok_exit_codes,
            kill_signal=kill_signal,
            kill_grace_ms=kill_grace_ms,
            parser=parser,
            encoding=encoding,
            errors=errors,
            tab_width=tab_width,
            max_parse_bytes=max_parse_bytes,
            sandbox_hook=sandbox_hook,
            redaction=redaction,
            max_parallel=max_parallel,
        )


@dataclass(frozen=True, slots=True)
class ResolvedCommand:
    execution: ExecSpec
    redaction: RedactionPolicy

    def __post_init__(self) -> None:
        source = "avui.data.ResolvedCommand"
        if not isinstance(self.execution, ExecSpec):
            raise _command_argument(
                "resolved command execution must be an ExecSpec",
                "execution",
                source,
            )
        if not isinstance(self.redaction, RedactionPolicy):
            raise _command_argument(
                "resolved command redaction must be typed",
                "redaction",
                source,
            )


def _normalize_params(params: Mapping[str, str] | None) -> dict[str, str]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise CommandResolutionError(
            CommandErrorKind.PARAMETER,
            "command parameters must be a string mapping",
        )
    output: dict[str, str] = {}
    total_bytes = 0
    try:
        for index, (name, value) in enumerate(params.items()):
            if index >= _MAX_COMMAND_PARAMS:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    "command parameters exceed the 256-entry bound",
                )
            if not isinstance(name, str) or not name or "\x00" in name:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    "command parameter names must be non-empty NUL-free text",
                )
            name_bytes = _utf8_bytes(name)
            if name_bytes is None or name_bytes > _MAX_COMMAND_PARAMETER_NAME_BYTES:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    "command parameter name exceeds its UTF-8 byte bound",
                )
            if not isinstance(value, str) or "\x00" in value:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    f"parameter {name!r} requires a NUL-free string value",
                )
            value_bytes = _utf8_bytes(value)
            if value_bytes is None or value_bytes > _MAX_COMMAND_PARAMETER_VALUE_BYTES:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    f"parameter {name!r} exceeds its UTF-8 byte bound",
                )
            total_bytes += name_bytes + value_bytes
            if total_bytes > _MAX_COMMAND_PARAMETER_TOTAL_BYTES:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    "command parameters exceed their aggregate byte bound",
                )
            output[name] = value
    except CommandResolutionError:
        raise
    except Exception as error:
        raise CommandResolutionError(
            CommandErrorKind.PARAMETER,
            "command parameters could not be read safely",
        ) from error
    return output


def _validated_parameter_update(
    params: Mapping[str, str],
    name: object,
    value: object,
    *,
    source: str,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> dict[str, str]:
    """Return one bounded, owned parameter-map update or fail atomically."""

    if not isinstance(name, str) or not name or "\x00" in name:
        raise _command_argument(
            "command parameter name must be non-empty NUL-free text",
            "name",
            source,
            address=address,
            context=context,
        )
    name_bytes = _utf8_bytes(name)
    if name_bytes is None:
        raise _command_argument(
            "command parameter name must contain valid Unicode text",
            "name",
            source,
            address=address,
            context=context,
        )
    if name_bytes > _MAX_COMMAND_PARAMETER_NAME_BYTES:
        raise _command_argument(
            "command parameter name exceeds its UTF-8 byte bound",
            "name",
            source,
            address=address,
            context={
                **dict(context or {}),
                "maximum_utf8_bytes": _MAX_COMMAND_PARAMETER_NAME_BYTES,
            },
        )
    if not isinstance(value, str) or "\x00" in value:
        raise _command_argument(
            "command parameter value must be NUL-free text",
            "value",
            source,
            address=address,
            context=context,
        )
    value_bytes = _utf8_bytes(value)
    if value_bytes is None:
        raise _command_argument(
            "command parameter value must contain valid Unicode text",
            "value",
            source,
            address=address,
            context=context,
        )
    if value_bytes > _MAX_COMMAND_PARAMETER_VALUE_BYTES:
        raise _command_argument(
            "command parameter value exceeds its UTF-8 byte bound",
            "value",
            source,
            address=address,
            context={
                **dict(context or {}),
                "maximum_utf8_bytes": _MAX_COMMAND_PARAMETER_VALUE_BYTES,
            },
        )
    if name not in params and len(params) >= _MAX_COMMAND_PARAMS:
        raise _command_argument(
            "command parameters exceed the 256-entry bound",
            "name",
            source,
            address=address,
            context={
                **dict(context or {}),
                "maximum_items": _MAX_COMMAND_PARAMS,
            },
        )

    total_bytes = name_bytes + value_bytes
    for existing_name, existing_value in params.items():
        if existing_name == name:
            continue
        total_bytes += len(existing_name.encode("utf-8"))
        total_bytes += len(existing_value.encode("utf-8"))
        if total_bytes > _MAX_COMMAND_PARAMETER_TOTAL_BYTES:
            break
    if total_bytes > _MAX_COMMAND_PARAMETER_TOTAL_BYTES:
        raise _command_argument(
            "command parameters exceed their aggregate byte bound",
            "value",
            source,
            address=address,
            context={
                **dict(context or {}),
                "maximum_utf8_bytes": _MAX_COMMAND_PARAMETER_TOTAL_BYTES,
            },
        )

    selected = dict(params)
    selected[name] = value
    return selected


def _utf8_bytes(value: str) -> int | None:
    try:
        return len(value.encode("utf-8", "strict"))
    except UnicodeEncodeError:
        return None


def _append_template(output: str, value: str, limit: int) -> str:
    current = _utf8_bytes(output)
    added = _utf8_bytes(value)
    if current is None or added is None or added > limit or current > limit - added:
        raise CommandResolutionError(
            CommandErrorKind.TEMPLATE,
            translate("data.command.template_bound"),
        )
    return output + value


def _resolve_template_text(
    source: str,
    params: Mapping[str, str],
    *,
    shell_quote: bool,
    resolver: SecretResolver,
) -> tuple[str, bool]:
    output = ""
    position = 0
    quoted = False
    limit = resolver.limits.max_output_bytes
    while True:
        param_open = source.find(_PARAM_PREFIX, position)
        secret_open = source.find(_SECRET_PREFIX, position)
        candidates = [value for value in (param_open, secret_open) if value >= 0]
        if not candidates:
            return _append_template(output, source[position:], limit), quoted
        open_at = min(candidates)
        is_param = param_open == open_at
        output = _append_template(output, source[position:open_at], limit)
        close = source.find("}", open_at)
        if close < 0:
            if is_param:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    translate("data.command.param_slot_unterminated"),
                    secret_error=SecretError.NONE,
                )
            raise CommandResolutionError(
                CommandErrorKind.SECRET,
                translate("data.command.secret_slot_unterminated"),
                secret_error=SecretError.INVALID_REFERENCE,
            )
        if is_param:
            name = source[open_at + len(_PARAM_PREFIX) : close]
            if not name or name not in params:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    translate(
                        "data.command.param_missing",
                        {"name": Argument.text(repr(name))},
                    ),
                )
            replacement = params[name]
        else:
            payload = source[open_at + len(_SECRET_PREFIX) : close]
            separator = payload.find("/")
            if separator <= 0 or separator + 1 >= len(payload):
                raise CommandResolutionError(
                    CommandErrorKind.SECRET,
                    translate(
                        "secrets.resolution.failed",
                        {"kind": Argument.text(SecretError.INVALID_REFERENCE.value)},
                    ),
                    secret_error=SecretError.INVALID_REFERENCE,
                )
            try:
                replacement = resolver.resolve_reference(
                    payload[:separator], payload[separator + 1 :]
                )
            except SecretResolutionFailure as error:
                raise CommandResolutionError(
                    CommandErrorKind.SECRET,
                    str(error),
                    secret_error=error.detail.kind,
                ) from error
        if shell_quote:
            replacement = shlex_quote(replacement)
            quoted = True
        output = _append_template(output, replacement, limit)
        # Advance in the original declaration. Inserted values are never
        # rescanned, preserving non-recursive interpolation.
        position = close + 1


def resolve_command(
    spec: CommandSpec,
    params: Mapping[str, str] | None = None,
    *,
    timeout_ms: int = 30_000,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
) -> ResolvedCommand:
    if not isinstance(spec, CommandSpec):
        raise _command_argument(
            "command resolution requires a CommandSpec",
            "spec",
            "avui.data.resolve_command",
        )
    _validate_resolution_arguments(
        timeout_ms,
        secret_provider,
        secret_limits,
        "avui.data.resolve_command",
    )
    selected_params = _normalize_params(params)
    resolver = SecretResolver(secret_provider, secret_limits)
    cwd, _ = _resolve_template_text(spec.cwd, {}, shell_quote=False, resolver=resolver)
    environment: dict[str, str] = {}
    for name, value in spec.env.items():
        environment[name], _ = _resolve_template_text(
            value, {}, shell_quote=False, resolver=resolver
        )
    quoted = False
    if spec.shell:
        shell_command, quoted = _resolve_template_text(
            spec.shell_command,
            selected_params,
            shell_quote=True,
            resolver=resolver,
        )
        execution = ExecSpec(
            shell=True,
            shell_command=shell_command,
            shell_quoted=quoted,
            cwd=cwd,
            env=environment,
            env_clear=spec.env_clear,
            max_output=spec.max_output,
            stderr_mode=spec.stderr_mode,
            ok_exit_codes=spec.ok_exit_codes,
            timeout_ms=timeout_ms,
            kill_signal=spec.kill_signal,
            kill_grace_ms=spec.kill_grace_ms,
        )
    else:
        resolved_argv: list[str] = []
        for element in spec.argv:
            resolved, _ = _resolve_template_text(
                element,
                selected_params,
                shell_quote=False,
                resolver=resolver,
            )
            resolved_argv.append(resolved)
        execution = ExecSpec(
            tuple(resolved_argv),
            cwd=cwd,
            env=environment,
            env_clear=spec.env_clear,
            max_output=spec.max_output,
            stderr_mode=spec.stderr_mode,
            ok_exit_codes=spec.ok_exit_codes,
            timeout_ms=timeout_ms,
            kill_signal=spec.kill_signal,
            kill_grace_ms=spec.kill_grace_ms,
        )
    return ResolvedCommand(
        execution,
        spec.redaction.with_secret_values(resolver.resolved_values),
    )


CommandExecFn = Callable[
    [
        ExecSpec,
        ProcessCancellation,
        Callable[[bytes], None] | None,
        StderrLogSink | None,
    ],
    ExecResult,
]


@dataclass(frozen=True, slots=True)
class CommandRunResult:
    poll: PollResult
    cancelled: bool = False
    outcome: ExecOutcome | None = None

    def __post_init__(self) -> None:
        source = "avui.data.CommandRunResult"
        if not isinstance(self.poll, PollResult):
            raise _command_argument(
                "command run result requires a PollResult", "poll", source
            )
        if type(self.cancelled) is not bool:
            raise _command_argument(
                "command run cancellation flag must be boolean",
                "cancelled",
                source,
            )
        if self.outcome is not None and not isinstance(self.outcome, ExecOutcome):
            raise _command_argument(
                "command run outcome must be typed or None",
                "outcome",
                source,
            )


def _resolution_failure(error: CommandResolutionError) -> CommandRunResult:
    metadata: dict[str, object] = {}
    if error.kind is CommandErrorKind.SECRET:
        metadata["secret_error"] = (
            SecretError.INTERNAL
            if error.secret_error is SecretError.NONE
            else error.secret_error
        ).value
    elif error.kind is CommandErrorKind.PARAMETER:
        metadata["param_error"] = True
    else:
        metadata["template_error"] = True
    return CommandRunResult(PollResult(ok=False, error=str(error), metadata=metadata))


def _finalize_command_result(
    spec: CommandSpec,
    execution: ExecSpec,
    redactor: Redactor,
    stream_redactor: ExplicitValueStreamRedactor,
    raw_result: object,
    token: ProcessCancellation,
) -> CommandRunResult:
    if not isinstance(raw_result, ExecResult):
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback returned an invalid result",
        )
    elif len(raw_result.stdout_bytes) > execution.max_output:
        raw_result = ExecResult(
            ExecOutcome.TRUNCATED,
            stdout_bytes=raw_result.stdout_bytes[: execution.max_output],
            stderr_head=raw_result.stderr_head,
            duration_ms=raw_result.duration_ms,
            error=translate(
                "data.command.output_exceeded",
                {"max_output": Argument.number(execution.max_output)},
            ),
        )
    if token.requested and raw_result.outcome is not ExecOutcome.CANCELLED:
        raw_result = ExecResult(
            ExecOutcome.CANCELLED,
            duration_ms=raw_result.duration_ms,
            error="execution cancelled",
        )

    stdout = stream_redactor.push(raw_result.stdout_bytes)
    stdout += stream_redactor.finish()
    pipeline = ParserPipeline(
        spec.parser,
        encoding=spec.encoding,
        errors=spec.errors,
        tab_width=spec.tab_width,
        max_bytes=spec.max_parse_bytes,
    )
    pipeline.feed_bytes(stdout)
    parsed = pipeline.finish()

    records: list[JsonObject] = []
    for record in parsed.records:
        selected = redactor.redact_explicit(record)
        if not isinstance(selected, dict):
            raise AssertionError("record redaction changed object shape")
        records.append(selected)
    metadata: dict[str, object] = {"records": len(records)}
    if parsed.skipped:
        metadata["skipped"] = parsed.skipped
    if parsed.short_rows:
        metadata["short_rows"] = parsed.short_rows
    if execution.shell:
        metadata["shell"] = True
        if execution.shell_quoted:
            metadata["shell_quoted"] = True
    if spec.sandbox_hook:
        metadata["sandbox_hook"] = spec.sandbox_hook
    if raw_result.outcome is ExecOutcome.EXITED:
        exit_code = raw_result.exit_code
    else:
        exit_code = None
    exited_ok = raw_result.ok(execution)
    if exited_ok and not parsed.run_error:
        return CommandRunResult(
            PollResult(
                value=records,
                exit_code=exit_code,
                duration_ms=raw_result.duration_ms,
                malformed=parsed.malformed,
                metadata=metadata,
            ),
            outcome=raw_result.outcome,
        )

    metadata["outcome"] = raw_result.outcome.value
    if raw_result.term_signal is not None:
        metadata["signal"] = raw_result.term_signal
    if raw_result.outcome is ExecOutcome.TRUNCATED:
        metadata["truncated"] = True
    if raw_result.stderr_head:
        try:
            stderr = sanitize_for_parsing(
                raw_result.stderr_head,
                encoding=spec.encoding,
                errors=spec.errors,
                tab_width=spec.tab_width,
            )
        except UnicodeDecodeError:
            stderr = sanitize_for_parsing(
                raw_result.stderr_head,
                encoding=spec.encoding,
                errors="replace",
                tab_width=spec.tab_width,
            )
        metadata["stderr_head"] = redactor.redact_text(stderr)
    error_message = (
        parsed.error
        if parsed.run_error
        else raw_result.error or f"exit {raw_result.exit_code}"
    )
    error_message = sanitize_for_parsing(error_message, tab_width=spec.tab_width)
    return CommandRunResult(
        PollResult(
            ok=False,
            error=redactor.redact_text(error_message),
            exit_code=exit_code,
            duration_ms=raw_result.duration_ms,
            malformed=parsed.malformed,
            metadata=metadata,
        ),
        cancelled=raw_result.outcome is ExecOutcome.CANCELLED,
        outcome=raw_result.outcome,
    )


def run_command(
    spec: CommandSpec,
    params: Mapping[str, str] | None = None,
    *,
    timeout_ms: int = 30_000,
    cancellation: ProcessCancellation | None = None,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
    sandbox_hooks: SandboxHookRegistry | None = None,
    stderr_log: StderrLogSink | None = None,
    execute: CommandExecFn | None = None,
) -> CommandRunResult:
    """Resolve, supervise, redact, and parse one command on a worker context."""

    if not isinstance(spec, CommandSpec):
        raise _command_argument(
            "run_command requires a CommandSpec",
            "spec",
            "avui.data.run_command",
        )
    if cancellation is not None and not isinstance(cancellation, ProcessCancellation):
        raise _command_argument(
            "run_command cancellation token has the wrong type",
            "cancellation",
            "avui.data.run_command",
        )
    _validate_resolution_arguments(
        timeout_ms,
        secret_provider,
        secret_limits,
        "avui.data.run_command",
    )
    _validate_run_services(
        sandbox_hooks,
        stderr_log,
        "avui.data.run_command",
        execute=execute,
    )
    token = ProcessCancellation() if cancellation is None else cancellation
    if token.requested:
        return CommandRunResult(PollResult(no_sample=True), True, ExecOutcome.CANCELLED)
    try:
        resolved = resolve_command(
            spec,
            params,
            timeout_ms=timeout_ms,
            secret_provider=secret_provider,
            secret_limits=secret_limits,
        )
    except CommandResolutionError as error:
        return _resolution_failure(error)
    redactor = Redactor(resolved.redaction)
    execution = resolved.execution
    if token.requested:
        return CommandRunResult(PollResult(no_sample=True), True, ExecOutcome.CANCELLED)
    if spec.sandbox_hook:
        if sandbox_hooks is None:
            return CommandRunResult(
                PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): "
                    "hook registry unavailable",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
        try:
            execution = sandbox_hooks.apply(spec.sandbox_hook, execution)
        except SandboxHookError:
            return CommandRunResult(
                PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): internal",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
    try:
        stream_redactor = ExplicitValueStreamRedactor(
            resolved.redaction, encoding=spec.encoding
        )
        stderr_stream_redactor = (
            ExplicitValueStreamRedactor(resolved.redaction, encoding=spec.encoding)
            if stderr_log is not None
            else None
        )
    except ValueError:
        return CommandRunResult(
            PollResult.failure("resolved values are not encodable under parser policy")
        )

    def safe_stderr_log(chunk: bytes) -> None:
        assert stderr_log is not None and stderr_stream_redactor is not None
        selected = stderr_stream_redactor.push(chunk)
        if selected:
            stderr_log(selected)

    selected_execute = run_process if execute is None else execute
    try:
        raw_result = selected_execute(
            execution,
            token,
            None,
            safe_stderr_log if stderr_log is not None else None,
        )
    except BaseException:
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback failed: internal",
        )
    if stderr_log is not None and stderr_stream_redactor is not None:
        try:
            tail = stderr_stream_redactor.finish()
            if tail:
                stderr_log(tail)
        except BaseException:
            raw_result = ExecResult(
                ExecOutcome.SPAWN_FAILED,
                duration_ms=raw_result.duration_ms,
                error="stderr log sink failed: internal",
            )
    return _finalize_command_result(
        spec,
        execution,
        redactor,
        stream_redactor,
        raw_result,
        token,
    )


async def run_command_async(
    spec: CommandSpec,
    params: Mapping[str, str] | None = None,
    *,
    timeout_ms: int = 30_000,
    cancellation: ProcessCancellation | None = None,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
    sandbox_hooks: SandboxHookRegistry | None = None,
    stderr_log: StderrLogSink | None = None,
) -> CommandRunResult:
    """Resolve, supervise, redact, and parse one command in its asyncio scope."""

    if not isinstance(spec, CommandSpec):
        raise _command_argument(
            "run_command_async requires a CommandSpec",
            "spec",
            "avui.data.run_command_async",
        )
    if cancellation is not None and not isinstance(cancellation, ProcessCancellation):
        raise _command_argument(
            "run_command_async cancellation token has the wrong type",
            "cancellation",
            "avui.data.run_command_async",
        )
    _validate_resolution_arguments(
        timeout_ms,
        secret_provider,
        secret_limits,
        "avui.data.run_command_async",
    )
    _validate_run_services(
        sandbox_hooks,
        stderr_log,
        "avui.data.run_command_async",
    )
    token = ProcessCancellation() if cancellation is None else cancellation
    if token.requested:
        return CommandRunResult(PollResult(no_sample=True), True, ExecOutcome.CANCELLED)
    try:
        resolved = resolve_command(
            spec,
            params,
            timeout_ms=timeout_ms,
            secret_provider=secret_provider,
            secret_limits=secret_limits,
        )
    except CommandResolutionError as error:
        return _resolution_failure(error)
    redactor = Redactor(resolved.redaction)
    execution = resolved.execution
    if token.requested:
        return CommandRunResult(PollResult(no_sample=True), True, ExecOutcome.CANCELLED)
    if spec.sandbox_hook:
        if sandbox_hooks is None:
            return CommandRunResult(
                PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): "
                    "hook registry unavailable",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
        try:
            execution = sandbox_hooks.apply(spec.sandbox_hook, execution)
        except SandboxHookError:
            return CommandRunResult(
                PollResult(
                    ok=False,
                    error=f"spawn-failed (sandbox hook {spec.sandbox_hook!r}): internal",
                    metadata={"sandbox_hook": spec.sandbox_hook},
                ),
                outcome=ExecOutcome.SPAWN_FAILED,
            )
    try:
        stream_redactor = ExplicitValueStreamRedactor(
            resolved.redaction, encoding=spec.encoding
        )
        stderr_stream_redactor = (
            ExplicitValueStreamRedactor(resolved.redaction, encoding=spec.encoding)
            if stderr_log is not None
            else None
        )
    except ValueError:
        return CommandRunResult(
            PollResult.failure("resolved values are not encodable under parser policy")
        )

    def safe_stderr_log(chunk: bytes) -> None:
        assert stderr_log is not None and stderr_stream_redactor is not None
        selected = stderr_stream_redactor.push(chunk)
        if selected:
            stderr_log(selected)

    try:
        raw_result: object = await run_process_async(
            execution,
            token,
            None,
            safe_stderr_log if stderr_log is not None else None,
        )
    except asyncio.CancelledError:
        token.request()
        raise
    except BaseException:
        raw_result = ExecResult(
            ExecOutcome.SPAWN_FAILED,
            error="process execution callback failed: internal",
        )
    if stderr_log is not None and stderr_stream_redactor is not None:
        try:
            tail = stderr_stream_redactor.finish()
            if tail:
                stderr_log(tail)
        except BaseException:
            duration_ms = (
                raw_result.duration_ms if isinstance(raw_result, ExecResult) else 0
            )
            raw_result = ExecResult(
                ExecOutcome.SPAWN_FAILED,
                duration_ms=duration_ms,
                error="stderr log sink failed: internal",
            )
    return _finalize_command_result(
        spec,
        execution,
        redactor,
        stream_redactor,
        raw_result,
        token,
    )


@dataclass(frozen=True, slots=True)
class CommandTask:
    future: Future[CommandRunResult]
    cancellation: ProcessCancellation

    def __post_init__(self) -> None:
        source = "avui.data.CommandTask"
        if not isinstance(self.future, Future):
            raise _command_argument(
                "command task future must be a concurrent Future",
                "future",
                source,
            )
        if not isinstance(self.cancellation, ProcessCancellation):
            raise _command_argument(
                "command task cancellation must be a ProcessCancellation",
                "cancellation",
                source,
            )

    def cancel(self) -> None:
        self.cancellation.request()


class CommandExecutor:
    """Bounded pool owning resolution, secret lookup, execution, and parsing."""

    __slots__ = (
        "_active",
        "_capacity",
        "_lock",
        "_pool",
        "_shutdown",
        "max_pending",
        "max_workers",
    )

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        source = "avui.data.CommandExecutor"
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        if type(workers) is not int or not 1 <= workers <= _MAX_COMMAND_WORKERS:
            raise _command_argument(
                "command executor max_workers is outside its supported range",
                "max_workers",
                source,
                context={"minimum": 1, "maximum": _MAX_COMMAND_WORKERS},
            )
        pending = workers * 4 if max_pending is None else max_pending
        if type(pending) is not int or not workers <= pending <= _MAX_COMMAND_PENDING:
            raise _command_argument(
                "command executor max_pending is outside its supported range",
                "max_pending",
                source,
                context={"minimum": workers, "maximum": _MAX_COMMAND_PENDING},
            )
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="avui-command"
        )
        self._capacity = threading.BoundedSemaphore(pending)
        self._lock = threading.RLock()
        self._active: dict[Future[CommandRunResult], ProcessCancellation] = {}
        self._shutdown = False

    def submit(
        self,
        spec: CommandSpec,
        params: Mapping[str, str] | None = None,
        *,
        timeout_ms: int = 30_000,
        cancellation: ProcessCancellation | None = None,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        sandbox_hooks: SandboxHookRegistry | None = None,
        stderr_log: StderrLogSink | None = None,
        execute: CommandExecFn | None = None,
    ) -> CommandTask | None:
        source = "avui.data.CommandExecutor.submit"
        if not isinstance(spec, CommandSpec):
            raise _command_argument(
                "command executor submit requires a CommandSpec",
                "spec",
                source,
            )
        if cancellation is not None and not isinstance(
            cancellation, ProcessCancellation
        ):
            raise _command_argument(
                "command executor cancellation token has the wrong type",
                "cancellation",
                source,
            )
        _validate_resolution_arguments(
            timeout_ms,
            secret_provider,
            secret_limits,
            source,
        )
        _validate_run_services(
            sandbox_hooks,
            stderr_log,
            source,
            execute=execute,
        )
        if not self._capacity.acquire(blocking=False):
            return None
        token = ProcessCancellation() if cancellation is None else cancellation
        with self._lock:
            if self._shutdown:
                self._capacity.release()
                return None
            try:
                future = self._pool.submit(
                    run_command,
                    spec,
                    params,
                    timeout_ms=timeout_ms,
                    cancellation=token,
                    secret_provider=secret_provider,
                    secret_limits=secret_limits,
                    sandbox_hooks=sandbox_hooks,
                    stderr_log=stderr_log,
                    execute=execute,
                )
            except RuntimeError:
                self._capacity.release()
                return None
            self._active[future] = token

        def completed(selected: Future[CommandRunResult]) -> None:
            with self._lock:
                self._active.pop(selected, None)
            self._capacity.release()

        future.add_done_callback(completed)
        return CommandTask(future, token)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def shutdown(self, *, wait: bool = True, cancel: bool = True) -> None:
        if type(wait) is not bool or type(cancel) is not bool:
            parameter = "wait" if type(wait) is not bool else "cancel"
            raise _command_argument(
                "command executor shutdown flags must be booleans",
                parameter,
                "avui.data.CommandExecutor.shutdown",
            )
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            tokens = tuple(self._active.values())
        if cancel:
            for token in tokens:
                token.request()
        self._pool.shutdown(wait=wait, cancel_futures=True)


__all__ = [
    "CommandErrorKind",
    "CommandExecFn",
    "CommandExecutor",
    "CommandResolutionError",
    "CommandRunResult",
    "CommandSpec",
    "CommandTask",
    "ResolvedCommand",
    "resolve_command",
    "run_command",
]
