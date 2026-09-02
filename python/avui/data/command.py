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

from avui.errors import CommandError
from avui.secrets import (
    SecretError,
    SecretProvider,
    SecretResolutionFailure,
    SecretResolutionLimits,
    SecretResolver,
)

from .execution import (
    DEFAULT_MAX_OUTPUT,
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
        if not isinstance(kind, CommandErrorKind):
            raise TypeError("command resolution error kind must be typed")
        if not isinstance(message, str) or not message:
            raise ValueError("command resolution error message must be non-empty")
        if not isinstance(secret_error, SecretError):
            raise TypeError("command resolution secret error must be typed")
        self.kind = kind
        self.secret_error = secret_error
        super().__init__(message)


def _text_tuple(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"command {name} must be a sequence of strings")
    selected = tuple(value)
    if not all(isinstance(item, str) for item in selected):
        raise TypeError(f"command {name} must contain only strings")
    if any("\x00" in item for item in selected):
        raise ValueError(f"command {name} must not contain NUL")
    return selected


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
        argv = _text_tuple(self.argv, "argv")
        if not isinstance(self.parser, ParserSpec):
            raise TypeError("command parser must be a ParserSpec")
        if not isinstance(self.redaction, RedactionPolicy):
            raise TypeError("command redaction must be a RedactionPolicy")
        if not isinstance(self.sandbox_hook, str) or (
            self.sandbox_hook and _SANDBOX_NAME.fullmatch(self.sandbox_hook) is None
        ):
            raise ValueError("command sandbox_hook must be a stable lowercase name")
        if type(self.max_parse_bytes) is not int or not (
            1 <= self.max_parse_bytes <= MAX_PARSE_BYTES
        ):
            raise ValueError(
                f"command max_parse_bytes must be in range 1..{MAX_PARSE_BYTES}"
            )
        if self.max_parallel is not None and (
            type(self.max_parallel) is not int or self.max_parallel <= 0
        ):
            raise ValueError("command max_parallel must be positive when declared")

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
            raise ValueError("cmd declaration resolves to empty argv")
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
        if not isinstance(self.execution, ExecSpec):
            raise TypeError("resolved command execution must be an ExecSpec")
        if not isinstance(self.redaction, RedactionPolicy):
            raise TypeError("resolved command redaction must be typed")


def _normalize_params(params: Mapping[str, str] | None) -> dict[str, str]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise CommandResolutionError(
            CommandErrorKind.PARAMETER,
            "command parameters must be a string mapping",
        )
    output: dict[str, str] = {}
    for name, value in params.items():
        if not isinstance(name, str) or not name or "\x00" in name:
            raise CommandResolutionError(
                CommandErrorKind.PARAMETER,
                "command parameter names must be non-empty NUL-free text",
            )
        if not isinstance(value, str) or "\x00" in value:
            raise CommandResolutionError(
                CommandErrorKind.PARAMETER,
                f"parameter {name!r} requires a NUL-free string value",
            )
        output[name] = value
    return output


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
            "resolved command string exceeds the runtime bound",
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
            raise CommandResolutionError(
                CommandErrorKind.PARAMETER if is_param else CommandErrorKind.SECRET,
                (
                    "unterminated '{params.' slot in command string"
                    if is_param
                    else "unterminated secret reference in command string"
                ),
                secret_error=(
                    SecretError.NONE if is_param else SecretError.INVALID_REFERENCE
                ),
            )
        if is_param:
            name = source[open_at + len(_PARAM_PREFIX) : close]
            if not name or name not in params:
                raise CommandResolutionError(
                    CommandErrorKind.PARAMETER,
                    f"missing value for parameter {name!r} "
                    "(no implicit empty-string substitution, AVUI-DAT-016)",
                )
            replacement = params[name]
        else:
            payload = source[open_at + len(_SECRET_PREFIX) : close]
            separator = payload.find("/")
            if separator <= 0 or separator + 1 >= len(payload):
                raise CommandResolutionError(
                    CommandErrorKind.SECRET,
                    "secret reference resolution failed: invalid-reference",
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
        raise TypeError("command resolution requires a CommandSpec")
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
        if not isinstance(self.poll, PollResult):
            raise TypeError("command run result requires a PollResult")
        if type(self.cancelled) is not bool:
            raise TypeError("command run cancellation flag must be boolean")
        if self.outcome is not None and not isinstance(self.outcome, ExecOutcome):
            raise TypeError("command run outcome must be typed or None")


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
            error=f"output exceeded max_output ({execution.max_output} bytes)",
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
        raise TypeError("run_command requires a CommandSpec")
    token = cancellation or ProcessCancellation()
    if not isinstance(token, ProcessCancellation):
        raise TypeError("run_command cancellation token has the wrong type")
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
            ExplicitValueStreamRedactor(
                resolved.redaction, encoding=spec.encoding
            )
            if stderr_log is not None
            else None
        )
    except ValueError:
        return CommandRunResult(
            PollResult.failure(
                "resolved values are not encodable under parser policy"
            )
        )

    def safe_stderr_log(chunk: bytes) -> None:
        assert stderr_log is not None and stderr_stream_redactor is not None
        selected = stderr_stream_redactor.push(chunk)
        if selected:
            stderr_log(selected)

    selected_execute = execute or run_process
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
        raise TypeError("run_command_async requires a CommandSpec")
    token = cancellation or ProcessCancellation()
    if not isinstance(token, ProcessCancellation):
        raise TypeError("run_command_async cancellation token has the wrong type")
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
            ExplicitValueStreamRedactor(
                resolved.redaction, encoding=spec.encoding
            )
            if stderr_log is not None
            else None
        )
    except ValueError:
        return CommandRunResult(
            PollResult.failure(
                "resolved values are not encodable under parser policy"
            )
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
                raw_result.duration_ms
                if isinstance(raw_result, ExecResult)
                else 0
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
        workers = max_workers or min(32, max(1, (os.cpu_count() or 1) * 2))
        pending = max_pending or workers * 4
        if type(workers) is not int or workers <= 0:
            raise ValueError("command executor max_workers must be positive")
        if type(pending) is not int or pending < workers:
            raise ValueError("command executor max_pending must cover all workers")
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
        if not self._capacity.acquire(blocking=False):
            return None
        token = cancellation or ProcessCancellation()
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
            raise TypeError("command executor shutdown flags must be booleans")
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
