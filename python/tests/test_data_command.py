"""Resolved command, parser, and bounded-worker conformance."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import Future
from dataclasses import replace
import sys
import threading
from typing import cast

import pytest

from avui import ArgumentError
from avui.data.command import (
    CommandErrorKind,
    CommandExecutor,
    CommandResolutionError,
    CommandRunResult,
    CommandSpec,
    CommandTask,
    ResolvedCommand,
    resolve_command,
    run_command,
)
from avui.data.execution import (
    ExecOutcome,
    ExecResult,
    ExecSpec,
    ProcessCancellation,
    SandboxHookRegistry,
    StderrDisposition,
    shlex_quote,
)
from avui.data.parsers import ParserSpec
from avui.data.redaction import REDACTION_MASK, RedactionPolicy
from avui.secrets import (
    SecretError,
    SecretProbeResult,
    SecretProvider,
    SecretResult,
)


class MapSecrets(SecretProvider):
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], SecretResult] = {}
        self.calls: Counter[tuple[str, str]] = Counter()
        self.threads: list[str] = []

    def resolve(self, provider: str, path: str) -> SecretResult:
        self.threads.append(threading.current_thread().name)
        key = (provider, path)
        self.calls[key] += 1
        return self.values.get(key, SecretResult.failure(SecretError.NOT_FOUND))

    def configured_providers(self) -> tuple[str, ...]:
        return ("vault",)

    def probe(self, provider: str) -> SecretProbeResult:
        return SecretProbeResult.reachable_result()


def _exited(
    stdout: bytes = b"",
    *,
    code: int = 0,
    stderr: bytes = b"",
    duration_ms: int = 7,
) -> ExecResult:
    return ExecResult(
        ExecOutcome.EXITED,
        exit_code=code,
        stdout_bytes=stdout,
        stderr_head=stderr,
        duration_ms=duration_ms,
    )


def test_command_declarations_validate_all_three_execution_forms() -> None:
    argv = CommandSpec(("printf", "a b"))
    assert argv.argv == ("printf", "a b") and not argv.shell
    cmd = CommandSpec.from_cmd("printf 'a b'")
    assert cmd.argv == ("printf", "a b")
    shell = CommandSpec.from_shell("printf hi | tr a-z A-Z")
    assert shell.shell and not shell.argv
    with pytest.raises(CommandResolutionError):
        resolve_command(argv, cast(dict[str, str], {"bad": 3}))
    with pytest.raises((TypeError, ValueError)):
        CommandSpec(())
    with pytest.raises((TypeError, ValueError)):
        CommandSpec(("x",), sandbox_hook="Bad_Name")
    with pytest.raises(TypeError):
        cast(dict[str, object], argv.parser.options)["mutated"] = True


def test_command_public_boundary_is_structured_bounded_and_side_effect_free() -> None:
    with pytest.raises(ArgumentError) as bad_parallel:
        CommandSpec(("echo",), max_parallel=2**32)
    assert bad_parallel.value.context == {
        "maximum": 2**32 - 1,
        "minimum": 1,
        "parameter": "max_parallel",
        "source": "avui.data.CommandSpec",
    }
    with pytest.raises(ArgumentError):
        CommandSpec(("echo",), sandbox_hook="x" * 257)
    with pytest.raises(ArgumentError) as argv_limit:
        CommandSpec(tuple("x" for _ in range(4_097)))
    assert argv_limit.value.context["maximum_items"] == 4_096
    with pytest.raises(ArgumentError):
        CommandResolutionError(cast(CommandErrorKind, "parameter"), "bad")
    with pytest.raises(ArgumentError):
        ResolvedCommand(cast(ExecSpec, object()), RedactionPolicy())
    with pytest.raises(ArgumentError):
        CommandRunResult(cast(object, object()))  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        CommandTask(
            cast(Future[CommandRunResult], object()),
            ProcessCancellation(),
        )
    with pytest.raises(CommandResolutionError):
        resolve_command(
            CommandSpec(("echo",)),
            {f"parameter-{index}": "value" for index in range(257)},
        )

    for workers, pending in ((0, 1), (257, 257), (2, 1), (1, 65_537)):
        with pytest.raises(ArgumentError):
            CommandExecutor(workers, pending)

    executor = CommandExecutor(1, 1)
    try:
        with pytest.raises(ArgumentError) as invalid_submit:
            executor.submit(
                CommandSpec(("echo",)),
                sandbox_hooks=object(),  # type: ignore[arg-type]
            )
        assert invalid_submit.value.context == {
            "parameter": "sandbox_hooks",
            "source": "avui.data.CommandExecutor.submit",
        }
        assert executor.active == 0
    finally:
        executor.shutdown()

    class FalseyExecutor:
        def __bool__(self) -> bool:
            return False

        def __call__(self, *_args: object) -> ExecResult:
            return _exited(b"selected\n")

    result = run_command(CommandSpec(("echo",)), execute=FalseyExecutor())
    assert result.poll.value == [{"line": "selected"}]


def test_argv_parameters_are_one_element_and_insertions_are_nonrecursive() -> None:
    spec = CommandSpec(
        (
            "/fake",
            "{params.query}",
            "prefix-{params.reference}",
        )
    )
    resolved = resolve_command(
        spec,
        {
            "query": "spaces ; $(unsafe) *",
            "reference": "{params.query}-${secret:vault/path}",
        },
    )
    assert resolved.execution.argv == (
        "/fake",
        "spaces ; $(unsafe) *",
        "prefix-{params.query}-${secret:vault/path}",
    )


def test_missing_and_invalid_parameters_fail_without_execution() -> None:
    spec = CommandSpec(("/fake", "{params.user}"))
    executed = False

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: object,
        _stderr: object,
    ) -> ExecResult:
        nonlocal executed
        executed = True
        return _exited()

    missing = run_command(spec, execute=execute)
    assert not missing.poll.ok and missing.poll.metadata["param_error"] is True
    assert "user" in missing.poll.error and not executed
    with pytest.raises(CommandResolutionError) as invalid:
        resolve_command(spec, cast(dict[str, str], {"user": 3}))
    assert invalid.value.kind is CommandErrorKind.PARAMETER


def test_shell_parameters_and_secrets_are_quoted_exactly_once() -> None:
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("a'b; echo unsafe")
    spec = CommandSpec.from_shell(
        "tool --token ${secret:vault/token} --query {params.q}"
    )
    resolved = resolve_command(
        spec,
        {"q": "x y"},
        secret_provider=secrets,
    )
    assert resolved.execution.shell_command == (
        "tool --token "
        + shlex_quote("a'b; echo unsafe")
        + " --query "
        + shlex_quote("x y")
    )
    assert resolved.execution.shell_quoted


def test_secrets_resolve_once_at_point_of_use_and_never_rescan() -> None:
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("s3cr3t-token")
    secrets.values[("vault", "directory")] = SecretResult.success("private-dir")
    secrets.values[("vault", "shaped")] = SecretResult.success(
        "{params.q}-${secret:other/path}"
    )
    spec = CommandSpec(
        (
            "/fake",
            "token=${secret:vault/token}",
            "${secret:vault/token}",
            "${secret:vault/shaped}",
        ),
        cwd="/tmp/${secret:vault/directory}",
        env={"TOKEN": "${secret:vault/token}"},
    )
    resolved = resolve_command(spec, {"q": "two words"}, secret_provider=secrets)
    assert resolved.execution.argv[1:] == (
        "token=s3cr3t-token",
        "s3cr3t-token",
        "{params.q}-${secret:other/path}",
    )
    assert resolved.execution.cwd == "/tmp/private-dir"
    assert resolved.execution.env["TOKEN"] == "s3cr3t-token"
    assert secrets.calls[("vault", "token")] == 1
    assert secrets.calls[("other", "path")] == 0


def test_missing_secret_is_typed_value_free_and_never_executes() -> None:
    spec = CommandSpec(("/fake", "${secret:vault/token}"))
    executed = False

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: object,
        _stderr: object,
    ) -> ExecResult:
        nonlocal executed
        executed = True
        return _exited()

    result = run_command(spec, execute=execute)
    assert not result.poll.ok and not executed
    assert result.poll.metadata["secret_error"] == "provider-unavailable"
    assert result.poll.error == (
        "secret reference resolution failed: provider-unavailable"
    )


def test_output_is_redacted_before_jsonl_parse_and_errors_are_safe() -> None:
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("s3cr3t-token")
    spec = CommandSpec(
        ("/fake", "${secret:vault/token}"),
        parser=ParserSpec("jsonl"),
    )

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: object,
        _stderr: object,
    ) -> ExecResult:
        return _exited(
            b'{"echo":"s3cr3t-token","s3cr3t-token":"ok"}\n',
            code=2,
            stderr=b"token=s3cr3t-token\x1b]52;c;attack\x07",
        )

    result = run_command(
        spec,
        secret_provider=secrets,
        execute=execute,
    )
    assert not result.poll.ok
    assert result.poll.exit_code == 2 and result.poll.duration_ms == 7
    assert result.poll.metadata["stderr_head"] == f"token={REDACTION_MASK}"
    recorded = repr((result.poll.value, result.poll.metadata, result.poll.error))
    assert "s3cr3t-token" not in recorded


def test_logged_stderr_is_redacted_across_chunks_before_sink_delivery() -> None:
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("s3cr3t-token")
    logged: list[bytes] = []

    def execute(
        _spec: ExecSpec,
        _token: ProcessCancellation,
        _stdout: object,
        stderr: object,
    ) -> ExecResult:
        assert callable(stderr)
        stderr(b"prefix-s3")
        stderr(b"cr3t-token-suffix")
        return _exited(b"ok\n")

    result = run_command(
        CommandSpec(
            ("/fake", "${secret:vault/token}"),
            stderr_mode=StderrDisposition.LOG,
        ),
        secret_provider=secrets,
        stderr_log=logged.append,
        execute=execute,
    )
    assert result.poll.ok
    output = b"".join(logged).decode()
    assert output == f"prefix-{REDACTION_MASK}-suffix"
    assert "s3cr3t-token" not in output


def test_successful_process_returns_parsed_records_and_accounting() -> None:
    spec = CommandSpec(
        ("/fake",),
        parser=ParserSpec("jsonl"),
    )
    result = run_command(
        spec,
        execute=lambda *_: _exited(b'{"a":1}\nbad\n{"a":2}\n'),
    )
    assert result.poll.ok
    assert result.poll.value == [
        {"a": 1},
        {"_error": "jsonl: malformed line", "_raw": "bad"},
        {"a": 2},
    ]
    assert result.poll.malformed == 1
    assert result.poll.metadata["records"] == 3


def test_parser_run_error_turns_an_ok_exit_into_a_failure() -> None:
    spec = CommandSpec(
        ("/fake",),
        parser=ParserSpec("jsonl", {"strict": True}),
    )
    result = run_command(spec, execute=lambda *_: _exited(b"bad\n"))
    assert not result.poll.ok
    assert result.poll.error == "jsonl: malformed line under strict mode"
    assert result.poll.metadata["outcome"] == "exited"


def test_faulty_execution_callback_is_contained_and_rebounded() -> None:
    invalid = run_command(
        CommandSpec(("/fake",)), execute=lambda *_: cast(ExecResult, 3)
    )
    assert not invalid.poll.ok
    assert invalid.poll.error == "process execution callback returned an invalid result"

    overflow = run_command(
        CommandSpec(("/fake",), max_output=4),
        execute=lambda *_: _exited(b"123456789"),
    )
    assert not overflow.poll.ok
    assert overflow.outcome is ExecOutcome.TRUNCATED
    assert overflow.poll.metadata["truncated"] is True

    hostile = run_command(
        CommandSpec(("/fake",)),
        execute=lambda *_: replace(
            _exited(code=2), error="bad\x1b]52;c;payload\x07 end"
        ),
    )
    assert hostile.poll.error == "bad end"


def test_sandbox_hook_receives_resolved_spec_and_use_is_recorded() -> None:
    hooks = SandboxHookRegistry()
    seen: list[ExecSpec] = []

    def wrap(spec: ExecSpec) -> ExecSpec:
        seen.append(spec)
        return replace(spec, argv=(sys.executable, "-c", "print('wrapped')"))

    hooks.register("wrapper", wrap)
    spec = CommandSpec(("/fake", "{params.q}"), sandbox_hook="wrapper")
    executed: list[ExecSpec] = []

    def execute(
        selected: ExecSpec,
        _token: ProcessCancellation,
        _stdout: object,
        _stderr: object,
    ) -> ExecResult:
        executed.append(selected)
        return _exited(b"value\n")

    result = run_command(
        spec,
        {"q": "one element"},
        sandbox_hooks=hooks,
        execute=execute,
    )
    assert result.poll.ok
    assert seen[0].argv == ("/fake", "one element")
    assert executed[0].argv[0] == sys.executable
    assert result.poll.metadata["sandbox_hook"] == "wrapper"

    missing = run_command(spec, {"q": "x"}, execute=execute)
    assert not missing.poll.ok and not missing.cancelled
    assert missing.outcome is ExecOutcome.SPAWN_FAILED


def test_strict_invalid_stderr_remains_a_total_safe_diagnostic() -> None:
    spec = CommandSpec(("/fake",), errors="strict")
    result = run_command(
        spec,
        execute=lambda *_: _exited(code=3, stderr=b"bad\xffstderr"),
    )
    assert not result.poll.ok
    assert result.poll.metadata["stderr_head"] == "bad�stderr"


def test_command_executor_owns_resolution_and_is_bounded_and_cancellable() -> None:
    executor = CommandExecutor(max_workers=1, max_pending=1)
    secrets = MapSecrets()
    secrets.values[("vault", "token")] = SecretResult.success("value")
    started = threading.Event()
    release = threading.Event()

    def execute(
        _spec: ExecSpec,
        token: ProcessCancellation,
        _stdout: object,
        _stderr: object,
    ) -> ExecResult:
        started.set()
        while not token.requested and not release.wait(0.01):
            pass
        return ExecResult(
            ExecOutcome.CANCELLED if token.requested else ExecOutcome.EXITED,
            exit_code=None if token.requested else 0,
        )

    task = executor.submit(
        CommandSpec(("/fake", "${secret:vault/token}")),
        secret_provider=secrets,
        execute=execute,
    )
    assert task is not None and started.wait(2)
    assert executor.submit(CommandSpec(("/fake",))) is None
    assert secrets.threads and secrets.threads[0].startswith("avui-command")
    task.cancel()
    result = task.future.result(timeout=5)
    assert result.cancelled and result.outcome is ExecOutcome.CANCELLED
    executor.shutdown(cancel=True)
    assert executor.active == 0
    assert executor.submit(CommandSpec(("/fake",))) is None


def test_real_command_runs_through_resolution_execution_and_parser() -> None:
    spec = CommandSpec(
        (
            sys.executable,
            "-c",
            "import sys;sys.stdout.write(sys.argv[1]+'\\n')",
            "{params.value}",
        )
    )
    result = run_command(spec, {"value": "spaces ; are literal"})
    assert result.poll.ok
    assert result.poll.value == [{"line": "spaces ; are literal"}]
    assert result.poll.exit_code == 0
