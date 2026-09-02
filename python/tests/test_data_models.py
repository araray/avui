"""Native observable models and stable-key collection contracts."""

from __future__ import annotations

import gc
import math
import weakref

import pytest

from avui.data import (
    ColumnMeta,
    EvictionPolicy,
    KeyedListModel,
    MODEL_NOTIFICATION_RECOVERY_MS,
    MergePolicy,
    Model,
    ModelError,
    ModelRegistry,
    ObjectModel,
    ScalarModel,
    SelectionModel,
    StreamModel,
    TableModel,
    TreeModel,
    ValidationModel,
    json_type_matches,
    json_type_name,
)
from avui.runtime import (
    Application,
    Lane,
    Message,
    PostResult,
    VirtualClock,
    lane_capacity,
)


def test_json_types_are_exact_and_keep_bool_distinct_from_number() -> None:
    assert json_type_matches("value", "string")
    assert json_type_matches(3, "int")
    assert json_type_matches(3, "float")
    assert json_type_matches(3.5, "number")
    assert json_type_matches(True, "bool")
    assert not json_type_matches(True, "int")
    assert not json_type_matches(math.nan, "number")
    assert not json_type_matches((1, 2), "array")
    assert json_type_name(None) == "null"
    assert json_type_name(1.5) == "float"
    assert json_type_name(object()) == "non-json"


def test_scalar_model_validates_paths_and_isolates_mutable_values() -> None:
    model = ScalarModel("settings", "object", {"net": {"host": "edge"}})
    notifications: list[int] = []
    model.subscribe(lambda changed: notifications.append(changed.version))

    assert model.value_at("net.host") == "edge"
    assert model.value_at("net.missing") is None
    assert model.set_value_at("net.host", "core")
    assert model.value_at("net.host") == "core"
    assert notifications == [1]
    assert not model.set_value_at("net.host", "core")
    assert notifications == [1]

    projected = model.value
    assert isinstance(projected, dict)
    projected["net"] = "mutated"
    assert model.value_at("net.host") == "core"

    with pytest.raises(ModelError, match="cannot set path"):
        model.set_value_at("net.missing[3]", True)
    with pytest.raises(ModelError, match="type mismatch"):
        model.set("wrong")
    with pytest.raises(ModelError, match="trailing separator"):
        model.value_at("net.")


def test_model_paths_support_exact_json_pointer_tokens() -> None:
    model = ScalarModel(
        "document",
        "object",
        {
            "items": [{"a/b": {"~name": "first"}}],
            "0": "object-field",
        },
    )

    assert model.value_at("/items/0/a~1b/~0name") == "first"
    assert model.value_at("/0") == "object-field"
    assert model.value_at("/items/00") is None
    assert model.value_at("/items/-") is None
    assert model.set_value_at("/items/0/a~1b/~0name", "updated")
    assert model.value_at("/items/0/a~1b/~0name") == "updated"
    with pytest.raises(ModelError, match="cannot set path"):
        model.set_value_at("/missing/leaf", True)
    with pytest.raises(ModelError, match="invalid escape"):
        model.value_at("/items/~2")


def test_scalar_validator_rejects_without_mutation() -> None:
    model = ScalarModel(
        "percent",
        "float",
        0.0,
        lambda value: (
            "out of range"
            if isinstance(value, (int, float)) and not 0 <= value <= 100
            else None
        ),
    )
    with pytest.raises(ModelError, match="out of range"):
        model.set(150)
    assert model.value == 0.0
    assert model.version == 0
    assert model.set(50)


def test_object_model_fields_paths_and_exact_json() -> None:
    model = ObjectModel("form", {"name": "a", "items": [{"v": 1}]})
    assert model.field_names == ("items", "name")
    assert model.set_field("name", "b")
    assert not model.set_field("name", "b")
    assert model.set_value_at("items[0].v", 2)
    assert model.value_at("items[0].v") == 2
    assert model.remove_field("name")
    assert not model.remove_field("name")
    assert model.set_field("identity", True)
    version = model.version
    assert model.set_field("identity", 1)
    assert model.version == version + 1  # JSON bool and number are distinct.
    assert not model.set_field("identity", 1.0)  # Equal JSON numbers unify.
    with pytest.raises(ModelError, match="exact finite JSON"):
        model.set_field("bad", float("inf"))
    with pytest.raises(ModelError, match="must be an object"):
        ObjectModel("bad", [])


def test_keyed_list_upsert_preserves_order_identity_and_value_isolation() -> None:
    model = KeyedListModel("rows", "id")
    assert model.upsert({"id": 1, "value": "first"})
    assert model.upsert({"id": 2, "value": "second"})
    assert model.upsert({"id": 1.0, "value": "replaced"})
    assert model.keys == (1.0, 2)
    assert model.at(0)["value"] == "replaced"
    assert model.find(1) == 0

    # JSON boolean identity is distinct from JSON numeric identity.
    assert model.upsert({"id": True, "value": "boolean"})
    assert model.find(True) == 2
    assert model.find(1) == 0

    copy = model.get(2)
    assert copy is not None
    copy["value"] = "outside"
    assert model.get(2) == {"id": 2, "value": "second"}

    assert not model.upsert({"value": "missing"})
    assert not model.upsert({"id": None})
    assert not model.upsert({"id": []})
    assert model.malformed_count == 3
    assert model.remove(2)
    assert not model.remove(2)


def test_keyed_list_buffer_bounds_identity_and_loss_accounting() -> None:
    model = KeyedListModel("rows", "id", 2, EvictionPolicy.DROP_OLDEST)
    assert model.upsert({"id": "a"})
    assert model.upsert({"id": "b"})
    before = {item.record["id"]: item.seq for item in model.buffer.records}
    assert model.upsert({"id": "b", "value": 2})
    assert model.buffer.records[1].seq == before["b"]
    assert model.upsert({"id": "c"})
    assert model.keys == ("b", "c")
    assert model.buffer.dropped == 1
    assert tuple(item.seq for item in model.buffer.records) == (1, 2)
    projection = model.to_json()
    assert isinstance(projection, dict)
    assert projection["capacity"] == 2
    assert projection["eviction"] == "drop-oldest"
    assert projection["dropped"] == 1
    assert projection["buffer_records"] == [
        {"seq": 1, "record": {"id": "b", "value": 2}},
        {"seq": 2, "record": {"id": "c"}},
    ]
    model.sort_by(lambda left, right: str(left["id"]) > str(right["id"]))
    assert model.keys == ("c", "b")
    assert model.buffer.find_by_seq(1) == 1
    assert model.buffer.find_by_seq(2) == 0

    first = KeyedListModel("first", "id", 1, EvictionPolicy.DROP_NEWEST)
    assert first.upsert({"id": 1})
    assert not first.upsert({"id": 2})
    assert first.keys == (1,) and first.buffer.dropped == 1

    blocked = KeyedListModel("blocked", "id", 1, EvictionPolicy.BLOCK)
    blocked.replace_all([{"id": 1}])
    with pytest.raises(ModelError, match="blocking buffer capacity"):
        blocked.replace_all([{"id": 2}, {"id": 3}])
    assert blocked.keys == (1,)


def test_keyed_list_summarize_marker_keeps_a_stable_key() -> None:
    model = KeyedListModel("summary", "id", 3, EvictionPolicy.SUMMARIZE)
    model.replace_all([{"id": index} for index in range(5)])
    assert model.size == 3
    assert model.buffer.dropped == 3
    assert model.buffer.summarized == 3
    assert len(model.keys) == 3
    marker = model.at(0)
    assert marker["_summary"] is True
    assert isinstance(marker["id"], str)


def test_keyed_list_replacement_enforces_unique_keys_atomically() -> None:
    model = KeyedListModel("rows", "id")
    versions: list[int] = []
    model.subscribe(lambda changed: versions.append(changed.version))
    model.replace_all(
        [
            {"id": "a", "value": 1},
            {"id": "b", "value": 2},
            {"id": "a", "value": 3},
            {"missing": True},
        ]
    )
    assert model.records == (
        {"id": "a", "value": 3},
        {"id": "b", "value": 2},
    )
    assert model.key_collisions == 1
    assert model.malformed_count == 1
    assert versions == [1]

    def descending_id(first: dict[str, object], second: dict[str, object]) -> bool:
        first_id = first["id"]
        second_id = second["id"]
        assert isinstance(first_id, str)
        assert isinstance(second_id, str)
        return first_id > second_id

    model.sort_by(descending_id)  # type: ignore[arg-type]
    assert model.keys == ("b", "a")
    assert model.find("a") == 1


def test_keyed_list_merge_algebra_is_atomic_and_last_record_wins() -> None:
    model = KeyedListModel("rows", "key")
    seen: list[tuple[int, tuple[object, ...]]] = []
    model.subscribe(lambda changed: seen.append((changed.version, model.keys)))

    outcome = model.apply_merge(
        [
            {"key": "a", "value": 1},
            {"key": "b", "value": 2},
            {"key": "a", "value": 3},
            {"bad": True},
        ],
        MergePolicy.UPSERT,
    )
    assert outcome.ok
    assert (outcome.applied, outcome.malformed, outcome.key_collisions) == (2, 1, 1)
    assert model.records == (
        {"key": "a", "value": 3},
        {"key": "b", "value": 2},
    )
    assert seen == [(1, ("a", "b"))]

    outcome = model.apply_merge(
        [{"key": "a", "value": 9}, {"key": "c", "value": 4}],
        MergePolicy.UPSERT,
    )
    assert outcome.applied == 2
    assert model.keys == ("a", "b", "c")
    assert model.at(0)["value"] == 9

    replaced = model.apply_merge([{"key": "z"}], MergePolicy.REPLACE)
    assert replaced.ok and list(model.keys) == ["z"]
    before = model.version
    assert not model.apply_merge({"key": "x"}, MergePolicy.UPSERT).ok
    assert not model.apply_merge([], MergePolicy.APPEND).ok
    assert model.version == before


def test_tree_model_structure_moves_cycles_and_subtree_removal() -> None:
    tree = TreeModel("fs", "name")
    versions: list[int] = []
    tree.subscribe(lambda changed: versions.append(changed.version))

    assert tree.add_node({"name": "root"})
    assert tree.add_node({"name": "usr"}, "root")
    assert tree.add_node({"name": "etc"}, "root")
    assert tree.add_node({"name": "bin"}, "usr")
    assert tree.size == 4
    assert tree.roots == ("root",)
    assert tree.children_of("root") == ("usr", "etc")
    assert tree.parent_of("bin") == "usr"
    assert versions == [1, 2, 3, 4]

    before = tree.version
    with pytest.raises(ModelError, match="duplicate"):
        tree.add_node({"name": "usr"}, "root")
    with pytest.raises(ModelError, match="parent key not found"):
        tree.add_node({"name": "tmp"}, "missing")
    assert tree.version == before

    assert tree.move_node("usr", "etc")
    assert tree.children_of("root") == ("etc",)
    assert tree.children_of("etc") == ("usr",)
    assert tree.parent_of("bin") == "usr"
    with pytest.raises(ModelError, match="cycle"):
        tree.move_node("etc", "usr")
    with pytest.raises(ModelError, match="cycle"):
        tree.move_node("etc", "bin")

    parent_before = tree.parent_of("bin")
    children_before = tree.children_of("usr")
    before = tree.version
    assert tree.update_node("bin", {"name": "bin", "label": "Binary"})
    assert tree.get("bin") == {"name": "bin", "label": "Binary"}
    assert tree.parent_of("bin") == parent_before
    assert tree.children_of("usr") == children_before
    assert tree.version == before + 1
    assert not tree.update_node("bin", {"name": "bin", "label": "Binary"})
    assert tree.version == before + 1
    with pytest.raises(ModelError, match="preserve"):
        tree.update_node("bin", {"name": "other"})
    with pytest.raises(ModelError, match="not found"):
        tree.update_node("missing", {"name": "missing"})

    before = tree.version
    assert tree.remove_node("usr") == 2
    assert tree.version == before + 1
    assert not tree.contains("usr")
    assert not tree.contains("bin")
    assert tree.size == 2
    assert tree.remove_node("missing") == 0
    assert tree.version == before + 1


def test_tree_child_batches_are_atomic_bounded_and_notify_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(TreeModel, "MAX_NODES", 5)
    tree = TreeModel("remote", "id")
    assert tree.add_node({"id": "root"})
    versions: list[int] = []
    tree.subscribe(lambda changed: versions.append(changed.version))
    before = tree.version

    with pytest.raises(ModelError, match="duplicate"):
        tree.add_children("root", [{"id": "a"}, {"id": "a"}])
    assert tree.size == 1
    assert tree.version == before
    assert versions == []

    assert tree.add_children("root", [{"id": "a"}, {"id": "b"}, {"id": 3}])
    assert tree.children_of("root") == ("a", "b", 3)
    assert tree.contains(3)
    assert tree.version == before + 1
    assert versions == [before + 1]

    with pytest.raises(ModelError, match="duplicate"):
        tree.add_children("root", [{"id": "b"}])
    with pytest.raises(ModelError, match="bound"):
        tree.add_children("root", [{"id": "c"}, {"id": "d"}])
    assert tree.size == 4
    assert tree.version == before + 1
    assert tree.add_children("root", [])
    assert tree.version == before + 1


def test_tree_keys_and_json_projections_are_exact_and_isolated() -> None:
    tree = TreeModel("typed", "id")
    assert tree.add_node({"id": True, "label": "boolean"})
    assert tree.add_node({"id": 1, "label": "number"})
    assert tree.contains(True)
    assert tree.contains(1.0)
    with pytest.raises(ModelError, match="duplicate"):
        tree.add_node({"id": 1.0})
    with pytest.raises(ModelError, match="usable 'id' key"):
        tree.add_node({"id": None})
    with pytest.raises(ModelError, match="usable 'id' key"):
        tree.add_node({"missing": "id"})

    value = tree.get(True)
    assert value == {"id": True, "label": "boolean"}
    assert value is not None
    value["label"] = "outside"
    assert tree.get(True) == {"id": True, "label": "boolean"}

    projection = tree.to_json()
    assert projection == {
        "key": "id",
        "nodes": [
            {
                "key": True,
                "parent": None,
                "value": {"id": True, "label": "boolean"},
                "children": [],
            },
            {
                "key": 1,
                "parent": None,
                "value": {"id": 1, "label": "number"},
                "children": [],
            },
        ],
        "roots": [True, 1],
    }
    assert isinstance(projection, dict)
    projection["roots"] = []
    assert tree.roots == (True, 1)


def test_tree_declaration_and_invalid_mutations_are_total() -> None:
    with pytest.raises(ModelError, match="declared node key field"):
        TreeModel("bad", "")
    with pytest.raises(TypeError, match="key field"):
        TreeModel("bad", 3)  # type: ignore[arg-type]

    tree = TreeModel("tree", "id")
    assert tree.add_node({"id": "root"})
    with pytest.raises(ModelError, match="node key not found"):
        tree.move_node("missing")
    with pytest.raises(ModelError, match="new parent key not found"):
        tree.move_node("root", "missing")
    with pytest.raises(ModelError, match="usable stable key"):
        tree.move_node([], None)
    with pytest.raises(TypeError, match="sequence"):
        tree.add_children("root", "not-a-batch")  # type: ignore[arg-type]
    assert tree.to_json()["nodes"] == [
        {
            "key": "root",
            "parent": None,
            "value": {"id": "root"},
            "children": [],
        }
    ]


def test_selection_model_prunes_removed_keys_and_retains_survivors() -> None:
    host = KeyedListModel("rows", "id")
    host.replace_all([{"id": 1}, {"id": 2}, {"id": 3}])
    selection = SelectionModel("selection", host)
    assert selection.set_cursor(2)
    assert not selection.set_cursor(99)
    assert selection.select(1)
    assert selection.select(2)
    assert selection.toggle(3)
    assert selection.toggle(3)
    assert selection.selected == (1, 2)

    assert host.remove(2)
    assert selection.cursor is None
    assert list(selection.selected) == [1]
    host.replace_all([{"id": 1, "value": "survives"}, {"id": 7}])
    assert list(selection.selected) == [1]

    selection.close()
    assert host.remove(1)
    # Explicit teardown detaches the host observer.
    assert list(selection.selected) == [1]


def table_model(capacity: int = 10_000) -> TableModel:
    return TableModel(
        "containers",
        "container",
        (
            ColumnMeta("container", "string", "auto"),
            ColumnMeta("cpu_pct", "float", "auto"),
            ColumnMeta("mem_bytes", "int", "fixed(12)", sortable=False),
        ),
        capacity,
    )


def test_table_model_column_metadata_and_row_key_are_typed() -> None:
    model = table_model()
    assert model.kind.value == "table"
    assert model.columns[1].name == "cpu_pct"
    assert model.columns[2].sortable is False
    assert model.column("missing") is None
    assert ColumnMeta.from_json(model.columns[2].to_json()) == model.columns[2]

    with pytest.raises(ModelError, match="matching column"):
        TableModel("bad", "missing", (ColumnMeta("other"),))
    with pytest.raises(ModelError, match="duplicate column"):
        TableModel("bad", "id", (ColumnMeta("id"), ColumnMeta("id")))
    with pytest.raises(ModelError, match="name"):
        ColumnMeta.from_json({"type": "int"})
    with pytest.raises(ModelError, match="unknown JSON type"):
        ColumnMeta("bad", "integer")


def test_table_upsert_is_atomic_keyed_and_preserves_record_sequences() -> None:
    model = table_model()
    versions: list[int] = []
    model.subscribe(lambda changed: versions.append(changed.version))
    initial = model.apply_merge(
        [
            {"container": "a", "cpu_pct": 1.0},
            {"container": "b", "cpu_pct": 2.0},
            {"container": "c", "cpu_pct": 3.0},
        ],
        MergePolicy.UPSERT,
    )
    assert initial.ok and initial.applied == 3
    before = model.find_by_key("a")
    assert before is not None

    outcome = model.apply_merge(
        [
            {"container": "c", "cpu_pct": 3.5},
            {"container": "a", "cpu_pct": 1.5},
            {"container": "a", "cpu_pct": 1.7},
            {"container": "d", "cpu_pct": 4.0},
            {"mem_bytes": 5},
        ],
        MergePolicy.UPSERT,
    )
    assert (outcome.applied, outcome.malformed, outcome.key_collisions) == (
        3,
        1,
        1,
    )
    after = model.find_by_key("a")
    assert after is not None and after.seq == before.seq
    assert after.record == {"container": "a", "cpu_pct": 1.7}
    assert [row.record["container"] for row in model.rows] == [
        "a",
        "b",
        "c",
        "d",
    ]
    assert versions == [1, 2]


def test_table_keys_distinguish_booleans_and_numbers() -> None:
    model = TableModel("typed", "id", (ColumnMeta("id"),))
    outcome = model.apply_merge(
        [
            {"id": False, "value": "boolean"},
            {"id": 0, "value": "number"},
            {"id": 0.0, "value": "replacement"},
        ],
        MergePolicy.UPSERT,
    )
    assert outcome.key_collisions == 1 and model.row_count == 2
    boolean = model.find_by_key(False)
    number = model.find_by_key(0)
    assert boolean is not None and boolean.record["value"] == "boolean"
    assert number is not None and number.record["value"] == "replacement"


def test_table_replace_append_eviction_and_projections_are_isolated() -> None:
    model = table_model(3)
    replaced = model.apply_merge(
        [{"container": "a"}, {"container": "b"}],
        MergePolicy.REPLACE,
    )
    assert replaced.applied == 2
    model.apply_merge([{"container": "c"}], MergePolicy.REPLACE)
    appended = model.apply_merge(
        [
            {"container": "d"},
            {"container": "e"},
            {"container": "f"},
        ],
        MergePolicy.APPEND,
    )
    assert appended.applied == 3
    assert [row.record["container"] for row in model.rows] == ["d", "e", "f"]
    assert model.buffer.dropped == 1

    projected = model.rows[0]
    assert isinstance(projected.record, dict)
    projected.record["container"] = "outside"
    assert model.row_at(0).record["container"] == "d"


def test_table_block_policy_reports_only_accepted_records_as_applied() -> None:
    model = TableModel(
        "blocked",
        "id",
        (ColumnMeta("id", "int"),),
        2,
        EvictionPolicy.BLOCK,
    )
    outcome = model.apply_merge([{"id": 1}, {"id": 2}, {"id": 3}], MergePolicy.APPEND)
    assert outcome.applied == 2
    assert model.row_count == 2 and model.buffer.dropped == 0


def test_selection_bound_is_enforced_without_dangling_keys() -> None:
    host = KeyedListModel("large", "id")
    host.replace_all([{"id": index} for index in range(4097)])
    selection = SelectionModel("selection", host)
    for index in range(selection.MAX_SELECTIONS):
        assert selection.select(index)
    assert not selection.select(selection.MAX_SELECTIONS)
    assert len(selection.selected) == selection.MAX_SELECTIONS
    selection.close()


def test_validation_model_tracks_host_fields_and_detaches_cleanly() -> None:
    host = ObjectModel("form", {"name": "", "port": 80})
    validation = ValidationModel("form-validation", host)
    seen: list[bool] = []

    def observe(changed: Model) -> None:
        assert isinstance(changed, ValidationModel)
        seen.append(changed.valid)

    validation.subscribe(observe)

    validation.add_validator(
        "name",
        lambda value: (
            "name is required" if not isinstance(value, str) or not value else None
        ),
    )
    validation.add_validator(
        "port",
        lambda value: "port out of range"
        if type(value) is not int or not 1 <= value <= 65535
        else None,
    )
    assert not validation.valid
    assert validation.field_error("name") == "name is required"
    assert validation.field_error("port") is None
    assert validation.to_json() == {
        "values": {"name": "", "port": 80},
        "errors": {"name": "name is required"},
        "valid": False,
    }

    assert validation.set_field("name", "web")
    assert validation.valid
    assert validation.set_field("port", 70000)
    assert validation.field_error("port") == "port out of range"
    assert seen
    validation.close()
    version = validation.version
    assert host.set_field("port", 443)
    assert validation.version == version


def test_stream_model_is_bounded_and_supports_keyed_upsert() -> None:
    stream = StreamModel("logs", capacity=3)
    assert stream.append({"line": "one"}).accepted
    assert stream.append({"line": "two"}).accepted
    assert stream.append({"line": "three"}).accepted
    assert stream.append({"line": "four"}).accepted
    assert stream.size == 3
    assert stream.buffer.dropped == 1
    assert stream.buffer.front.seq == 1
    assert stream.buffer.back.seq == 3
    assert stream.value_at("records") == [
        {"line": "two"},
        {"line": "three"},
        {"line": "four"},
    ]
    assert not stream.apply_merge([{"line": "x"}], MergePolicy.UPSERT).ok

    keyed = StreamModel("events", "id", capacity=8)
    outcome = keyed.apply_merge(
        [{"id": 1, "value": "a"}, {"id": 1, "value": "b"}, {"value": "bad"}],
        MergePolicy.UPSERT,
    )
    assert outcome.ok and outcome.applied == 2 and outcome.malformed == 1
    assert keyed.buffer.size == 1
    assert keyed.buffer.front.record == {"id": 1, "value": "b"}
    assert keyed.malformed_count == 1
    assert keyed.to_json() == {
        "key": "id",
        "records": [{"seq": 0, "record": {"id": 1, "value": "b"}}],
        "dropped": 0,
        "malformed": 1,
    }


def test_registry_assigns_canonical_addresses_and_coalesces_notifications() -> None:
    application = Application("my app")
    registry = ModelRegistry(application)
    scalar = ScalarModel("cpu/load", "float", 0.0)
    assert registry.add(scalar) is scalar
    registry.add(ObjectModel("config"))
    assert scalar.address == "avui://app/my%20app/model/cpu%2Fload"
    assert registry.model_ids == ("config", "cpu/load")
    assert registry.lookup("cpu/load") is scalar

    seen: list[int] = []
    scalar.subscribe(lambda changed: seen.append(changed.version))
    assert scalar.set(1.0)
    assert scalar.set(2.0)
    assert seen == []
    assert application.queue.depth(Lane.PROVIDER) == 1
    application.queue.drain(16)
    assert seen == [2]

    with pytest.raises(ModelError, match="duplicate"):
        registry.add(ScalarModel("cpu/load", "float", 0.0))
    with pytest.raises(ModelError, match="address segment"):
        registry.add(ScalarModel("..", "float", 0.0))
    with pytest.raises(ModelError, match="already registered"):
        ModelRegistry("other").add(scalar)


def test_registry_close_releases_runtime_services_models_and_observers() -> None:
    class ObserverOwner:
        def __init__(self) -> None:
            self.calls = 0

        def observe(self, _model: Model) -> None:
            self.calls += 1

    application = Application("released-models", VirtualClock())
    registry = ModelRegistry(application)
    scalar = ScalarModel("value", "int", 0)
    owner = ObserverOwner()
    registry.add(scalar)
    scalar.subscribe(owner.observe)
    assert scalar.set(1)

    application_ref = weakref.ref(application)
    scalar_ref = weakref.ref(scalar)
    owner_ref = weakref.ref(owner)
    registry.close()

    assert registry.closed
    assert registry.model_ids == ("value",)
    assert len(registry) == 1
    assert registry.lookup("value") is None
    assert registry._queue is None
    assert registry._scheduler is None
    assert scalar._queue is None
    assert scalar._scheduler is None
    assert scalar._notification_timer is None
    assert scalar._observers == []
    assert scalar.set(2)
    assert owner.calls == 0
    with pytest.raises(ModelError, match="add after close"):
        registry.add(ScalarModel("late", "int", 0))
    registry.close()

    del application
    del scalar
    del owner
    gc.collect()
    assert application_ref() is None
    assert scalar_ref() is None
    assert owner_ref() is None


def test_registry_close_attempts_every_notification_timer_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = Application("hostile-model-close", VirtualClock())
    registry = ModelRegistry(application)
    first = ScalarModel("first", "int", 0)
    second = ScalarModel("second", "int", 0)
    registry.add(first)
    registry.add(second)
    first.subscribe(lambda _model: None)
    second.subscribe(lambda _model: None)
    application.queue.set_shutdown_admission(True)
    assert first.set(1)
    assert second.set(2)
    assert first._notification_timer is not None
    assert second._notification_timer is not None

    cancel = application.scheduler.cancel
    cancelled: list[int] = []

    def hostile_cancel(timer_id: int) -> bool:
        cancelled.append(timer_id)
        cancel(timer_id)
        raise RuntimeError(f"timer {timer_id} cancellation failed")

    monkeypatch.setattr(application.scheduler, "cancel", hostile_cancel)

    with pytest.raises(BaseExceptionGroup) as caught:
        registry.close()

    assert [str(error) for error in caught.value.exceptions] == [
        f"timer {cancelled[0]} cancellation failed",
        f"timer {cancelled[1]} cancellation failed",
    ]
    assert len(cancelled) == 2
    assert registry.closed
    assert registry.lookup("first") is None
    assert first._notification_timer is None
    assert second._notification_timer is None
    assert first._scheduler is None
    assert second._scheduler is None
    registry.close()
    assert len(cancelled) == 2


def test_rejected_model_notification_recovers_latest_version() -> None:
    clock = VirtualClock()
    application = Application("models-rejected", clock)
    registry = ModelRegistry(application)
    scalar = ScalarModel("cpu", "float", 0.0)
    registry.add(scalar)
    seen: list[int] = []
    scalar.subscribe(lambda changed: seen.append(changed.version))

    application.queue.set_shutdown_admission(True)
    assert scalar.set(1.0)
    assert seen == []
    assert scalar.notification_counters.queue_rejected == 1
    application.queue.set_shutdown_admission(False)
    clock.advance(MODEL_NOTIFICATION_RECOVERY_MS)
    application.drain(4096)

    assert seen == [1]
    assert scalar.notification_counters.recovered == 1


def test_evicted_model_notification_recovers_latest_version() -> None:
    clock = VirtualClock()
    application = Application("models-evicted", clock)
    registry = ModelRegistry(application)
    scalar = ScalarModel("cpu", "float", 0.0)
    registry.add(scalar)
    seen: list[int] = []
    scalar.subscribe(lambda changed: seen.append(changed.version))

    assert scalar.set(1.0)
    for index in range(lane_capacity(Lane.PROVIDER)):
        assert (
            application.queue.post(
                Message(
                    Lane.PROVIDER,
                    lambda: None,
                    coalesce_key=f"model-filler:{index}",
                )
            )
            is PostResult.ACCEPTED
        )
    clock.advance(MODEL_NOTIFICATION_RECOVERY_MS)
    application.drain(4096)

    assert seen == [1]
    assert scalar.notification_counters.recovered == 1


def test_reentrant_model_mutation_schedules_another_notification() -> None:
    application = Application("models-reentrant", VirtualClock())
    registry = ModelRegistry(application)
    scalar = ScalarModel("cpu", "float", 0.0)
    registry.add(scalar)
    seen: list[int] = []

    def observe(changed: Model) -> None:
        seen.append(changed.version)
        if changed.version == 1:
            assert scalar.set(2.0)

    scalar.subscribe(observe)
    assert scalar.set(1.0)
    application.drain(4096)

    assert seen == [1, 2]
    assert scalar.notification_counters.recovered == 0
