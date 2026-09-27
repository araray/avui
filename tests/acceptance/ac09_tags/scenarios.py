"""Registered AC-09 acceptance scenarios (Table 16.7, family AC-TAGS).

Four scenarios cover the catalog row end to end:

- ``AC-09-TAG-MODEL`` — tag string truth: normalization, reserved
  namespaces, and per-authority provenance (AVUI-TAG-003/004/005).
- ``AC-09-QUERY-ORDER`` — the query corpus including ``*@prod,!deprecated``,
  document-order determinism, incremental index truth, query plans, and the
  compilation complexity envelope (AVUI-TAG-007/008/009/013/014, AVUI-DOM-008).
- ``AC-09-SELECTIONS`` — live and frozen selection sets: Schema 9.1 shape,
  addressing, duplicate claimants, revision accounting, dangling members
  (AVUI-TAG-016/017/018).
- ``AC-09-GROUP-OPERATIONS`` — the group operation matrix: heterogeneous
  per-target property validation, failure isolation and accounting,
  style-class provenance, focus-first-eligible, and a real B02 recording
  of the operated tree (AVUI-TAG-019/020/021/023).

Every assertion ID names the exact requirement it evidences; every scenario
carries deterministic cleanup assertions.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from avui.geometry import Point, Rect, Size
from avui.render import Canvas, Painter, display_list_from_canvas
from avui.tags import (
    GroupOperationError,
    Provenance,
    SelectionMode,
    Tag,
    TagError,
    TagErrorReason,
    compile_widget_targeting,
    describe,
    is_reserved_namespace,
    normalize_tag,
)

from .support import (
    TagFixture,
    make_bare_widget_fixture,
    make_tag_fixture,
)

# Deterministic query corpus over the fixed tree. Document order is
# root, header, main, metrics, alerts, staging, refresh, help, footer.
QUERY_CORPUS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("prod,!deprecated", ("header", "metrics", "refresh")),
    ("*@prod,!deprecated", ("header", "metrics", "refresh")),
    ("prod , !deprecated", ("header", "metrics", "refresh")),
    ("agent:*", ("refresh", "footer")),
    ("#refresh", ("refresh",)),
    ("Table.metrics", ("metrics",)),
    ("Table,metrics", ("metrics",)),
    (":disabled", ("alerts",)),
    ("prod,from(plugin)", ("refresh",)),
    ("(prod|staging),!deprecated", ("header", "metrics", "staging", "refresh")),
    ("Button:disabled", ()),
    ("!prod", ("root", "main", "staging", "help", "footer")),
)

DOCUMENT_ORDER = (
    "root",
    "header",
    "main",
    "metrics",
    "alerts",
    "staging",
    "refresh",
    "help",
    "footer",
)


def _query_ids(fixture: TagFixture, query: str) -> tuple[str, ...]:
    compiled = compile_widget_targeting(query, fixture.index.types)
    assert compiled.matcher is not None, f"corpus query {query!r} must compile"
    return fixture.index.query(compiled.matcher).ids


def _tag_model_scenario(registry: ScenarioRegistry) -> None:
    fixture: TagFixture | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal fixture
        fixture = make_bare_widget_fixture()

    def normalize_truth(context: ScenarioContext) -> None:
        assert fixture is not None
        cases: tuple[tuple[str, str], ...] = (
            ("  prod  ", "prod"),
            ("Agent:Planner", "agent:planner"),
            ("os:LINUX", "os:linux"),
            ("node-42_Backup.v2", "node-42_backup.v2"),
        )
        observed = tuple(
            (raw, normalize_tag(raw, "ac09 corpus")) for raw, _ in cases
        )
        context.assert_equal(
            "AVUI-TAG-003.normalization-corpus",
            cases,
            observed,
        )
        rejections: tuple[tuple[str, TagErrorReason], ...] = (
            ("", TagErrorReason.EMPTY),
            ("a:b:c", TagErrorReason.TOO_MANY_SEGMENTS),
            ("a:", TagErrorReason.EMPTY_SEGMENT),
            ("bad tag", TagErrorReason.INVALID_CHARACTER),
            ("x" * 65, TagErrorReason.TOO_LONG),
            ("x" * 33, TagErrorReason.SEGMENT_TOO_LONG),
        )
        observed_rejections: list[tuple[str, str]] = []
        for raw, _reason in rejections:
            try:
                normalize_tag(raw, "ac09 corpus")
            except TagError as error:
                observed_rejections.append((raw, error.reason.value))
        context.assert_equal(
            "AVUI-TAG-003.rejection-corpus",
            tuple((raw, reason.value) for raw, reason in rejections),
            tuple(observed_rejections),
        )
        parsed = Tag.parse("Agent:Planner", "ac09 corpus")
        context.assert_equal(
            "AVUI-TAG-003.tag-anatomy",
            {"text": "agent:planner", "namespace": "agent", "name": "planner", "bare": False},
            {
                "text": parsed.text,
                "namespace": parsed.namespace,
                "name": parsed.name,
                "bare": parsed.bare,
            },
        )

    def reserved_namespaces(context: ScenarioContext) -> None:
        assert fixture is not None
        context.assert_equal(
            "AVUI-TAG-004.reserved-set",
            {"user": True, "sys": True, "avui": True, "agent": False, "os": False},
            {
                namespace: is_reserved_namespace(namespace)
                for namespace in ("user", "sys", "avui", "agent", "os")
            },
        )
        observed: list[tuple[str, str]] = []
        for authority in Provenance:
            try:
                fixture.root.assign_tag("sys:lifecycle", authority)
            except TagError as error:
                observed.append((authority.value, error.reason.value))
            try:
                fixture.root.assign_tag("avui:standard", authority)
            except TagError as error:
                observed.append((authority.value, error.reason.value))
        context.assert_equal(
            "AVUI-TAG-004.framework-namespaces-rejected",
            tuple(
                (authority.value, TagErrorReason.RESERVED_NAMESPACE.value)
                for authority in Provenance
                for _tag in ("sys:lifecycle", "avui:standard")
            ),
            tuple(observed),
        )
        assert fixture.root.assign_tag("user:pin", Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-004.user-namespace-open-to-application",
            (("user:pin", "code"),),
            tuple(
                (assignment.tag.text, assignment.provenance.value)
                for assignment in fixture.root.tag_assignments
                if assignment.tag.namespace == "user"
            ),
        )

    def provenance_authority(context: ScenarioContext) -> None:
        assert fixture is not None
        panel = fixture.root
        assert panel.assign_tag("prod", Provenance.CONFIG)
        assert panel.assign_tag("prod", Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-005.multi-authority-assignments-recorded",
            (("config", "prod"), ("code", "prod")),
            tuple(
                (assignment.provenance.value, assignment.tag.text)
                for assignment in panel.tag_assignments
                if assignment.tag.text == "prod"
            ),
        )
        assert panel.unassign_tag("prod", Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-005.removal-removes-only-own-authority",
            ("config",),
            tuple(
                assignment.provenance.value
                for assignment in panel.tag_assignments
                if assignment.tag.text == "prod"
            ),
        )
        assert not panel.unassign_tag("prod", Provenance.CODE)
        compiled = compile_widget_targeting("prod,from(config)", fixture.index.types)
        assert compiled.matcher is not None
        from_plugin = compile_widget_targeting(
            "prod,from(plugin)", fixture.index.types
        )
        assert from_plugin.matcher is not None
        context.assert_equal(
            "AVUI-TAG-005.from-predicate-truth",
            {"from(config)": ("panel",), "from(plugin)": ()},
            {
                "from(config)": fixture.index.query(compiled.matcher).ids,
                "from(plugin)": fixture.index.query(from_plugin.matcher).ids,
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        assert fixture is not None
        fixture.tree.shutdown_unmount_all()
        context.assert_equal(
            "AVUI-TAG-013.cleanup-index-empty",
            0,
            fixture.index.mounted_count,
        )
        fixture.selections.close()
        fixture.tree.close()

    registry.register(
        ScenarioDefinition(
            id="AC-09-TAG-MODEL",
            title="Tag namespace, normalization, and provenance truth",
            family="AC-TAGS",
            requirements=("AVUI-TAG-003", "AVUI-TAG-004", "AVUI-TAG-005"),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="normalize-truth", run=normalize_truth),
                Step(id="reserved-namespaces", run=reserved_namespaces),
                Step(id="provenance-authority", run=provenance_authority),
            ),
            cleanup=cleanup,
        )
    )


def _query_order_scenario(registry: ScenarioRegistry) -> None:
    fixture: TagFixture | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal fixture
        fixture = make_tag_fixture()

    def corpus(context: ScenarioContext) -> None:
        assert fixture is not None
        observed = {
            query: _query_ids(fixture, query) for query, _ in QUERY_CORPUS
        }
        context.assert_equal(
            "AVUI-TAG-007.query-corpus-truth-table",
            {query: ids for query, ids in QUERY_CORPUS},
            observed,
        )
        compact = compile_widget_targeting("Table.metrics", fixture.index.types)
        desugared = compile_widget_targeting("Table,metrics", fixture.index.types)
        assert compact.matcher is not None and desugared.matcher is not None

        def shape(matcher: Any) -> dict[str, Any]:
            # The normalized AST — not the retained surface text — is the
            # matcher identity per [file 08, §9.2.1].
            return {
                "atoms": matcher.atom_count,
                "ast": describe(matcher.root),
            }

        context.assert_equal(
            "AVUI-TAG-009.compact-form-desugars-to-same-matcher",
            shape(desugared.matcher),
            shape(compact.matcher),
        )
        spaced = compile_widget_targeting("prod , !deprecated", fixture.index.types)
        tight = compile_widget_targeting("prod,!deprecated", fixture.index.types)
        assert spaced.matcher is not None and tight.matcher is not None
        context.assert_equal(
            "AVUI-TAG-009.whitespace-normalizes-to-one-query",
            shape(tight.matcher),
            shape(spaced.matcher),
        )

    def document_order_and_incremental_index(context: ScenarioContext) -> None:
        assert fixture is not None
        any_query = compile_widget_targeting("*", fixture.index.types)
        assert any_query.matcher is not None
        first = fixture.index.query(any_query.matcher)
        second = fixture.index.query(any_query.matcher)
        context.assert_equal(
            "AVUI-DOM-008.document-order-preorder",
            DOCUMENT_ORDER,
            first.ids,
        )
        context.assert_equal(
            "AVUI-TAG-009.evaluation-is-repeatable",
            first.ids,
            second.ids,
        )
        generation_before = fixture.index.generation
        fresh = Tag.parse("prod")
        extra = fixture.tree.find("staging")
        assert extra is not None
        extra.assign_tag(fresh, Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-013.mutation-bumps-generation-once",
            generation_before + 1,
            fixture.index.generation,
        )
        context.assert_equal(
            "AVUI-TAG-013.new-membership-visible-immediately",
            ("header", "metrics", "staging", "refresh"),
            _query_ids(fixture, "prod,!deprecated"),
        )
        detached = fixture.tree.unmount("staging")
        assert detached is not None
        context.assert_equal(
            "AVUI-TAG-013.unmount-never-leaves-stale-membership",
            ("header", "metrics", "refresh"),
            _query_ids(fixture, "prod,!deprecated"),
        )

    def plans_and_bounds(context: ScenarioContext) -> None:
        assert fixture is not None
        planned = compile_widget_targeting("prod,!deprecated", fixture.index.types)
        assert planned.matcher is not None
        plan = fixture.index.query(planned.matcher).plan
        context.assert_equal(
            "AVUI-TAG-014.plan-drives-from-smallest-indexable-term",
            {
                "driving_term": "tag:prod",
                "residual_filters": ["not(tag:deprecated)"],
                "tree_scan_fallback": False,
            },
            {
                "driving_term": plan.driving_term,
                "residual_filters": list(plan.residual_filters),
                "tree_scan_fallback": plan.tree_scan_fallback,
            },
        )
        negation = compile_widget_targeting("!deprecated", fixture.index.types)
        assert negation.matcher is not None
        negation_plan = fixture.index.query(negation.matcher).plan
        context.assert_equal(
            "AVUI-TAG-014.negation-only-plan-reports-tree-scan",
            True,
            negation_plan.tree_scan_fallback,
        )
        oversized = ",".join(f"t{number}" for number in range(65))
        observed = compile_widget_targeting(oversized, fixture.index.types)
        context.assert_equal(
            "AVUI-TAG-008.atom-bound-is-a-compile-error",
            False,
            observed.ok,
        )
        too_long = ",".join(["prod"] * 128)
        long_observed = compile_widget_targeting(too_long, fixture.index.types)
        context.assert_equal(
            "AVUI-TAG-008.length-bound-is-a-compile-error",
            False,
            long_observed.ok,
        )

    def cleanup(context: ScenarioContext) -> None:
        assert fixture is not None
        fixture.tree.shutdown_unmount_all()
        context.assert_equal(
            "AVUI-TAG-013.cleanup-index-empty",
            0,
            fixture.index.mounted_count,
        )
        fixture.selections.close()
        fixture.tree.close()

    registry.register(
        ScenarioDefinition(
            id="AC-09-QUERY-ORDER",
            title="Query corpus, document order, index truth, and plans",
            family="AC-TAGS",
            requirements=(
                "AVUI-DOM-008",
                "AVUI-TAG-007",
                "AVUI-TAG-008",
                "AVUI-TAG-009",
                "AVUI-TAG-013",
                "AVUI-TAG-014",
            ),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="corpus", run=corpus),
                Step(id="document-order-and-incremental-index", run=document_order_and_incremental_index),
                Step(id="plans-and-bounds", run=plans_and_bounds),
            ),
            cleanup=cleanup,
        )
    )


def _selections_scenario(registry: ScenarioRegistry) -> None:
    fixture: TagFixture | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal fixture
        fixture = make_tag_fixture()

    def frozen_capture(context: ScenarioContext) -> None:
        assert fixture is not None
        frozen = fixture.selections.freeze("quarantine-wave", "*@prod,!deprecated")
        document = frozen.to_json()
        context.assert_equal(
            "AVUI-TAG-016.frozen-address-and-mode",
            {
                "$schema": "avui.selection/v1",
                "address": "avui://app/fleet/selection/quarantine-wave",
                "mode": "frozen",
                "revision": 0,
                "query": "prod,!deprecated",
                "provenance": "code",
            },
            {key: document[key] for key in (
                "$schema", "address", "mode", "revision", "query", "provenance"
            )},
        )
        context.assert_equal(
            "AVUI-TAG-018.members-document-order-reasons-and-ranks",
            [
                {"widget": "header", "reasons": ["tag:prod"], "rank": 1},
                {"widget": "metrics", "reasons": ["tag:prod"], "rank": 3},
                {"widget": "refresh", "reasons": ["tag:prod"], "rank": 6},
            ],
            [
                {
                    "widget": member.widget,
                    "reasons": list(member.reasons),
                    "rank": member.rank,
                }
                for member in frozen.members
            ],
        )

    def duplicate_claimants(context: ScenarioContext) -> None:
        assert fixture is not None
        from avui.tags import SelectionError

        observed: list[str] = []
        try:
            fixture.selections.create(
                "quarantine-wave",
                "other-name",
                SelectionMode.FROZEN,
                "prod",
            )
        except SelectionError as error:
            observed.append("id:" + str(error))
        try:
            fixture.selections.create(
                "other-id",
                "quarantine-wave",
                SelectionMode.FROZEN,
                "prod",
            )
        except SelectionError as error:
            observed.append("name:" + str(error))
        context.assert_equal(
            "AVUI-TAG-016.duplicate-id-and-name-name-both-claimants",
            [
                (
                    "id:selection.duplicate-id: existing claimant "
                    "{id='quarantine-wave', name='quarantine-wave'}, incoming "
                    "claimant {id='quarantine-wave', name='other-name'}"
                ),
                (
                    "name:selection.duplicate-name: existing claimant "
                    "{id='quarantine-wave', name='quarantine-wave'}, incoming "
                    "claimant {id='other-id', name='quarantine-wave'}"
                ),
            ],
            observed,
        )

    def live_revision_accounting(context: ScenarioContext) -> None:
        assert fixture is not None
        live = fixture.selections.live("watch-wave", "prod,!deprecated")
        context.assert_equal(
            "AVUI-TAG-017.live-initial-membership",
            ("header", "metrics", "refresh"),
            tuple(member.widget for member in live.members),
        )
        fixture.footer.assign_tag("agent:audit", Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-017.revision-bumps-only-on-membership-change",
            {"revision": 0, "matched": 3, "dangling": 0},
            {
                "revision": live.revision,
                "matched": live.stats.matched,
                "dangling": live.stats.dangling,
            },
        )
        fixture.metrics.assign_tag("deprecated", Provenance.CODE)
        context.assert_equal(
            "AVUI-TAG-017.membership-change-bumps-revision",
            {"revision": 1, "members": ("header", "refresh")},
            {
                "revision": live.revision,
                "members": tuple(member.widget for member in live.members),
            },
        )

    def dangling_members(context: ScenarioContext) -> None:
        assert fixture is not None
        frozen = fixture.selections.at_name("quarantine-wave")
        detached = fixture.tree.unmount("refresh")
        assert detached is not None
        context.assert_equal(
            "AVUI-TAG-017.frozen-membership-unchanged-dangling-counted",
            {"members": ("header", "metrics", "refresh"), "matched": 2, "dangling": 1},
            {
                "members": tuple(member.widget for member in frozen.members),
                "matched": frozen.stats.matched,
                "dangling": frozen.stats.dangling,
            },
        )
        result = fixture.groups.hide(frozen)
        context.assert_equal(
            "AVUI-TAG-017.dangling-members-are-skipped-not-fatal",
            {"requested": 3, "applied": 2, "skipped": 1, "failed": 0},
            {
                "requested": result.requested,
                "applied": result.applied,
                "skipped": result.skipped,
                "failed": result.failed,
            },
        )
        context.assert_equal(
            "AVUI-TAG-017.dangling-target-visibility-untouched",
            ("VISIBLE", "HIDDEN", "HIDDEN"),
            (
                detached.visibility.value,
                fixture.header.visibility.value,
                fixture.metrics.visibility.value,
            ),
        )

    def cleanup(context: ScenarioContext) -> None:
        assert fixture is not None
        fixture.tree.shutdown_unmount_all()
        context.assert_equal(
            "AVUI-TAG-013.cleanup-index-empty",
            0,
            fixture.index.mounted_count,
        )
        context.assert_equal(
            "AVUI-TAG-016.cleanup-registry-holds-exactly-created-sets",
            2,
            fixture.selections.size,
        )
        fixture.selections.close()
        fixture.tree.close()

    registry.register(
        ScenarioDefinition(
            id="AC-09-SELECTIONS",
            title="Live and frozen selection sets with dangling members",
            family="AC-TAGS",
            requirements=("AVUI-TAG-016", "AVUI-TAG-017", "AVUI-TAG-018"),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="frozen-capture", run=frozen_capture),
                Step(id="duplicate-claimants", run=duplicate_claimants),
                Step(id="live-revision-accounting", run=live_revision_accounting),
                Step(id="dangling-members", run=dangling_members),
            ),
            cleanup=cleanup,
        )
    )


def _group_operations_scenario(registry: ScenarioRegistry) -> None:
    fixture: TagFixture | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal fixture
        fixture = make_tag_fixture()
        fixture.groups.show("*")

    def heterogeneous_property_set(context: ScenarioContext) -> None:
        assert fixture is not None
        result = fixture.groups.set_property("*@prod,!deprecated", "accent", "warn")
        context.assert_equal(
            "AVUI-TAG-019.heterogeneous-counts-fully-accounted",
            {
                "requested": 3,
                "applied": 2,
                "skipped": 1,
                "failed": 0,
                "accounted": True,
            },
            {
                "requested": result.requested,
                "applied": result.applied,
                "skipped": result.skipped,
                "failed": result.failed,
                "accounted": result.fully_accounted,
            },
        )
        context.assert_equal(
            "AVUI-TAG-020.missing-property-skipped-in-document-order",
            [
                ("header", "applied", "tag.group.applied"),
                ("metrics", "applied", "tag.group.applied"),
                ("refresh", "skipped", "tag.group.property_missing"),
            ],
            [
                (
                    record.address.rsplit("/", 1)[-1],
                    record.status.value,
                    record.code,
                )
                for record in result.records
            ],
        )
        invalid = fixture.groups.set_property(
            "*@prod,!deprecated", "accent", "forbidden"
        )
        context.assert_equal(
            "AVUI-TAG-020.per-target-validation-failure-isolated",
            {
                "requested": 3,
                "applied": 1,
                "skipped": 1,
                "failed": 1,
                "header_value": "warn",
                "metrics_value": "forbidden",
            },
            {
                "requested": invalid.requested,
                "applied": invalid.applied,
                "skipped": invalid.skipped,
                "failed": invalid.failed,
                "header_value": fixture.header_accent.get(),
                "metrics_value": fixture.metrics_accent.get(),
            },
        )

    def style_class_matrix(context: ScenarioContext) -> None:
        assert fixture is not None
        frozen = fixture.selections.freeze("attention-wave", "*@prod,!deprecated")
        rejected = False
        try:
            fixture.groups.apply_style_class(frozen, "sys:attention")
        except (GroupOperationError, TagError):
            rejected = True
        context.assert_equal(
            "AVUI-TAG-023.invalid-tag-rejected-before-any-application",
            True,
            rejected,
        )
        applied = fixture.groups.apply_style_class(frozen, "attention")
        context.assert_equal(
            "AVUI-TAG-023.style-class-applied-with-code-provenance",
            {
                "requested": 3,
                "applied": 3,
                "provenance": ("code", "code", "code"),
            },
            {
                "requested": applied.requested,
                "applied": applied.applied,
                "provenance": tuple(
                    assignment.provenance.value
                    for member in ("header", "metrics", "refresh")
                    for widget in (fixture.tree.find(member),)
                    if widget is not None
                    for assignment in widget.tag_assignments
                    if assignment.tag.text == "attention"
                ),
            },
        )
        style_marks = [
            entry for entry in fixture.invalidations if entry[0] == "style"
        ]
        context.assert_equal(
            "AVUI-TAG-023.style-application-marks-style-invalidation",
            3,
            len(style_marks),
        )
        assert fixture.header.assign_tag("attention", Provenance.THEME)
        removed = fixture.groups.remove_style_class(frozen, "attention")
        context.assert_equal(
            "AVUI-TAG-023.removal-keeps-other-authorities",
            {
                "requested": 3,
                "applied": 3,
                "header_attention": ("theme",),
                "metrics_attention": (),
            },
            {
                "requested": removed.requested,
                "applied": removed.applied,
                "header_attention": tuple(
                    assignment.provenance.value
                    for assignment in fixture.header.tag_assignments
                    if assignment.tag.text == "attention"
                ),
                "metrics_attention": tuple(
                    assignment.provenance.value
                    for assignment in fixture.metrics.tag_assignments
                    if assignment.tag.text == "attention"
                ),
            },
        )
        again = fixture.groups.remove_style_class(frozen, "attention")
        context.assert_equal(
            "AVUI-TAG-023.removal-is-idempotent",
            (3, 3, 0, 0),
            (again.requested, again.applied, again.skipped, again.failed),
        )

    def focus_first_eligible(context: ScenarioContext) -> None:
        assert fixture is not None
        frozen = fixture.selections.at_name("attention-wave")
        focused = fixture.groups.focus_first_eligible(frozen)
        focused_id = (
            "" if fixture.focus.focused is None else fixture.focus.focused.identifier
        )
        context.assert_equal(
            "AVUI-TAG-021.first-eligible-member-in-document-order",
            {"applied": 1, "focused": "metrics"},
            {"applied": focused.applied, "focused": focused_id},
        )
        ineligible = fixture.groups.focus_first_eligible("#alerts")
        after_id = (
            "" if fixture.focus.focused is None else fixture.focus.focused.identifier
        )
        context.assert_equal(
            "AVUI-TAG-021.no-eligible-member-leaves-focus-unchanged",
            {"applied": 0, "focused": "metrics"},
            {"applied": ineligible.applied, "focused": after_id},
        )
        context.assert_equal(
            "AVUI-TAG-021.no-eligible-diagnostic-emitted",
            True,
            "tag.group.no_eligible_focus" in fixture.diagnostics,
        )

    def capture_recording(context: ScenarioContext) -> None:
        assert fixture is not None
        recorder = context.adapters("recorder")
        viewport = Size(80, 24)
        fixture.groups.show("*")

        capture_sequence = 0

        def capture() -> bool:
            nonlocal capture_sequence
            capture_sequence += 1
            for root in fixture.tree.roots:
                root.measure(viewport)
                root.arrange(Rect(Point(), viewport))
            canvas = Canvas(viewport)
            painter = Painter(canvas, canvas.bounds)
            for root in fixture.tree.roots:
                root.paint(painter)
            frame = display_list_from_canvas(canvas)
            # Frame sequences must strictly increase inside one recording
            # envelope ([file 13], avui.record/v1 clock stream).
            sequenced = replace(frame, seq=capture_sequence)
            return recorder.capture_frame(fixture.clock.now_ms, sequenced)

        first = capture()
        fixture.clock.advance(100)
        fixture.groups.hide("#refresh")
        fixture.drain()
        fixture.clock.advance(100)
        second = capture()
        context.assert_equal(
            "AVUI-TEST-029.recording-captures-operated-tree",
            (True, True),
            (first, second),
        )

    def cleanup(context: ScenarioContext) -> None:
        assert fixture is not None
        fixture.tree.shutdown_unmount_all()
        context.assert_equal(
            "AVUI-TAG-013.cleanup-index-empty",
            0,
            fixture.index.mounted_count,
        )
        context.assert_equal(
            "AVUI-TAG-016.cleanup-registry-holds-exactly-created-sets",
            1,
            fixture.selections.size,
        )
        fixture.selections.close()
        fixture.tree.close()

    registry.register(
        ScenarioDefinition(
            id="AC-09-GROUP-OPERATIONS",
            title="Group operation matrix with focus-first eligibility and recording",
            family="AC-TAGS",
            requirements=(
                "AVUI-TAG-019",
                "AVUI-TAG-020",
                "AVUI-TAG-021",
                "AVUI-TAG-023",
                "AVUI-TEST-029",
            ),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time", "recording"),
            setup=setup,
            steps=(
                Step(id="heterogeneous-property-set", run=heterogeneous_property_set),
                Step(id="style-class-matrix", run=style_class_matrix),
                Step(id="focus-first-eligibility", run=focus_first_eligible),
                Step(id="capture-recording", run=capture_recording),
            ),
            cleanup=cleanup,
        )
    )


def build_ac09_registry() -> ScenarioRegistry:
    """Register every AC-09 scenario once."""

    registry = ScenarioRegistry()
    _tag_model_scenario(registry)
    _query_order_scenario(registry)
    _selections_scenario(registry)
    _group_operations_scenario(registry)
    return registry


__all__ = [
    "build_ac09_registry",
]
