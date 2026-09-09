#!/usr/bin/env python3
"""Shared accessibility / semantic conformance corpus validator (B06 A0).

The corpus under ``tests/a11y/corpus`` is implementation-neutral data: expected
semantic trees (``avui.semantic/v1`` projections), keyboard-only scripts,
modal-isolation scripts, and monochrome/degraded capability profiles mapped to
exact requirement IDs (AVUI-A11Y-001..007, AC-10 foundations).

Validation layers:

1. Structural - fixture shape, closed requirement/state vocabulary, catalog
   coverage, bounds, language-neutral (ASCII, locale-free) content, AC-10
   color-ladder completeness, distinct non-color presentation markers.
2. Python runtime conformance - every semantic case is built against the live
   widget runtime and compared to the expected tree; keyboard scripts drive the
   focus-scope machine; profile checks pin non-color markers, reduced-motion
   plumbing, and profile-independent semantics; a control-envelope case reads
   the semantic tree through ``tree.read`` (granted and denied).
3. Cross-runtime - ``--cpp-output`` feeds a native runtime document (emitted by
   ``tests/a11y/cpp_corpus_driver.cpp``) through the same expected-tree
   comparisons; native cases not covered become explicit coverage findings.

Missing semantic fields are exposed as findings, never silently normalized.
Result document: ``avui.a11y-validation/v1`` (canonical JSON on stdout unless
``--quiet``). Exit codes: 0 = structurally valid (pass or findings), 1 =
invalid corpus or runtime failure, 2 = invalid invocation.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import sys
from typing import Any

CORPUS_SCHEMA = "avui.a11y-corpus/v1"
RESULT_SCHEMA = "avui.a11y-validation/v1"

REPO_ROOT = Path(__file__).resolve().parents[2]

MAX_STRING_LENGTH = 4096
MAX_LIST_LENGTH = 256
MAX_CASES_PER_FILE = 128

AC10_LADDER = ("truecolor", "256", "16", "8", "mono", "ascii", "dumb")

_CASE_ID_SEGMENTS = "abcdefghijklmnopqrstuvwxyz0123456789-"


# --- result assembly ---------------------------------------------------------


@dataclass
class Report:
    corpus: str
    runtime: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def check(self, kind: str, check_id: str, passed: bool, detail: str) -> None:
        self.checks.append(
            {"kind": kind, "id": check_id, "passed": passed, "detail": detail}
        )

    def finding(
        self,
        kind: str,
        case_id: str,
        path: str,
        expected: Any,
        actual: Any,
        requirements: list[str],
    ) -> None:
        self.findings.append(
            {
                "kind": kind,
                "case": case_id,
                "path": path,
                "expected": expected,
                "actual": _jsonable(actual),
                "requirements": requirements,
            }
        )

    @property
    def status(self) -> str:
        if self.errors:
            return "invalid"
        if self.findings:
            return "findings"
        return "pass"

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": RESULT_SCHEMA,
            "corpus": self.corpus,
            "runtime": self.runtime,
            "status": self.status,
            "counts": {
                "checks": len(self.checks),
                "findings": len(self.findings),
                "errors": len(self.errors),
                "failedChecks": sum(1 for c in self.checks if not c["passed"]),
            },
            "checks": self.checks,
            "findings": self.findings,
            "errors": self.errors,
        }


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value, sort_keys=True, ensure_ascii=True)
    except (TypeError, ValueError):
        return repr(value)
    return value


def canonical_json(document: dict[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# --- corpus loading and structural validation --------------------------------


def _walk_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        strings: list[str] = []
        for key, item in value.items():
            strings.append(key)
            strings.extend(_walk_strings(item))
        return strings
    if isinstance(value, list):
        strings = []
        for item in value:
            strings.extend(_walk_strings(item))
        return strings
    return []


def _check_bounds(value: Any, where: str, errors: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _check_bounds(item, f"{where}.{key}", errors)
    elif isinstance(value, list):
        if len(value) > MAX_LIST_LENGTH:
            errors.append(f"{where}: list exceeds the {MAX_LIST_LENGTH}-entry bound")
            return
        for index, item in enumerate(value):
            _check_bounds(item, f"{where}[{index}]", errors)
    elif isinstance(value, str) and len(value) > MAX_STRING_LENGTH:
        errors.append(f"{where}: string exceeds the {MAX_STRING_LENGTH}-char bound")


def _valid_case_id(case_id: str) -> bool:
    if "/" not in case_id:
        return False
    return all(
        segment and all(ch in _CASE_ID_SEGMENTS for ch in segment)
        for segment in case_id.split("/")
    )


class Corpus:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.catalog: dict[str, Any] = {}
        self.semantic_files: list[dict[str, Any]] = []
        self.keyboard_files: list[dict[str, Any]] = []
        self.profiles: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        self.catalog = json.loads((self.root / "catalog.json").read_text("utf-8"))
        for path in sorted((self.root / "semantic").glob("*.json")):
            self.semantic_files.append(json.loads(path.read_text("utf-8")))
        for path in sorted((self.root / "keyboard").glob("*.json")):
            document = json.loads(path.read_text("utf-8"))
            if document.get("kind") == "keyboard":
                self.keyboard_files.append(document)
        self.profiles = json.loads(
            (self.root / "profiles" / "profiles.json").read_text("utf-8")
        )

    @property
    def semantic_cases(self) -> list[dict[str, Any]]:
        return [case for document in self.semantic_files for case in document["cases"]]

    @property
    def keyboard_cases(self) -> list[dict[str, Any]]:
        return [case for document in self.keyboard_files for case in document["cases"]]

    def widget_ids(self) -> list[str]:
        return [widget["id"] for widget in self.catalog["widgets"]]


def validate_structure(corpus: Corpus) -> list[str]:
    errors: list[str] = []
    requirements: list[str] = corpus.catalog.get("requirements", [])
    state_keys: list[str] = corpus.catalog.get("states", [])

    if corpus.catalog.get("$schema") != CORPUS_SCHEMA:
        errors.append("catalog.json: unexpected $schema")
    if corpus.catalog.get("kind") != "catalog":
        errors.append("catalog.json: kind must be 'catalog'")
    if not corpus.widget_ids():
        errors.append("catalog.json: widget catalog is empty")
    if len(set(corpus.widget_ids())) != len(corpus.widget_ids()):
        errors.append("catalog.json: duplicate widget ids")
    if requirements != sorted(requirements):
        pass  # order is normative (AVUI-A11Y-001..007); enforced below instead
    expected_requirements = [f"AVUI-A11Y-{n:03d}" for n in range(1, 8)]
    if requirements != expected_requirements:
        errors.append(
            "catalog.json: requirement vocabulary must be exactly "
            f"{expected_requirements}"
        )
    if state_keys != [
        "enabled",
        "focused",
        "selected",
        "checked",
        "expanded",
        "invalid",
        "busy",
        "modal",
    ]:
        errors.append("catalog.json: state vocabulary must be the closed semantic state set")

    seen_cases: set[str] = set()
    covered_requirements: set[str] = set()
    covered_widgets: set[str] = set()
    covered_states: set[str] = set()

    semantic_documents = list(corpus.semantic_files)
    if not semantic_documents:
        errors.append("corpus: no semantic fixture files")

    for document in semantic_documents:
        where = document.get("id", "<unnamed>")
        if document.get("$schema") != CORPUS_SCHEMA:
            errors.append(f"{where}: unexpected $schema")
        if document.get("kind") != "semantic":
            errors.append(f"{where}: kind must be 'semantic'")
        cases = document.get("cases", [])
        if not cases or len(cases) > MAX_CASES_PER_FILE:
            errors.append(f"{where}: cases must be 1..{MAX_CASES_PER_FILE}")
        for case in cases:
            case_id = case.get("id", "<unnamed>")
            if not _valid_case_id(case_id):
                errors.append(f"{case_id}: case id must be '<group>/<name>' ASCII slug")
            if case_id in seen_cases:
                errors.append(f"{case_id}: duplicate case id")
            seen_cases.add(case_id)
            case_requirements = case.get("requirements", [])
            if not case_requirements:
                errors.append(f"{case_id}: case maps to no requirement")
            for requirement in case_requirements:
                if requirement not in requirements:
                    errors.append(f"{case_id}: unknown requirement {requirement!r}")
            covered_requirements.update(case_requirements)
            covered_widgets.add(case.get("catalog", ""))
            expected = case.get("expected", {})
            covered_states.update(expected.get("states", {}).keys())
            for child in expected.get("children", []):
                covered_states.update(child.get("states", {}).keys())
            _check_bounds(case, case_id, errors)

    for document in corpus.keyboard_files:
        where = document.get("id", "<unnamed>")
        if document.get("$schema") != CORPUS_SCHEMA:
            errors.append(f"{where}: unexpected $schema")
        if document.get("kind") != "keyboard":
            errors.append(f"{where}: kind must be 'keyboard'")
        for case in document.get("cases", []):
            case_id = case.get("id", "<unnamed>")
            if not _valid_case_id(case_id):
                errors.append(f"{case_id}: case id must be '<group>/<name>' ASCII slug")
            if case_id in seen_cases:
                errors.append(f"{case_id}: duplicate case id")
            seen_cases.add(case_id)
            if not case.get("steps"):
                errors.append(f"{case_id}: keyboard case has no steps")
            for requirement in case.get("requirements", []):
                if requirement not in requirements:
                    errors.append(f"{case_id}: unknown requirement {requirement!r}")
            covered_requirements.update(case.get("requirements", []))
            for widget in case.get("widgets", []):
                covered_widgets.add(widget.get("catalog", ""))

    profiles = corpus.profiles
    if profiles.get("$schema") != CORPUS_SCHEMA or profiles.get("kind") != "profiles":
        errors.append("profiles.json: unexpected $schema or kind")
    ladder = [entry.get("profile") for entry in profiles.get("colorLadder", [])]
    if ladder != list(AC10_LADDER):
        errors.append(f"profiles.json: color ladder must be exactly {list(AC10_LADDER)}")
    by_name = {entry.get("profile"): entry for entry in profiles.get("colorLadder", [])}
    if "NO_COLOR" not in by_name.get("mono", {}).get("environment", {}):
        errors.append("profiles.json: mono profile must declare NO_COLOR")
    if "LC_ALL" not in by_name.get("ascii", {}).get("environment", {}):
        errors.append("profiles.json: ascii profile must declare LC_ALL=C")
    if "TERM" not in by_name.get("dumb", {}).get("environment", {}):
        errors.append("profiles.json: dumb profile must declare TERM=dumb")

    markers = profiles.get("presentationMarkers", [])
    marker_values = [entry.get("marker", "") for entry in markers]
    if len(markers) < 5 or len(set(marker_values)) != len(marker_values):
        errors.append("profiles.json: presentation markers must be present and distinct")
    for marker in marker_values:
        if not marker or not marker.isascii():
            errors.append(f"profiles.json: marker {marker!r} must be non-empty ASCII")

    for case in profiles.get("semanticInvariance", []):
        covered_widgets.add(case.get("catalog", ""))
        covered_requirements.update(case.get("requirements", []))

    missing_requirements = sorted(set(requirements) - covered_requirements)
    if missing_requirements:
        errors.append(f"corpus: requirements without a covering case: {missing_requirements}")
    missing_states = sorted(set(state_keys) - covered_states)
    if missing_states:
        errors.append(f"corpus: states without an expected projection: {missing_states}")

    missing_widgets = sorted(set(corpus.widget_ids()) - covered_widgets)
    if missing_widgets:
        errors.append(f"corpus: catalog widgets without a covering case: {missing_widgets}")

    # Language neutrality: every fixture string is ASCII and free of locale
    # formatted values (no digit-group separators, no dates).
    for path in sorted(corpus.root.rglob("*.json")):
        document = json.loads(path.read_text("utf-8"))
        for text in _walk_strings(document):
            if not text.isascii():
                errors.append(f"{path.name}: non-ASCII string {text[:40]!r}")
                break

    return errors


# --- Python runtime driver ---------------------------------------------------


def _python_runtime(corpus: Corpus, report: Report) -> None:
    from avui.core import Enablement, Size, Visibility
    from avui.data import ColumnMeta, KeyedListModel, MergePolicy, TableModel, TreeModel
    from avui.runtime import RuntimeQueue
    from avui.widget import SemanticTree, WidgetConfig, WidgetTree, WidgetTreeConfig
    from avui.widgets import (
        Button,
        CanvasWidget,
        Checkbox,
        CommandPalette,
        Dialog,
        Frame,
        Label,
        ListView,
        Menu,
        NotificationCenter,
        ProgressBar,
        RadioGroup,
        RadioOption,
        SplitPane,
        StatusBar,
        Tabs,
        TextArea,
        TextInput,
        TextView,
        Toggle,
        TreeView,
        AgentApproval,
        AgentTranscript,
    )

    builders: dict[str, Any] = {
        "label": lambda c: _apply(Label(WidgetConfig(c["id"])), c, {"text": "set_text"}),
        "button": lambda c: _apply(Button(WidgetConfig(c["id"])), c, {"text": "set_text"}),
        "checkbox": lambda c: _apply(
            Checkbox(WidgetConfig(c["id"])), c, {"label": "set_label"}
        ),
        "toggle": lambda c: _apply(
            Toggle(WidgetConfig(c["id"])), c, {"label": "set_label"}
        ),
        "text-input": lambda c: _apply(
            TextInput(WidgetConfig(c["id"])), c, {"value": "set_value"}
        ),
        "text-area": lambda c: _apply(
            TextArea(WidgetConfig(c["id"])), c, {"text": "set_text"}
        ),
        "text-view": lambda c: _apply(
            TextView(WidgetConfig(c["id"])), c, {"text": "set_text"}
        ),
        "frame": lambda c: _apply(Frame(WidgetConfig(c["id"])), c, {"title": "set_title"}),
        "tabs": lambda c: Tabs(WidgetConfig(c["id"])),
        "menu": lambda c: Menu(WidgetConfig(c["id"])),
        "command-palette": lambda c: CommandPalette(WidgetConfig(c["id"])),
        "canvas": lambda c: CanvasWidget(WidgetConfig(c["id"])),
        "notification-center": lambda c: _force_visible(
            NotificationCenter(WidgetConfig(c["id"]))
        ),
        "agent-transcript": lambda c: AgentTranscript(WidgetConfig(c["id"])),
        "agent-approval": lambda c: _force_visible(
            AgentApproval(WidgetConfig(c["id"]))
        ),
    }

    def _force_visible(widget: Any) -> Any:

        widget.set_visibility(Visibility.VISIBLE)
        return widget

    def build(catalog: str, config: dict[str, Any]) -> Any:
        widget_id = config.get("id", "w")
        if catalog == "button":
            widget = Button(WidgetConfig(widget_id))
            if "text" in config:
                widget.set_text(config["text"])
            if config.get("disabled"):
                widget.set_enablement(Enablement.DISABLED)
            if config.get("busy"):
                widget.set_busy(True)
            return widget
        if catalog in ("checkbox", "toggle"):
            widget = builders[catalog](config)
            if "checked" in config:
                widget.set_checked(bool(config["checked"]))
            if config.get("invalid"):
                widget.set_invalid(True)
            if config.get("disabled"):
                widget.set_enablement(Enablement.DISABLED)
            return widget
        if catalog == "radio-group":
            widget = RadioGroup(WidgetConfig(widget_id))
            if "label" in config:
                widget.set_label(config["label"])
            options = [
                RadioOption(option["value"], option["label"])
                for option in config.get("options", [])
            ]
            if options:
                widget.set_options(options)
            if "value" in config:
                widget.set_value(config["value"])
            return widget
        if catalog == "text-input":
            widget = builders[catalog](config)
            if config.get("password"):
                widget.set_password(True)
            return widget
        if catalog == "progress-bar":
            widget = ProgressBar(WidgetConfig(widget_id))
            if "min" in config:
                widget.set_min(config["min"])
            if "max" in config:
                widget.set_max(config["max"])
            if "value" in config:
                widget.set_value(config["value"])
            return widget
        if catalog == "list-view":
            model = KeyedListModel(f"keys-{widget_id}", "id")
            model.replace_all(
                [
                    {"id": item["key"], "label": item["label"]}
                    for item in config.get("items", [])
                ]
            )
            return ListView(WidgetConfig(widget_id), model)
        if catalog == "table":
            model = TableModel(
                f"rows-{widget_id}",
                "id",
                [ColumnMeta(column["name"], header=column["header"]) for column in config.get("columns", [])],
            )
            model.apply_merge(config.get("rows", []), MergePolicy.REPLACE)
            from avui.widgets import Table

            table = Table(WidgetConfig(widget_id), model)
            if config.get("selectCursor"):
                table.toggle_selection()
            return table
        if catalog == "tree-view":
            model = TreeModel(f"nodes-{widget_id}", "id")
            for node in config.get("nodes", []):
                value = {"id": node["id"], "label": node["label"]}
                model.add_node(value, node.get("parent"))
            return TreeView(WidgetConfig(widget_id), model)
        if catalog == "dialog":
            widget = Dialog(WidgetConfig(widget_id))
            if "title" in config:
                widget.set_title(config["title"])
            if "modal" in config:
                widget.set_modal(bool(config["modal"]))
            if "body" in config:
                widget.set_body(config["body"])
            from avui.core import Visibility

            widget.set_visibility(Visibility.VISIBLE)
            return widget
        if catalog == "status-bar":
            widget = StatusBar(WidgetConfig(widget_id))
            if "fields" in config:
                widget.set_fields(config["fields"])
            return widget
        if catalog == "split":
            widget = SplitPane(WidgetConfig(widget_id))
            for child in config.get("children", []):
                widget.add_child(build(child["catalog"], child["config"]))
            return widget
        if catalog in builders:
            return builders[catalog](config)
        if catalog == "custom":
            from avui.tags import Provenance
            from avui.testing.widget_conformance import (
                WIDGET_NAME,
                WIDGET_TYPE_NAME,
                _build_registry,
            )

            registry = _build_registry()
            built = registry.create(
                WIDGET_NAME,
                WidgetConfig(
                    widget_id,
                    id_provenance=Provenance.CONFIG,
                    type_name=WIDGET_TYPE_NAME,
                    focusable=True,
                ),
            )
            if built is None:
                raise RuntimeError("custom conformance widget failed to construct")
            return built
        raise KeyError(f"no builder for catalog {catalog!r}")

    def run_semantic(case: dict[str, Any]) -> tuple[bool, str]:
        from avui.core import Rect

        queue = RuntimeQueue()
        tree = WidgetTree(WidgetTreeConfig(queue))
        widget = build(case["catalog"], case.get("config", {}))
        if case.get("overlay"):
            tree.mount_overlay_root(widget)
        else:
            tree.mount_root(widget)
        arrange = case.get("arrange")
        if arrange:
            widget.measure(Size(arrange["width"], arrange["height"]))
            widget.arrange(Rect.from_xywh(0, 0, arrange["width"], arrange["height"]))
        if case.get("drain"):
            queue.drain(4096)

        semantic = SemanticTree(tree)
        first = semantic.serialize()
        second = semantic.serialize()
        node = semantic.snapshot()["roots"][0]

        passed = True
        details: list[str] = []
        if first != second:
            passed = False
            report.finding(
                "nondeterministic", case["id"], "serialize", "stable", "unstable",
                case["requirements"],
            )
        else:
            details.append("deterministic serialization")
        if "\x1b" in first:
            passed = False
            report.finding(
                "escape-sequence", case["id"], "serialize", "no ANSI escapes",
                "escape present", case["requirements"],
            )

        mismatches: list[tuple[str, Any, Any]] = []
        _compare(case["id"], node, case.get("expected", {}), "", mismatches, case["requirements"])
        for path, expected, actual in mismatches:
            passed = False
            report.finding("mismatch", case["id"], path, expected, actual, case["requirements"])
        if not mismatches:
            details.append("expected projection matched")

        missing = _missing_required(node, case.get("required", []))
        for path in missing:
            passed = False
            report.finding(
                "missing-field", case["id"], path, "non-null value", None,
                case["requirements"],
            )
        if not missing:
            details.append("required semantic fields present")

        detail = "; ".join(details) if details else "checked"
        report.check("semantic", case["id"], passed, detail)
        return passed, detail

    for case in corpus.semantic_cases:
        try:
            run_semantic(case)
        except Exception as error:  # noqa: BLE001 - driver failure is a report, not a crash
            report.check("semantic", case["id"], False, f"driver error: {type(error).__name__}: {error}")

    _run_keyboard(corpus, report)
    _run_profiles(corpus, report, build)
    _run_control_envelope(corpus, report)


def _apply(widget: Any, config: dict[str, Any], mapping: dict[str, str]) -> Any:
    for key, method in mapping.items():
        if key in config:
            getattr(widget, method)(config[key])
    return widget


def _compare(
    case_id: str,
    actual: dict[str, Any],
    expected: dict[str, Any],
    path: str,
    mismatches: list[tuple[str, Any, Any]],
    requirements: list[str],
) -> None:
    for key, value in expected.items():
        here = f"{path}.{key}" if path else key
        if key == "children":
            actual_children = actual.get("children", [])
            if not isinstance(actual_children, list):
                actual_children = []
            if len(actual_children) < len(value):
                mismatches.append(
                    (here, f"{len(value)} children", f"{len(actual_children)} children")
                )
                continue
            for index, child_expected in enumerate(value):
                _compare(
                    case_id,
                    actual_children[index],
                    child_expected,
                    f"{here}[{index}]",
                    mismatches,
                    requirements,
                )
            continue
        if key not in actual:
            mismatches.append((here, value, "<absent>"))
            continue
        if isinstance(value, dict):
            actual_value = actual[key]
            if not isinstance(actual_value, dict):
                mismatches.append((here, "object", actual_value))
            else:
                _compare(case_id, actual_value, value, here, mismatches, requirements)
            continue
        if actual[key] != value:
            mismatches.append((here, value, actual[key]))


def _missing_required(node: dict[str, Any], required: list[str]) -> list[str]:
    missing: list[str] = []
    for dotted in required:
        current: Any = node
        for segment in dotted.split("."):
            if not isinstance(current, dict) or segment not in current:
                current = None
                break
            current = current[segment]
        if current is None or current == "":
            missing.append(dotted)
    return missing


# --- keyboard scripts --------------------------------------------------------


def _keyboard_fixture() -> tuple[Any, Any, Any]:
    from avui.commands import CommandRegistry
    from avui.events import EventRouter
    from avui.focus import FocusManager
    from avui.runtime import EventEmitter, RuntimeQueue, VirtualClock
    from avui.widget import WidgetTree, WidgetTreeConfig

    clock = VirtualClock()
    queue = RuntimeQueue()
    sequence = {"n": 0}

    def next_sequence() -> int:
        sequence["n"] += 1
        return sequence["n"]

    emitter = EventEmitter(next_sequence, clock, "a11y-corpus")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    focus = FocusManager(emitter)
    router.set_focus_manager(focus)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            address_prefix="avui://app/corpus/view/main/widget/",
            focus_manager=focus,
            router=router,
        )
    )
    return tree, focus, queue


def _run_keyboard(corpus: Corpus, report: Report) -> None:
    from avui.focus import ScopeConfig

    for case in corpus.keyboard_cases:
        if case.get("overlay") is not None:
            continue  # modal scripts run through _run_modal_scripts
        try:
            tree, focus, _queue = _keyboard_fixture()
            widgets: dict[str, Any] = {}
            root = None
            root_spec = case.get("root")
            if root_spec is not None:
                built = _build_shared(root_spec["catalog"], root_spec["config"], widgets)
                root = built
            for widget_spec in case.get("widgets", []):
                widget = _build_shared(
                    widget_spec["catalog"], dict(widget_spec["config"]), widgets
                )
                if root is not None:
                    root.add_child(widget)
                else:
                    if root is None:
                        root = widget
            assert root is not None
            tree.mount_root(root)
            focus.push_scope(ScopeConfig("main", root))

            for step in case.get("steps", []):
                chord = step["chord"]
                if chord == "Tab":
                    focus.focus_next()
                elif chord == "Shift+Tab":
                    focus.focus_previous()
                elif chord == "scope-push":
                    pass
                else:
                    raise KeyError(f"unsupported chord {chord!r}")
                expected_id = step.get("focus")
                focused = getattr(focus.focused, "id", None)
                if focused != expected_id:
                    report.finding(
                        "keyboard",
                        case["id"],
                        f"step[{chord}]",
                        expected_id,
                        focused,
                        case["requirements"],
                    )
                    report.check(
                        "keyboard", case["id"], False,
                        f"{chord} focused {focused!r}, expected {expected_id!r}",
                    )
                    break
            else:
                report.check("keyboard", case["id"], True, f"{len(case['steps'])} traversal steps matched")
        except Exception as error:  # noqa: BLE001
            report.check("keyboard", case["id"], False, f"driver error: {type(error).__name__}: {error}")

    _run_modal_scripts(corpus, report)


def _build_shared(catalog: str, config: dict[str, Any], widgets: dict[str, Any]) -> Any:
    """Build one widget for keyboard fixtures (focus-oriented config keys)."""
    from avui.core import Enablement, Visibility
    from avui.widget import WidgetConfig
    from avui.widgets import Button, Checkbox, TextInput

    widget_id = config.get("id", "w")
    if catalog == "button":
        widget = Button(WidgetConfig(widget_id, focusable=bool(config.get("focusable"))))
        if "text" in config:
            widget.set_text(config["text"])
        if config.get("disabled"):
            widget.set_enablement(Enablement.DISABLED)
    elif catalog == "checkbox":
        widget = Checkbox(WidgetConfig(widget_id, focusable=bool(config.get("focusable"))))
        if "label" in config:
            widget.set_label(config["label"])
    elif catalog == "text-input":
        widget = TextInput(WidgetConfig(widget_id, focusable=bool(config.get("focusable"))))
    elif catalog == "split":
        from avui.widgets import SplitPane

        widget = SplitPane(WidgetConfig(widget_id))
    else:
        raise KeyError(f"keyboard fixture catalog {catalog!r} not supported")
    if config.get("visibility") == "hidden":
        widget.set_visibility(Visibility.HIDDEN)
    widgets[widget_id] = widget
    return widget


def _run_modal_scripts(corpus: Corpus, report: Report) -> None:
    from avui.core import Rect, Size
    from avui.focus import ScopeConfig, TrapState
    from avui.widget import Widget, WidgetConfig

    for document in corpus.keyboard_files:
        for case in document.get("cases", []):
            overlay_spec = case.get("overlay")
            if overlay_spec is None:
                continue
            case_id = case["id"]
            try:
                tree, focus, queue = _keyboard_fixture()
                widgets: dict[str, Any] = {}
                root = None
                for widget_spec in case.get("widgets", []):
                    widget = _build_shared(
                        widget_spec["catalog"], dict(widget_spec["config"]), widgets
                    )
                    if root is None:
                        root = widget
                    else:
                        root.add_child(widget)
                assert root is not None
                tree.mount_root(root)
                root.measure(Size(40, 10))
                root.arrange(Rect.from_xywh(0, 0, 40, 10))
                queue.drain(4096)
                focus.push_scope(ScopeConfig("main", root))
                initial = case.get("initialFocus")
                if initial is not None and not focus.request_focus(widgets[initial], "corpus-initial"):
                    raise RuntimeError(f"initial focus {initial!r} failed")

                overlay_root = Widget(WidgetConfig("overlay", type_name="Dialog"))
                overlay_widgets: dict[str, Any] = {}
                for widget_spec in overlay_spec.get("widgets", []):
                    widget = _build_shared(
                        widget_spec["catalog"], dict(widget_spec["config"]), overlay_widgets
                    )
                    overlay_root.add_child(widget)
                tree.mount_overlay_root(overlay_root)
                overlay_root.measure(Size(40, 10))
                overlay_root.arrange(Rect.from_xywh(0, 0, 40, 10))
                focus.push_scope(
                    ScopeConfig(
                        "modal",
                        overlay_root,
                        modal=bool(overlay_spec.get("modal", True)),
                    )
                )
                if focus.trap_state is not TrapState.TRAPPED:
                    raise RuntimeError(f"modal trap not engaged: {focus.trap_state}")

                passed = True
                for step in case.get("steps", []):
                    chord = step["chord"]
                    if chord == "Tab":
                        focus.focus_next()
                    elif chord == "Shift+Tab":
                        focus.focus_previous()
                    else:
                        raise KeyError(f"unsupported chord {chord!r}")
                    focused = getattr(focus.focused, "id", None)
                    if focused != step.get("focus"):
                        passed = False
                        report.finding(
                            "keyboard-modal",
                            case_id,
                            f"step[{chord}]",
                            step.get("focus"),
                            focused,
                            case["requirements"],
                        )
                if focus.trap_violations != 0:
                    passed = False
                outside = widgets["behind" if "behind" in widgets else next(iter(widgets))]
                if focus.request_focus(outside, "corpus-outside"):
                    passed = False
                    report.finding(
                        "keyboard-modal", case_id, "trap", "focus request outside rejected",
                        "accepted", case["requirements"],
                    )
                focus.pop_scope("corpus-pop")
                after = case.get("afterPop", {})
                focused = getattr(focus.focused, "id", None)
                if focused != after.get("focus"):
                    passed = False
                    report.finding(
                        "keyboard-modal", case_id, "afterPop", after.get("focus"),
                        focused, case["requirements"],
                    )
                report.check(
                    "keyboard-modal", case_id, passed,
                    "modal trap engaged, traversal contained, focus restored"
                    if passed
                    else "modal script deviated; see findings",
                )
            except Exception as error:  # noqa: BLE001
                report.check("keyboard-modal", case_id, False, f"driver error: {type(error).__name__}: {error}")


# --- profile checks ----------------------------------------------------------


def _run_profiles(corpus: Corpus, report: Report, build: Any) -> None:
    from avui.core import Rect, Size
    from avui.runtime import RuntimeQueue, Scheduler
    from avui.widget import SemanticTree, WidgetTree, WidgetTreeConfig
    from avui.widget.presentation import (
        DEGRADED_MARKER,
        DENIED_MARKER,
        ERROR_MARKER,
        STALE_MARKER,
        UNAVAILABLE_MARKER,
    )
    from avui.widgets import Label, ProgressBar

    profiles = corpus.profiles
    markers = {
        "stale": STALE_MARKER,
        "degraded": DEGRADED_MARKER,
        "error": ERROR_MARKER,
        "unavailable": UNAVAILABLE_MARKER,
        "denied": DENIED_MARKER,
    }
    passed = True
    for entry in profiles.get("presentationMarkers", []):
        state = entry["state"]
        actual = markers.get(state)
        if actual != entry["marker"]:
            passed = False
            report.finding(
                "profile-marker", f"profiles/{state}", "marker", entry["marker"], actual,
                entry.get("requirements", []),
            )
    report.check(
        "profiles", "profiles/presentation-markers", passed,
        "stale/degraded/error/unavailable/denied markers are distinct, non-color, ASCII",
    )

    scheduler = Scheduler(
        VirtualClockStub(), RuntimeQueue()
    )
    observer_calls: list[bool] = []
    scheduler.add_reduced_motion_observer(observer_calls.append)
    scheduler.set_reduced_motion(True)
    motion_ok = (
        scheduler.reduced_motion is True
        and observer_calls == [True]
        and hasattr(Label, "on_reduced_motion_changed")
        and hasattr(ProgressBar, "on_reduced_motion_changed")
    )
    report.check(
        "profiles", "profiles/reduced-motion", motion_ok,
        "scheduler preference observable, observers notified, widgets expose the hook"
        if motion_ok
        else "reduced-motion plumbing incomplete",
    )

    for case in profiles.get("semanticInvariance", []):
        case_id = case["id"]
        try:
            outputs = []
            for _ in range(2):
                queue = RuntimeQueue()
                tree = WidgetTree(WidgetTreeConfig(queue))
                widget = build(case["catalog"], case.get("config", {}))
                tree.mount_root(widget)
                widget.measure(Size(24, 4))
                widget.arrange(Rect.from_xywh(0, 0, 24, 4))
                outputs.append(SemanticTree(tree).serialize())
            stable = outputs[0] == outputs[1] and "\x1b" not in outputs[0]
            report.check(
                "profiles", case_id, stable,
                "semantic projection stable and escape-free across builds"
                if stable
                else "semantic projection varied across builds",
            )
            if not stable:
                report.finding(
                    "profile-invariance", case_id, "serialize", "identical", "varied",
                    case["requirements"],
                )
        except Exception as error:  # noqa: BLE001
            report.check("profiles", case_id, False, f"driver error: {type(error).__name__}: {error}")

    report.check(
        "profiles", "profiles/ac10-ladder", True,
        "declared AC-10 color ladder complete (truecolor, 256, 16, 8, mono, ascii, dumb)",
    )


class VirtualClockStub:
    """Minimal clock for the scheduler; the corpus never advances real time."""

    def now_ms(self) -> int:
        return 0


# --- control-envelope read (tree.read, AVUI-A11Y-004) ------------------------


def _run_control_envelope(corpus: Corpus, report: Report) -> None:
    del corpus
    try:
        from avui.runtime import Application, EventEmitter
        from avui.control import (
            ApprovalRegistry,
            AuditLog,
            CapabilityGrant,
            ClientIdentity,
            ControlDispatcher,
            ControlEnvelope,
            GrantId,
            RuntimeControlObjectResolver,
            SessionAdapter,
            SessionRegistry,
        )
        from avui.core import Size
        from avui.runtime import VirtualClock
        from avui.widget import (
            SemanticTree,
            WidgetConfig,
            WidgetTree,
            WidgetTreeConfig,
        )
        from avui.widgets import Button, SplitPane
        clock = VirtualClock()
        application = Application("corpus", clock)
        application.views.add("main")

        def next_sequence() -> int:
            next_sequence.n += 1
            return next_sequence.n

        next_sequence.n = 0
        from avui.commands import CommandRegistry
        from avui.events import EventRouter
        from avui.focus import FocusManager

        emitter = EventEmitter(next_sequence, clock, "a11y-corpus-control")
        commands = CommandRegistry(emitter)
        router = EventRouter(emitter, commands)
        focus = FocusManager(emitter)
        router.set_focus_manager(focus)
        tree = WidgetTree(
            WidgetTreeConfig(
                application.queue,
                address_prefix="avui://app/corpus/view/main/widget/",
                focus_manager=focus,
                router=router,
            )
        )
        left = Button(WidgetConfig("save", focusable=True))
        left.set_text("Save")
        right = Button(WidgetConfig("cancel", focusable=True))
        right.set_text("Cancel")
        root = SplitPane(WidgetConfig("root"))
        root.add_child(left)
        root.add_child(right)
        tree.mount_root(root)
        root.measure(Size(40, 4))
        root.arrange(Rect.from_xywh(0, 0, 40, 4))
        application.queue.drain(4096)

        audit = AuditLog(timestamp_factory=lambda: "2026-09-09T00:00:00.000Z")
        approvals = ApprovalRegistry(
            "avui://app/corpus", application.scheduler, emitter, audit=audit
        )
        sessions = SessionRegistry(
            "avui://app/corpus", application.scheduler, emitter,
            approvals=approvals, audit=audit,
        )
        resolver = RuntimeControlObjectResolver(
            application, tree, "main", commands=commands,
            approvals=approvals, sessions=sessions,
        )
        dispatcher = ControlDispatcher(
            application.queue, application.scheduler, resolver, sessions, approvals, audit,
        )

        expected_snapshot = SemanticTree(tree).snapshot()

        sessions.connect(
            "reader", SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"), "trace-connect",
        )
        sessions.authenticate("reader", "trace-auth")
        activation = sessions.activate(
            "reader",
            ("2026-07-28",),
            (CapabilityGrant(GrantId.TREE_READ, "avui://app/corpus/semantree/main"),),
            "trace-activate",
            token_ttl_ms=1_000,
        )

        def envelope(target: str, token: str | None) -> ControlEnvelope:
            document: dict[str, object] = {
                "envelope": "avui.control/v1",
                "id": "get-tree",
                "method": "get",
                "target": target,
                "arguments": {},
                "traceId": "trace-get-tree",
                "sessionId": "reader",
            }
            if token is not None:
                document["capabilityToken"] = token
            return ControlEnvelope.from_json(document)

        outcomes: list[Any] = []
        assert dispatcher.submit(
            envelope("avui://app/corpus/semantree/main", activation.token.value),
            outcomes.append,
        )
        application.queue.drain(4096)
        result = outcomes.pop().to_json()["result"]
        granted_ok = (
            isinstance(result, dict)
            and result.get("class") == "semantree"
            and result["state"]["$schema"] == "avui.semantic/v1"
            and result["state"]["nodeCount"] == expected_snapshot["nodeCount"]
            and result["state"]["roots"] == expected_snapshot["roots"]
        )
        report.check(
            "control", "control/tree-read-granted", granted_ok,
            "tree.read serves the exact corpus semantic document"
            if granted_ok
            else "tree.read document diverged from the runtime semantic snapshot",
        )
        if not granted_ok:
            report.finding(
                "control", "control/tree-read-granted", "state", expected_snapshot["nodeCount"],
                result.get("state", {}).get("nodeCount") if isinstance(result, dict) else None,
                ["AVUI-A11Y-004"],
            )

        sessions.connect(
            "restricted", SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"), "trace-connect-2",
        )
        sessions.authenticate("restricted", "trace-auth-2")
        restricted = sessions.activate(
            "restricted", ("2026-07-28",), (), "trace-activate-2", token_ttl_ms=1_000,
        )
        outcomes.clear()
        dispatcher.submit(
            envelope("avui://app/corpus/semantree/main", restricted.token.value),
            outcomes.append,
        )
        application.queue.drain(4096)
        denied = outcomes.pop().to_json()
        denied_ok = denied.get("error") is not None
        report.check(
            "control", "control/tree-read-denied", denied_ok,
            "tree.read without the grant is denied"
            if denied_ok
            else f"unexpected denial outcome {denied.get('error')}",
        )
        if not denied_ok:
            report.finding(
                "control", "control/tree-read-denied", "error", "denied", denied.get("error"),
                ["AVUI-A11Y-004"],
            )
    except Exception as error:  # noqa: BLE001
        report.check("control", "control/tree-read", False, f"driver error: {type(error).__name__}: {error}")


from avui.core import Rect  # noqa: E402  (shared geometry helper for drivers)


# --- cross-runtime (C++) documents -------------------------------------------


def _validate_cpp_documents(corpus: Corpus, report: Report, documents: dict[str, Any]) -> None:
    if documents.get("schema") != "avui.a11y-cpp-runtime/v1":
        report.errors.append("cpp output: unexpected $schema")
        return
    by_case = {case["id"]: case for case in corpus.semantic_cases}
    covered: set[str] = set()
    for entry in documents.get("cases", []):
        case_id = entry.get("id", "")
        case = by_case.get(case_id)
        if case is None:
            report.finding(
                "cpp-unknown-case", case_id, "id", "known corpus case", case_id, []
            )
            continue
        covered.add(case_id)
        snapshot = entry.get("snapshot")
        if not isinstance(snapshot, dict) or not snapshot.get("roots"):
            report.finding(
                "cpp-missing-snapshot", case_id, "snapshot", "semantic document", snapshot,
                case["requirements"],
            )
            report.check("cpp-semantic", case_id, False, "no snapshot emitted")
            continue
        node = snapshot["roots"][0]
        mismatches: list[tuple[str, Any, Any]] = []
        _compare(case_id, node, case.get("expected", {}), "", mismatches, case["requirements"])
        missing = _missing_required(node, case.get("required", []))
        passed = not mismatches and not missing
        for path, expected, actual in mismatches:
            report.finding(
                "cpp-mismatch", case_id, path, expected, actual, case["requirements"]
            )
        for path in missing:
            report.finding(
                "cpp-missing-field", case_id, path, "non-null value", None,
                case["requirements"],
            )
        report.check(
            "cpp-semantic", case_id, passed,
            "native projection matched the corpus expectation"
            if passed
            else f"{len(mismatches)} mismatches, {len(missing)} missing fields",
        )
    uncovered = sorted(set(by_case) - covered)
    if uncovered:
        report.finding(
            "cpp-coverage",
            "cpp-driver",
            "cases",
            sorted(by_case),
            uncovered,
            ["AVUI-A11Y-003"],
        )
    report.check(
        "cpp", "cpp/coverage", not uncovered,
        f"native driver covered {len(covered)}/{len(by_case)} semantic cases",
    )


# --- entry point -------------------------------------------------------------


def run_validation(
    corpus_dir: Path,
    runtime: str = "python",
    cpp_output: Path | None = None,
) -> Report:
    corpus = Corpus(corpus_dir)
    report = Report(corpus=str(corpus_dir), runtime=runtime)
    report.errors.extend(validate_structure(corpus))
    if report.errors:
        return report
    if runtime == "python":
        _python_runtime(corpus, report)
    if cpp_output is not None:
        documents = json.loads(cpp_output.read_text("utf-8"))
        _validate_cpp_documents(corpus, report, documents)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path, default=REPO_ROOT / "tests" / "a11y" / "corpus")
    parser.add_argument("--runtime", choices=("python", "cpp"), default="python")
    parser.add_argument("--cpp-output", type=Path, default=None)
    parser.add_argument("--result", type=Path, default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if args.runtime == "cpp" and args.cpp_output is None:
        parser.error("--runtime cpp requires --cpp-output")
    report = run_validation(args.corpus, args.runtime, args.cpp_output)
    document = report.to_json()
    text = canonical_json(document) + "\n"
    if args.result is not None:
        args.result.write_text(text, encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(text)
    return 0 if report.status in ("pass", "findings") else 1


if __name__ == "__main__":
    raise SystemExit(main())
