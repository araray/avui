"""Static determinism gate over the AVUI test suites (AVUI-TEST-059).

Row text: "The test suites MUST contain no wall-clock sleeps and no
ambient-clock reads for assertions: every wait is drain-driven
(AVUI-TEST-043), predicate-driven (virtual advance), or clock-driven.
The rule MUST be enforced as a TEST-019-class static local gate
reporting each finding with a remediation."

Two rules scan python/tests and cpp/tests:

* wall-clock-sleep — ``time.sleep``/``asyncio.sleep`` with a nonzero
  argument (Python AST) or ``std::this_thread::sleep_for`` (C++ lexical
  scan) outside a deadline-guarded polling loop.
* ambient-clock-read — ``time.monotonic``/``time.time``/
  ``datetime.now`` (Python) or ``steady_clock::now``/
  ``system_clock::now``/``clock_gettime`` (C++) outside the sanctioned
  deadline idioms: a bound assigned to a deadline-named variable, a
  guard comparison inside a loop, or a C++ epoch nonce
  (``time_since_epoch``) feeding a unique temporary path.

The gate prints every finding with its remediation and fails only on
unregistered findings or register count drift, so a new violation in a
registered file still fails; each REGISTER entry carries the owning
reason for its accepted group. Bounds of static analysis: only direct
API spellings are matched, so aliased wrappers (for example a local
``r_now()`` around ``steady_clock::now``) and Python subprocess
scenario payloads inside string literals are out of scope; C++ child
scenario programs are separate files and are registered instead.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PYTHON_TESTS = _REPO_ROOT / "python" / "tests"
_CPP_TESTS = _REPO_ROOT / "cpp" / "tests"

_REMEDIATIONS = {
    "wall-clock-sleep": (
        "Replace with drain-driven settle (AVUI-TEST-043), "
        "predicate-driven wait_until, or virtual-clock advance; real "
        "subprocess/OS waits belong in the register with the owning "
        "requirement."
    ),
    "ambient-clock-read": (
        "Assert on virtual-clock time or runtime counters; ambient "
        "reads are sanctioned only as deadline bounds in guarded loops."
    ),
}

# (repo-relative path, rule) -> (expected finding count, owning reason).
# Counts are re-checked by the gate, so a new violation inside a
# registered file still fails; a fully remediated file demands removal of
# its entry.
_REGISTER: dict[tuple[str, str], tuple[int, str]] = {
    ("cpp/tests/backend/emergency_helper_main.cpp", "wall-clock-sleep"): (
        1,
        "Child scenario program: the 30 s stall simulates the stuck "
        "teardown the emergency watchdog must abandon.",
    ),
    ("cpp/tests/backend/perf_workload.hpp", "ambient-clock-read"): (
        3,
        "Benchmark workload measures real warm-up and frame latency by "
        "design (AVUI-TEST-050 bench protocol).",
    ),
    ("cpp/tests/backend/test_exit_matrix.cpp", "ambient-clock-read"): (
        12,
        "Elapsed-budget assertions on real shutdown and terminal-restore "
        "timing against the AVUI-REL-015 ceilings.",
    ),
    ("cpp/tests/backend/test_exit_matrix.cpp", "wall-clock-sleep"): (
        1,
        "Shutdown thread sleeps 100 ms to provoke shutdown during the "
        "stuck-wait state (subject under test).",
    ),
    ("cpp/tests/backend/test_terminal_recovery.cpp", "ambient-clock-read"): (
        2,
        "Watchdog rescue elapsed is measured against a generous "
        "real-time ceiling.",
    ),
    ("cpp/tests/backend/test_terminal_recovery.cpp", "wall-clock-sleep"): (
        1,
        "PTY drain helper polls with a 3 ms sleep between nonblocking "
        "reads.",
    ),
    ("cpp/tests/backend/test_windows_conpty.cpp", "wall-clock-sleep"): (
        1,
        "Verifies the sentinel is absent one real second after host close "
        "(AVUI-TEST-048 visible-terminal scenarios).",
    ),
    ("cpp/tests/drain_until.hpp", "wall-clock-sleep"): (
        1,
        "The writer yields only on an idle queue while waiting for real "
        "worker and filesystem completion, with a 15 s deadlock guard.",
    ),
    ("cpp/tests/test_runtime_session.cpp", "wall-clock-sleep"): (
        1,
        "Strict descriptor interception waits for the reader thread to "
        "post its lifecycle event, bounded by 200 polls.",
    ),
    ("cpp/tests/data/exec_test_helper.cpp", "wall-clock-sleep"): (
        4,
        "Child scenario program: sentinel delays and the 30 s hold are "
        "the process behaviors under test.",
    ),
    ("cpp/tests/data/test_data_command.cpp", "wall-clock-sleep"): (
        11,
        "Provider threads park on cancel flags and fixed waits let real "
        "retry backoff elapse (subject under test).",
    ),
    ("cpp/tests/data/test_data_exec.cpp", "wall-clock-sleep"): (
        2,
        "Cancellation and timeout windows on real child processes, plus "
        "sentinel-absence after kill grace.",
    ),
    ("cpp/tests/data/test_data_providers.cpp", "wall-clock-sleep"): (
        7,
        "Provider threads park on cancellation and serialization flags "
        "with 1 ms sleeps.",
    ),
    ("cpp/tests/host/host_child_main.cpp", "wall-clock-sleep"): (
        2,
        "Child scenario program: report-loop pacing and the 60 s park "
        "are the subject under test.",
    ),
    ("cpp/tests/host/test_host_process.cpp", "wall-clock-sleep"): (
        1,
        "Gives the transport reaper thread 100 ms before the external "
        "waitpid ownership probe.",
    ),
    ("cpp/tests/test_embedding_runtime.cpp", "wall-clock-sleep"): (
        3,
        "Worker lambdas park or delay so thread-identity assertions "
        "observe real scheduling.",
    ),
    ("cpp/tests/widgets/test_markdown_view.cpp", "ambient-clock-read"): (
        2,
        "Flood-render performance budget assertion "
        "(EXPECT_LT elapsed, 30 s).",
    ),
    ("python/tests/cpu_worker_fixture.py", "wall-clock-sleep"): (
        1,
        "CPU-worker child program parks in its work loop (child "
        "scenario, subject under test).",
    ),
    ("python/tests/property/_harness.py", "ambient-clock-read"): (
        1,
        "Property harness seeds its wall-time case budget; the bound "
        "compare governs the run length.",
    ),
    ("python/tests/test_app_notify_dialog.py", "wall-clock-sleep"): (
        6,
        "Async predicate polls yield via real asyncio.sleep, bounded by "
        "asyncio.timeout wrappers.",
    ),
    ("python/tests/test_backend_posix_terminal.py", "ambient-clock-read"): (
        2,
        "Terminal profile discovery latency measured against a real "
        "budget (AVUI-TEST-048).",
    ),
    ("python/tests/test_backend_windows_conpty.py", "wall-clock-sleep"): (
        1,
        "Verifies the sentinel is absent one real second after host "
        "close (AVUI-TEST-048).",
    ),
    ("python/tests/test_data_command_stream.py", "wall-clock-sleep"): (
        3,
        "Stream-generation threads park on cancellation tokens before "
        "publishing.",
    ),
    ("python/tests/test_data_execution.py", "wall-clock-sleep"): (
        4,
        "Cancellation and timeout windows on real processes and "
        "sentinel-absence after kill grace.",
    ),
    ("python/tests/test_data_file.py", "wall-clock-sleep"): (
        1,
        "Waits for real filesystem event delivery between watcher "
        "drains.",
    ),
    ("python/tests/test_data_provider.py", "wall-clock-sleep"): (
        4,
        "Provider acquire paths sleep before resolving; thread parks "
        "await cancellation.",
    ),
    ("python/tests/test_data_windows_execution.py", "wall-clock-sleep"): (
        3,
        "Supervisor startup polls plus sentinel-absence after "
        "process-tree teardown.",
    ),
    ("python/tests/test_public_application.py", "wall-clock-sleep"): (
        13,
        "Command-tree teardown sentinel waits and async settle polls "
        "across application lifecycle tests.",
    ),
    ("python/tests/test_runtime_cpu_workers.py", "wall-clock-sleep"): (
        5,
        "CPU-worker queue ordering and cancellation windows await real "
        "worker progress.",
    ),
    ("python/tests/test_runtime_diagnostics.py", "wall-clock-sleep"): (
        1,
        "Polls a real blocking worker's start signal before the census "
        "assertions.",
    ),
    ("python/tests/test_runtime_worker_progress_deadlines.py", "wall-clock-sleep"): (
        6,
        "Abandonment and late-result windows await real worker "
        "deadlines after cancellation.",
    ),
    ("python/tests/test_runtime_workers.py", "wall-clock-sleep"): (
        19,
        "Worker lifecycle tests poll and park on real thread "
        "completion across the suite.",
    ),
    ("python/tests/test_testing_soak.py", "ambient-clock-read"): (
        2,
        "DeadlineWatchdog construction uses real monotonic deadlines "
        "far in the future (AVUI-TEST-052 soak watchdog).",
    ),
    ("python/tests/test_testing_soak.py", "wall-clock-sleep"): (
        3,
        "Soak watchdog polls on a real interval to prove firing and "
        "non-firing behavior (AVUI-TEST-052).",
    ),
    ("python/tests/test_widgets_markdown_view.py", "ambient-clock-read"): (
        2,
        "Flood-render performance budget assertion (elapsed < 30 s).",
    ),
}

_AMBIENT_TIME = frozenset(
    {
        "time",
        "monotonic",
        "monotonic_ns",
        "perf_counter",
        "perf_counter_ns",
        "process_time",
        "process_time_ns",
    }
)
_BARE_AMBIENT = _AMBIENT_TIME - {"time"}
_DEADLINE_NAMES = ("deadline", "limit", "budget", "expiry", "expires")


def _label(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _is_ambient_call(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Name):
        return node.func.id in _BARE_AMBIENT
    label = _label(node.func)
    if label is None:
        return False
    module, name = label.split(".", 1)
    if module == "time" and name in _AMBIENT_TIME:
        return True
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "now"
        and isinstance(node.func.value, ast.Name | ast.Attribute)
        and getattr(node.func.value, "id", getattr(node.func.value, "attr", None))
        == "datetime"
    )


def _sleep_argument(node: ast.Call) -> float | int | str | None:
    label = _label(node.func)
    if label not in ("time.sleep", "asyncio.sleep") or not node.args:
        return None
    argument = node.args[0]
    if isinstance(argument, ast.Constant) and isinstance(argument.value, (int, float)):
        return argument.value
    return "dynamic"


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parent: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return parent


def _enclosing_loop(node: ast.AST, parent: dict[ast.AST, ast.AST]) -> ast.AST | None:
    current: ast.AST = node
    while current in parent:
        current = parent[current]
        if isinstance(current, ast.While | ast.For | ast.AsyncFor):
            return current
    return None


def _loop_is_guarded(loop: ast.AST, parent: dict[ast.AST, ast.AST]) -> bool:
    return any(
        isinstance(sub, ast.Compare)
        and any(
            _is_ambient_call(call)
            for call in ast.walk(sub)
            if isinstance(call, ast.Call)
        )
        for sub in ast.walk(loop)
    )


def _in_deadline_assign(node: ast.AST, parent: dict[ast.AST, ast.AST]) -> bool:
    current: ast.AST = node
    while current in parent:
        current = parent[current]
        if isinstance(current, ast.Assign):
            return any(
                isinstance(target, ast.Name)
                and any(seed in target.id.lower() for seed in _DEADLINE_NAMES)
                for target in current.targets
            )
    return False


def _in_guard_compare(node: ast.AST, parent: dict[ast.AST, ast.AST]) -> bool:
    current: ast.AST = node
    while current in parent:
        current = parent[current]
        if isinstance(current, ast.Compare):
            return _enclosing_loop(current, parent) is not None
    return False


def _analyze_python_source(text: str) -> list[tuple[int, str, str]]:
    tree = ast.parse(text)
    parent = _parents(tree)
    findings: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        duration = _sleep_argument(node)
        if duration is not None and duration != 0:
            loop = _enclosing_loop(node, parent)
            if loop is None or not _loop_is_guarded(loop, parent):
                findings.append((node.lineno, "wall-clock-sleep", f"sleep({duration})"))
        if _is_ambient_call(node):
            if not _in_deadline_assign(node, parent) and not _in_guard_compare(
                node, parent
            ):
                label = _label(node.func) or "datetime.now()"
                findings.append((node.lineno, "ambient-clock-read", label))
    return findings


_CPP_SLEEP = re.compile(r"std::this_thread::sleep_for")
_CPP_READ = re.compile(
    r"std::chrono::steady_clock::now|clock_gettime|std::chrono::system_clock::now"
)
_CPP_DEADLINE_NAME = re.compile(r"\b\w*(?:deadline|limit|budget|expiry)\w*\b")
_CPP_ASSIGN = re.compile(r"(?:const\s+)?(?:auto\s+)?([A-Za-z_]\w*)\s*=\s*(?!=)")
_CPP_ASSIGN_HEAD = re.compile(r"([A-Za-z_]\w*)\s*=\s*$")
_CPP_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def _mask_strings(line: str) -> str:
    masked = _CPP_STRING.sub(lambda match: " " * len(match.group(0)), line)
    comment = masked.find("//")
    return masked[:comment] if comment >= 0 else masked


def _has_comparison(line: str) -> bool:
    stripped = line.replace("<<", "  ").replace("->", "  ")
    return re.search(r"<(?![<\w])|(?<![>\w])>|(?:<=|>=)", stripped) is not None


def _analyze_cpp_source(text: str) -> list[tuple[int, str, str]]:
    lines = text.splitlines()
    masked = [_mask_strings(line) for line in lines]
    findings: list[tuple[int, str, str]] = []
    for index in range(len(lines)):
        raw = lines[index].strip()
        if raw.startswith("//") or raw.startswith("*") or raw.startswith("#"):
            continue
        line = masked[index]
        window = masked[max(0, index - 8): index + 9]
        loop_near = any(re.search(r"\b(?:while|for)\s*\(", entry) for entry in window)
        bound_near = any(_CPP_DEADLINE_NAME.search(entry) for entry in window)
        clock_compare_near = any(
            _CPP_READ.search(entry) and _has_comparison(entry) for entry in window
        )
        near_loop_bound = loop_near and (bound_near or clock_compare_near)
        if _CPP_SLEEP.search(line):
            if not near_loop_bound:
                findings.append((index + 1, "wall-clock-sleep", "sleep_for"))
            continue
        match = _CPP_READ.search(line)
        if match is None:
            continue
        context = masked[max(0, index - 1): index + 2]
        if any("time_since_epoch" in entry for entry in context):
            continue
        if _CPP_DEADLINE_NAME.search(line) and _CPP_ASSIGN.search(line):
            continue
        previous = masked[index - 1] if index > 0 else ""
        head = _CPP_ASSIGN_HEAD.search(previous)
        if head and _CPP_DEADLINE_NAME.search(head.group(1)):
            continue
        assigned = None
        for candidate in _CPP_ASSIGN.finditer(line[: match.start()]):
            assigned = candidate.group(1)
        if head and assigned is None:
            assigned = head.group(1)
        if assigned is not None:
            ahead = masked[index + 1: index + 3]
            if any(
                re.search(rf"\b{re.escape(assigned)}\b", entry)
                and _has_comparison(entry)
                for entry in ahead
            ):
                continue
        if _has_comparison(line) and near_loop_bound:
            continue
        findings.append((index + 1, "ambient-clock-read", "steady_clock::now"))
    return findings


def _scan_suite() -> list[tuple[str, int, str, str]]:
    findings: list[tuple[str, int, str, str]] = []
    for path in sorted(_PYTHON_TESTS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            rows = _analyze_python_source(path.read_text(encoding="utf-8"))
        except SyntaxError as error:
            rows = [(error.lineno or 0, "unparseable", "suite file fails to parse")]
        relative = path.relative_to(_REPO_ROOT).as_posix()
        findings.extend((relative, *row) for row in rows)
    for path in sorted(_CPP_TESTS.rglob("*.cpp")) + sorted(_CPP_TESTS.rglob("*.hpp")):
        rows = _analyze_cpp_source(path.read_text(encoding="utf-8", errors="replace"))
        relative = path.relative_to(_REPO_ROOT).as_posix()
        findings.extend((relative, *row) for row in rows)
    return findings


def test_static_gate_reports_findings_and_enforces_the_register() -> None:
    findings = _scan_suite()
    counts: Counter[tuple[str, str]] = Counter()
    report: list[str] = []
    for path, lineno, rule, detail in findings:
        counts[(path, rule)] += 1
        remediation = _REMEDIATIONS.get(rule, "fix the parse error so the suite imports")
        report.append(f"{path}:{lineno} {rule} ({detail}) -- remediation: {remediation}")
    for (path, rule), (expected, reason) in sorted(_REGISTER.items()):
        found = counts.get((path, rule), 0)
        status = "accepted" if found == expected else "DRIFT"
        report.append(f"{path} [{rule}] expected {expected}, found {found} ({status}) -- {reason}")
    print(f"\n===== TEST-059 determinism gate report ({len(findings)} findings) =====")
    print("\n".join(report))

    failures: list[str] = []
    for key, count in sorted(counts.items()):
        entry = _REGISTER.get(key)
        if entry is None:
            failures.append(f"unregistered finding group {key} (x{count})")
        elif entry[0] != count:
            failures.append(f"register drift {key}: expected {entry[0]}, found {count}")
    for key in _REGISTER:
        if key not in counts:
            failures.append(f"stale register entry {key}: no findings left, remove it")
    assert not failures, "\n".join(failures)


_PY_UNGUARDED_SOURCE = '''\
import asyncio
import time


def park(seconds: float) -> None:
    time.sleep(seconds)


def test_unguarded_wait() -> None:
    time.sleep(0.05)
    assert ready()


def test_elapsed_budget() -> None:
    started = time.monotonic()
    render()
    elapsed = time.monotonic() - started
    assert elapsed < 1.0


async def test_yield_once() -> None:
    await asyncio.sleep(0)
'''


def test_python_rules_flag_unguarded_sleeps_and_elapsed_reads() -> None:
    findings = _analyze_python_source(_PY_UNGUARDED_SOURCE)
    sleeps = [finding for finding in findings if finding[1] == "wall-clock-sleep"]
    reads = [finding for finding in findings if finding[1] == "ambient-clock-read"]
    assert [finding[2] for finding in sleeps] == ["sleep(dynamic)", "sleep(0.05)"]
    assert len(reads) == 2, reads


_PY_SANCTIONED_SOURCE = '''\
import asyncio
import time


def wait_for(predicate, budget_s: float = 5.0) -> bool:
    deadline = time.monotonic() + budget_s
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("condition not reached")
        time.sleep(0.001)
    return True


async def settle_one_frame() -> None:
    await asyncio.sleep(0)
'''


def test_python_rules_accept_sanctioned_deadline_idioms() -> None:
    assert _analyze_python_source(_PY_SANCTIONED_SOURCE) == []


_CPP_UNGUARDED_SOURCE = '''\
#include <chrono>

int run_task() {
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    return 0;
}

void measure_frame() {
    const auto started = std::chrono::steady_clock::now();
    render_frame();
    const auto elapsed = std::chrono::steady_clock::now() - started;
    EXPECT_LT(elapsed.count(), 10000);
}
'''


def test_cpp_rules_flag_unguarded_sleeps_and_elapsed_reads() -> None:
    findings = _analyze_cpp_source(_CPP_UNGUARDED_SOURCE)
    sleeps = [finding for finding in findings if finding[1] == "wall-clock-sleep"]
    reads = [finding for finding in findings if finding[1] == "ambient-clock-read"]
    assert [finding[0] for finding in sleeps] == [4]
    assert [finding[0] for finding in reads] == [9, 11], reads


_CPP_SANCTIONED_SOURCE = '''\
#include <chrono>
#include <filesystem>
#include <string>

bool wait_done(Queue& queue) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (!queue.empty() && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return queue.empty();
}

bool await_marker(std::string& observed) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::milliseconds(500);
    while (observed.empty()) {
        const auto now = std::chrono::steady_clock::now();
        if (now >= deadline) {
            return false;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return true;
}

std::filesystem::path scratch_directory() {
    return std::filesystem::temp_directory_path() /
           ("avui-gate-" +
            std::to_string(std::chrono::steady_clock::now()
                               .time_since_epoch()
                               .count()));
}

const char* const kForbiddenClockTokens[] = {
    "steady_clock", "clock_gettime", "std::this_thread::sleep_for",
};
'''


def test_cpp_rules_accept_deadline_nonce_and_string_idioms() -> None:
    assert _analyze_cpp_source(_CPP_SANCTIONED_SOURCE) == []


def test_register_entries_are_owned_and_bounded() -> None:
    assert len(_REGISTER) <= 64, len(_REGISTER)
    for (path, rule), (expected, reason) in sorted(_REGISTER.items()):
        assert rule in _REMEDIATIONS, (path, rule)
        assert 1 <= expected <= 64, (path, rule, expected)
        assert reason.strip(), (path, rule)
        assert (_REPO_ROOT / path).is_file(), path
