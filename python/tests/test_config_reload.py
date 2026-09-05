"""Reload classification and transaction engine (AVUI-CFG-023, ADR-0002)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from avui.config.construction import load_fully_validated_app
from avui.config.reload import (
    LIVE_SAFE,
    MAX_CHANGE_ENTRIES,
    PROVIDER_RESTART,
    RESTART_REQUIRED,
    VIEW_REBUILD,
    ReloadCandidate,
    ReloadCancelledError,
    ReloadDeniedError,
    ReloadTransactionError,
    ReloadValidationError,
    diff_canonical_documents,
    evaluate_reload_plan,
    load_reload_candidate,
    reload_from_candidate,
)
from avui.errors import AvuiError

BASE_DOCUMENT = """
schema: avui.app/v1
application: {name: Reload Demo, id: com.example.reload-demo, profile: core}
settings: {target_fps: 30}
providers:
  ticker:
    type: timer
    interval: 1.0
    stale_after: 5.0
    max_parallel: 1
  feed:
    type: command
    argv: ["cat", "feed.log"]
    interval: 2.0
    stale_after: 10.0
views:
  main:
    focus: quit
    children:
      - type: stack
        id: root
        children:
          - type: label
            id: title
            text: Hello
          - type: button
            id: quit
            text: Quit
            command: command:app.quit
  side:
    children:
      - type: label
        id: side-note
        text: Side
keymaps:
  - key: Ctrl+X
    command: command:app.quit
bindings:
  - id: t
    source: provider:ticker
    target: widget:title.text
  - id: f
    source: provider:feed
    target: widget:side-note.text
"""


def _write_document(text: str) -> Path:
    directory = Path(tempfile.mkdtemp())
    path = directory / "app.yaml"
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _candidate(text: str) -> ReloadCandidate:
    return load_reload_candidate(_write_document(text))


def _validated(text: str) -> dict[str, Any]:
    result = load_fully_validated_app(_write_document(text))
    assert result.ok, [d.code for d in result.source.diagnostics]
    from avui.config.normalize import normalize_app_document

    return normalize_app_document(result)


def _mutated(text: str) -> str:
    return text


def _apply_at(document: dict[str, Any], path: str, value: Any) -> None:
    segments = path.split(".")
    node: Any = document
    for segment in segments[:-1]:
        node = node[int(segment)] if isinstance(node, list) else node[segment]
    last = segments[-1]
    if value is _MISSING:
        if isinstance(node, list):
            del node[int(last)]
        else:
            del node[last]
    elif isinstance(node, list):
        index = int(last)
        if index >= len(node):
            node.append(value)
        else:
            node[index] = value
    else:
        node[last] = value


_MISSING = object()


def _value_at(document: Mapping[str, Any], path: str) -> Any:
    node: Any = document
    for segment in path.split("."):
        if isinstance(node, list):
            index = int(segment)
            if index >= len(node):
                return _MISSING
            node = node[index]
        elif isinstance(node, Mapping) and segment in node:
            node = node[segment]
        else:
            return _MISSING
    return node


class FakeTarget:
    """Protocol-faithful reload target with observable call evidence."""

    def __init__(
        self,
        document: dict[str, Any],
        generation: int = 7,
        *,
        apply_error: Exception | None = None,
        restore_error: Exception | None = None,
    ) -> None:
        self.document = deepcopy(document)
        self.generation = generation
        self.apply_error = apply_error
        self.restore_error = restore_error
        self.writer_events: list[str] = []
        self.applied_batches: list[list[str]] = []
        self.restarts: list[str] = []
        self.rebuilds: list[str] = []
        self.captured: dict[str, Any] = {}
        self.candidates_seen: list[Mapping[str, Any]] = []
        self.untouched_assertions: list[Callable[[Mapping[str, Any]], None]] = []

    def running_document(self) -> Mapping[str, Any]:
        return self.document

    def configuration_generation(self) -> int:
        return self.generation

    def run_on_writer(self, operation: Callable[[], Any]) -> Any:
        self.writer_events.append("enter")
        try:
            return operation()
        finally:
            self.writer_events.append("exit")

    def apply_reload_changes(
        self, changes: Sequence[Any], candidate: Mapping[str, Any]
    ) -> None:
        self.writer_events.append("apply")
        self.candidates_seen.append(deepcopy(candidate))
        if self.apply_error is not None:
            raise self.apply_error
        for change in changes:
            path = change.path
            self.captured[path] = _value_at(self.document, path)
            _apply_at(self.document, path, _value_at(candidate, path))

    def restart_provider(self, provider_id: str) -> None:
        self.writer_events.append(f"restart:{provider_id}")
        self.restarts.append(provider_id)

    def rebuild_view(self, view_id: str) -> None:
        self.writer_events.append(f"rebuild:{view_id}")
        self.rebuilds.append(view_id)

    def restore_reload_changes(self, changes: Sequence[Any]) -> None:
        self.writer_events.append("restore")
        if self.restore_error is not None:
            raise self.restore_error
        for change in changes:
            path = change.path
            if path not in self.captured:
                continue
            prior = self.captured[path]
            if prior is _MISSING:
                _apply_at(self.document, path, _MISSING)
            else:
                _apply_at(self.document, path, prior)

    def advance_configuration_generation(self) -> int:
        self.writer_events.append("advance")
        self.generation += 1
        return self.generation


# ----------------------------------------------------------------------
# Candidate preparation (ten-stage inert pipeline)


def test_candidate_loads_through_the_inert_pipeline_and_records_secrets() -> None:
    text = BASE_DOCUMENT.replace(
        'argv: ["cat", "feed.log"]',
        'argv: ["cat", "${secret:vault/feed-token}"]',
    )
    candidate = _candidate(text)
    assert candidate.document["providers"]["feed"]["argv"] == [
        "cat",
        "${secret:vault/feed-token}",
    ]
    assert any(
        path.endswith("argv") or "feed" in path
        for path in candidate.secret_paths
    )


def test_malformed_candidate_fails_validation_and_reports_stable_code() -> None:
    broken = BASE_DOCUMENT.replace("target_fps: 30", "target_fps: not-a-number")
    with pytest.raises(ReloadValidationError) as excinfo:
        _candidate(broken)
    assert excinfo.value.code == "config.reload.validation_failed"
    assert excinfo.value.context is not None
    assert excinfo.value.context["diagnostic_count"] >= 1


# ----------------------------------------------------------------------
# Diff and classification


def test_diff_is_ordered_and_leaf_granular() -> None:
    before = {"settings": {"a": 1, "b": 2}, "views": {"main": {"focus": "x"}}}
    after = {"settings": {"a": 1, "b": 3, "c": 4}, "views": {"main": {"focus": "x"}}}
    changes = diff_canonical_documents(before, after)
    assert [(change.path, change.action) for change in changes] == [
        ("settings.b", "updated"),
        ("settings.c", "added"),
    ]


def test_classification_covers_the_closed_class_set() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    candidate = _candidate(
        BASE_DOCUMENT.replace("target_fps: 30", "target_fps: 60")
        .replace("interval: 1.0", "interval: 0.5")
        .replace('argv: ["cat", "feed.log"]', 'argv: ["cat", "other.log"]')
        .replace("id: com.example.reload-demo", "id: com.example.reload-demo2")
    )
    plan = evaluate_reload_plan(candidate, target)
    classes = {
        change.path: change.classification for change in plan.changes
    }
    assert classes["settings.target_fps"] == LIVE_SAFE
    assert classes["providers.ticker.interval"] == LIVE_SAFE
    assert classes["providers.feed.argv.1"] == PROVIDER_RESTART
    assert classes["application.id"] == RESTART_REQUIRED


def test_view_rebuild_and_cross_view_move_classification() -> None:
    # A scalar widget property inside an unchanged View is live-safe.
    target = FakeTarget(_validated(BASE_DOCUMENT))
    plan = evaluate_reload_plan(
        _candidate(BASE_DOCUMENT.replace("text: Hello", "text: Hellos")),
        target,
    )
    scalar = [
        change
        for change in plan.changes
        if change.path == "views.main.children.0.children.0.text"
    ]
    assert scalar and scalar[0].classification == LIVE_SAFE

    # Adding one whole View is view-rebuild.
    plan = evaluate_reload_plan(
        _candidate(
            BASE_DOCUMENT.replace(
                "        text: Side\nkeymaps:",
                "        text: Side\n"
                "  extra:\n"
                "    children:\n"
                "      - type: label\n"
                "        id: extra-note\n"
                "        text: Extra\n"
                "keymaps:",
            )
        ),
        target,
    )
    assert plan.outcome == "rejected"  # not admitted by default
    added = [
        change
        for change in plan.changes
        if change.path.startswith("views.extra")
    ]
    assert added and all(
        change.classification == VIEW_REBUILD for change in added
    )

    # Reparenting a widget across Views is restart-required.
    moved = BASE_DOCUMENT.replace("text: Side", "text: Side Moved")
    moved = moved.replace(
        "  side:",
        "  side: {}",
    ).replace(
        "      - type: label\n        id: title\n        text: Hello",
        "      - type: label\n        id: title\n        text: Hello",
    )
    # Build the move explicitly: side-note relocates into view main.
    moved_document = _validated(BASE_DOCUMENT)
    side_widget = moved_document["views"]["side"]["children"][0]
    del moved_document["views"]["side"]["children"][0]
    moved_document["views"]["main"]["children"].append(side_widget)
    later = FakeTarget(moved_document)
    plan = evaluate_reload_plan(_candidate(BASE_DOCUMENT), later)
    moved_entries = [
        change
        for change in plan.changes
        if change.path.startswith("views.side")
        or change.path.startswith("views.main.children.1")
    ]
    assert moved_entries
    assert any(
        change.classification == RESTART_REQUIRED for change in moved_entries
    )
    assert later.writer_events == []


# ----------------------------------------------------------------------
# Plan bounds and report shape


def test_change_list_truncates_deterministically_with_counted_marker() -> None:
    before = {"settings": {f"k{index:05d}": index for index in range(5000)}}
    after = {"settings": {f"j{index:05d}": index for index in range(5000)}}
    target = FakeTarget(before)  # type: ignore[arg-type]
    candidate = ReloadCandidate(
        document=after,  # type: ignore[arg-type]
        plan={},
        source=None,  # type: ignore[arg-type]
        secret_paths=frozenset(),
    )
    plan = evaluate_reload_plan(candidate, target)  # type: ignore[arg-type]
    assert len(plan.changes) == MAX_CHANGE_ENTRIES
    assert plan.truncated_change_count == 10_000 - (MAX_CHANGE_ENTRIES - 1)
    marker = plan.changes[-1]
    assert marker.action == "truncated"
    assert "further change entries omitted" in marker.detail
    assert plan.diagnostics and (
        plan.diagnostics[0].code == "AVL-RELOAD-CHANGE-BOUNDS"
    )
    result = plan.to_json()
    assert result["outcome"] == "applied"
    assert len(result["applied"]) == MAX_CHANGE_ENTRIES


def test_detail_strings_are_bounded_and_redacted() -> None:
    before = {"settings": {"token_value": "abc", "n": 1}}
    after = {"settings": {"token_value": "supersecretcredential", "n": 2}}
    candidate = ReloadCandidate(
        document=after,  # type: ignore[arg-type]
        plan={},
        source=None,  # type: ignore[arg-type]
        secret_paths=frozenset({"settings.token_value"}),
    )
    plan = evaluate_reload_plan(candidate, FakeTarget(before))  # type: ignore[arg-type]
    details = {
        change.path: change.detail for change in plan.changes
    }
    assert details["settings.token_value"] == "(redacted)"
    assert details["settings.n"] == "1 -> 2"
    for change in plan.changes:
        assert len(change.detail) <= 256
        assert "\n" not in change.detail


# ----------------------------------------------------------------------
# Transaction acceptance scenarios


def test_scenario_unchanged_document_applies_with_zero_entries() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(_candidate(BASE_DOCUMENT), target)
    assert result["outcome"] == "applied"
    assert result["applied"] == []
    assert result["rejected"] == []
    assert result["generation"] == 8
    assert target.writer_events == ["enter", "apply", "advance", "exit"]
    assert target.restarts == [] and target.rebuilds == []


def test_scenario_live_safe_apply_preserves_declared_state() -> None:
    before = _validated(BASE_DOCUMENT)
    target = FakeTarget(before)
    candidate_text = BASE_DOCUMENT.replace(
        "target_fps: 30", "target_fps: 60"
    ).replace("interval: 1.0", "interval: 0.5")
    result = reload_from_candidate(_candidate(candidate_text), target)
    assert result["outcome"] == "applied"
    paths = [change["path"] for change in result["applied"]]
    assert paths == [
        "providers.ticker.interval",
        "settings.target_fps",
    ]
    # Only the changed fields moved; every other declared surface
    # (bindings, views, keymaps, models, persistence, control) is
    # preserved byte-identically by the transaction.
    for section in (
        "bindings",
        "views",
        "keymaps",
        "application",
        "providers",
    ):
        if section != "providers":
            assert target.document[section] == before[section]
    assert target.document["providers"]["feed"] == before["providers"]["feed"]
    assert target.document["providers"]["ticker"]["stale_after"] == 5.0
    assert target.document["providers"]["ticker"]["max_parallel"] == 1
    assert target.restarts == [] and target.rebuilds == []


def test_scenario_provider_restart_requires_admission_and_restarts_only_owner() -> None:
    candidate = _candidate(
        BASE_DOCUMENT.replace('argv: ["cat", "feed.log"]', 'argv: ["cat", "x.log"]')
    )
    denied = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(candidate, denied)
    assert result["outcome"] == "rejected"
    assert denied.writer_events == []
    assert denied.document["providers"]["feed"]["argv"] == ["cat", "feed.log"]
    assert result["rejected"][0]["classification"] == PROVIDER_RESTART

    admitted = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(
        candidate, admitted, allow_provider_restart=True
    )
    assert result["outcome"] == "applied"
    assert admitted.restarts == ["feed"]
    assert admitted.rebuilds == []
    # The unchanged provider identity is never restarted.
    assert "restart:ticker" not in admitted.writer_events


def test_scenario_view_rebuild_requires_admission_and_rebuilds_only_that_view() -> None:
    candidate = _candidate(
        BASE_DOCUMENT.replace(
            "        text: Side\nkeymaps:",
            "        text: Side\n"
            "  extra:\n"
            "    children:\n"
            "      - type: label\n"
            "        id: extra-note\n"
            "        text: Extra\n"
            "keymaps:",
        )
    )
    denied = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(candidate, denied)
    assert result["outcome"] == "rejected"
    assert denied.writer_events == []
    admitted = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(candidate, admitted, allow_view_rebuild=True)
    assert result["outcome"] == "applied"
    assert admitted.rebuilds == ["extra"]
    assert admitted.restarts == []


def test_scenario_process_restart_class_is_always_rejected() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(
        _candidate(
            BASE_DOCUMENT.replace(
                "id: com.example.reload-demo", "id: com.example.reloaded"
            )
        ),
        target,
        allow_provider_restart=True,
        allow_view_rebuild=True,
    )
    assert result["outcome"] == "rejected"
    assert target.writer_events == []
    assert all(
        change["classification"] == RESTART_REQUIRED
        for change in result["rejected"]
    )


def test_scenario_malformed_config_causes_zero_live_mutation() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    with pytest.raises(ReloadValidationError):
        reload_from_candidate(
            _candidate(
                BASE_DOCUMENT.replace("target_fps: 30", "target_fps: [1, 2")
            ),
            target,
        )
    assert target.writer_events == []
    assert target.document == _validated(BASE_DOCUMENT)


def test_scenario_revocation_before_the_final_action_point_aborts() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    checks = {"count": 0}

    def authorize() -> None:
        checks["count"] += 1
        if checks["count"] >= 2:
            raise ReloadDeniedError(
                "reload grant revoked", context={"grant": "config.reload"}
            )

    with pytest.raises(ReloadDeniedError):
        reload_from_candidate(
            _candidate(BASE_DOCUMENT.replace("target_fps: 30", "target_fps: 45")),
            target,
            authorize=authorize,
        )
    # Admission passed; the writer-side recheck denied before any apply.
    assert checks["count"] == 2
    assert target.writer_events == ["enter", "exit"]
    assert target.generation == 7


def test_scenario_revocation_at_admission_never_reaches_the_writer() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))

    def authorize() -> None:
        raise ReloadDeniedError(
            "reload grant denied", context={"grant": "config.reload"}
        )

    with pytest.raises(ReloadDeniedError):
        reload_from_candidate(
            _candidate(BASE_DOCUMENT), target, authorize=authorize
        )
    assert target.writer_events == []


def test_scenario_cancellation_is_cooperative_and_leaves_zero_mutation() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    with pytest.raises(ReloadCancelledError):
        reload_from_candidate(
            _candidate(BASE_DOCUMENT.replace("target_fps: 30", "target_fps: 45")),
            target,
            cancelled=lambda: True,
        )
    assert target.writer_events == []
    assert target.generation == 7

    # Cancelling only after admission aborts at the final action point.
    state = {"cancel": False}
    target = FakeTarget(_validated(BASE_DOCUMENT))

    def cancelled() -> bool:
        return state["cancel"]

    def flip_on_writer() -> None:
        state["cancel"] = True

    target.run_on_writer = (  # type: ignore[method-assign]
        lambda operation: (
            target.writer_events.append("enter"),
            flip_on_writer(),
            operation(),
            target.writer_events.append("exit"),
        )[-2]
    )
    with pytest.raises(ReloadCancelledError):
        reload_from_candidate(
            _candidate(BASE_DOCUMENT), target, cancelled=cancelled
        )
    assert "apply" not in target.writer_events
    assert target.generation == 7


def test_scenario_mid_commit_failure_rolls_back_exhaustively() -> None:
    before = _validated(BASE_DOCUMENT)
    target = FakeTarget(
        before, apply_error=RuntimeError("provider apply failed")
    )
    with pytest.raises(ReloadTransactionError) as excinfo:
        reload_from_candidate(
            _candidate(BASE_DOCUMENT.replace("target_fps: 30", "target_fps: 45")),
            target,
        )
    error = excinfo.value
    assert error.code == "config.reload.failed"
    assert error.context is not None
    assert error.context["rolled_back"] is True
    assert error.context["first_failing_path"] == "settings.target_fps"
    assert error.context["generation"] == 7
    # Rollback ran on the writer and restored the captured prior value.
    assert target.writer_events == ["enter", "apply", "exit", "enter", "restore", "exit"]
    assert target.document == before
    assert target.generation == 7


def test_scenario_rollback_failure_escalates_honestly() -> None:
    before = _validated(BASE_DOCUMENT)
    target = FakeTarget(
        before,
        apply_error=RuntimeError("apply failed"),
        restore_error=RuntimeError("restore failed"),
    )
    with pytest.raises(ReloadTransactionError) as excinfo:
        reload_from_candidate(
            _candidate(BASE_DOCUMENT.replace("target_fps: 30", "target_fps: 45")),
            target,
        )
    error = excinfo.value
    assert error.code == "config.reload.failed"
    assert error.context is not None
    assert error.context["rolled_back"] is False
    assert error.context["rollback_error"] == "RuntimeError"
    assert "partially applied" in (error.remediation or "")


def test_process_fatal_conditions_are_never_contained() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))

    class Fatal(BaseException):
        pass

    def fatal_operation(_operation: Any) -> Any:
        raise Fatal()

    target.run_on_writer = fatal_operation  # type: ignore[method-assign]
    with pytest.raises(Fatal):
        reload_from_candidate(
            _candidate(BASE_DOCUMENT), target  # type: ignore[arg-type]
        )
    assert "restore" not in target.writer_events


def test_structured_errors_are_avui_records_with_stable_codes() -> None:
    for error, code in (
        (
            ReloadValidationError("bad candidate"),
            "config.reload.validation_failed",
        ),
        (
            ReloadTransactionError("apply failed"),
            "config.reload.failed",
        ),
        (ReloadDeniedError("denied"), "capability.denied"),
        (ReloadCancelledError("cancelled"), "operation.cancelled"),
    ):
        assert isinstance(error, AvuiError)
        assert error.code == code
        record = error.to_record()
        assert record["code"] == code


def test_rejected_result_reports_every_change_separately() -> None:
    target = FakeTarget(_validated(BASE_DOCUMENT))
    result = reload_from_candidate(
        _candidate(
            BASE_DOCUMENT.replace(
                "id: com.example.reload-demo", "id: com.example.reloaded"
            ).replace("target_fps: 30", "target_fps: 60")
        ),
        target,
    )
    assert result["outcome"] == "rejected"
    assert result["applied"] == []
    assert [change["path"] for change in result["rejected"]] == [
        "application.id",
        "settings.target_fps",
    ]
    assert result["generation"] == 7
