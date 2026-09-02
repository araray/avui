// Model layer tests — Table 7.18 (AVUI-DAT-030/031) and the Table 7.13
// merge policies (AVUI-DAT-024): each kind's semantics, observability
// through the runtime queue, address assignment, stable-key preservation.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <vector>

#include <avui/core/address.hpp>
#include <avui/data/models.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>

namespace avui::data::test {
namespace {

using nlohmann::json;

// --- shared helpers ---

TEST(ModelPaths, SplitGetSet) {
    EXPECT_TRUE(split_path("").empty());
    const auto path = split_path("a.b[2].c");
    ASSERT_EQ(path.size(), 4u);
    EXPECT_EQ(path[0].field, "a");
    EXPECT_EQ(path[1].field, "b");
    ASSERT_TRUE(path[2].index.has_value());
    EXPECT_EQ(*path[2].index, 2u);
    EXPECT_EQ(path[3].field, "c");

    const json doc = {{"a", {{"b", json::array({1, 2, {{"c", 42}}})}}}};
    const json* hit = json_path_get(doc, path);
    ASSERT_NE(hit, nullptr);
    EXPECT_EQ(*hit, 42);
    EXPECT_EQ(json_path_get(doc, split_path("a.missing")), nullptr);
    EXPECT_EQ(json_path_get(doc, split_path("a.b[9]")), nullptr);

    const auto pointer = split_path("/a/b/2/c");
    ASSERT_EQ(pointer.size(), 4u);
    EXPECT_TRUE(pointer[0].pointer_token);
    ASSERT_NE(json_path_get(doc, pointer), nullptr);
    EXPECT_EQ(*json_path_get(doc, pointer), 42);
    const json escaped = {{"a/b", {{"~key", 7}}}, {"0", "object-field"}};
    ASSERT_NE(json_path_get(escaped, split_path("/a~1b/~0key")), nullptr);
    EXPECT_EQ(*json_path_get(escaped, split_path("/a~1b/~0key")), 7);
    ASSERT_NE(json_path_get(escaped, split_path("/0")), nullptr);
    EXPECT_EQ(*json_path_get(escaped, split_path("/0")), "object-field");
    EXPECT_EQ(json_path_get(doc, split_path("/a/b/02")), nullptr);
    EXPECT_EQ(json_path_get(doc, split_path("/a/b/-")), nullptr);

    json target = json::object();
    ASSERT_TRUE(json_path_set(target, split_path("x.y"), 7));
    EXPECT_EQ(target, json({{"x", {{"y", 7}}}}));
    json pointer_target = doc;
    ASSERT_TRUE(json_path_set(pointer_target, pointer, 43));
    EXPECT_EQ(*json_path_get(pointer_target, pointer), 43);
    EXPECT_FALSE(json_path_set(pointer_target, split_path("/missing/leaf"), 1));
    // Arrays never grow implicitly.
    EXPECT_FALSE(json_path_set(target, split_path("x.arr[3]"), 1));
    // Malformed paths are rejected, never reinterpreted.
    EXPECT_THROW((void)split_path("a..b"), ModelError);
    EXPECT_THROW((void)split_path("a[x]"), ModelError);
    EXPECT_THROW((void)split_path("a[1"), ModelError);
    EXPECT_THROW((void)split_path("/a/~2"), ModelError);
}

TEST(ModelTypes, JsonTypeMatches) {
    EXPECT_TRUE(json_type_matches(json("s"), "string"));
    EXPECT_TRUE(json_type_matches(json(3), "int"));
    EXPECT_TRUE(json_type_matches(json(3.5), "float"));
    EXPECT_TRUE(json_type_matches(json(3), "float")); // JSON numbers unify
    EXPECT_TRUE(json_type_matches(json(3.5), "number"));
    EXPECT_TRUE(json_type_matches(json(true), "bool"));
    EXPECT_TRUE(json_type_matches(json::object(), "object"));
    EXPECT_TRUE(json_type_matches(json::array(), "array"));
    EXPECT_TRUE(json_type_matches(json(), "null"));
    EXPECT_TRUE(json_type_matches(json(), "any"));
    EXPECT_FALSE(json_type_matches(json("s"), "int"));
    EXPECT_FALSE(json_type_matches(json(1), "unknown-type"));
    EXPECT_EQ(json_type_name(json(1.5)), "float");
    EXPECT_EQ(json_type_name(json("x")), "string");
}

// --- scalar ---

TEST(ScalarModel, TypedValueWithValidation) {
    ScalarModel m("cpu", "float", 0.0);
    std::string err;
    ASSERT_TRUE(m.set(42.5, err));
    EXPECT_EQ(m.value(), 42.5);
    // Type mismatch: rejected, previous value retained.
    EXPECT_FALSE(m.set("not a number", err));
    EXPECT_NE(err.find("type mismatch"), std::string::npos);
    EXPECT_EQ(m.value(), 42.5);
    // Equal assignment is a no-op (no version bump, AVUI-STA-006).
    const std::uint64_t v = m.version();
    EXPECT_TRUE(m.set(42.5, err));
    EXPECT_EQ(m.version(), v);

    ScalarModel bounded("pct", "float", 0.0,
                        [](const json& value) -> std::optional<std::string> {
                            const double d = value.get<double>();
                            if (d < 0.0 || d > 100.0) {
                                return std::string("out of range");
                            }
                            return std::nullopt;
                        });
    EXPECT_FALSE(bounded.set(150.0, err));
    EXPECT_EQ(err, "out of range");
    EXPECT_TRUE(bounded.set(50.0, err));
    // A bad initial value fails construction.
    EXPECT_THROW(ScalarModel("bad", "int", "nope"), ModelError);
}

TEST(ScalarModel, PathAccess) {
    ScalarModel m("cfg", "object", {{"net", {{"host", "edge"}}}});
    EXPECT_EQ(m.value_at("net.host"), "edge");
    EXPECT_TRUE(m.value_at("net.missing").is_null());
    std::string err;
    ASSERT_TRUE(m.set_value_at("net.host", "core", err));
    EXPECT_EQ(m.value_at("net.host"), "core");
}

// --- object ---

TEST(ObjectModel, FieldsAndNotification) {
    ObjectModel m("form", {{"name", "a"}});
    int notifications = 0;
    m.subscribe([&notifications](Model&) { ++notifications; });
    EXPECT_TRUE(m.set_field("name", "b")); // standalone: synchronous
    EXPECT_EQ(notifications, 1);
    EXPECT_FALSE(m.set_field("name", "b")); // equal: no notification
    EXPECT_EQ(notifications, 1);
    EXPECT_TRUE(m.set_field("age", 3));
    EXPECT_TRUE(m.remove_field("age"));
    EXPECT_FALSE(m.remove_field("age"));
    EXPECT_EQ(m.field_names(), std::vector<std::string>{"name"});
    EXPECT_THROW(ObjectModel("bad", json::array()), ModelError);
}

// --- keyed list ---

TEST(KeyedListModel, UpsertRemoveOrderingAndStableKeys) {
    KeyedListModel m("procs", "pid");
    ASSERT_TRUE(m.upsert({{"pid", 1}, {"cpu", 10}}));
    ASSERT_TRUE(m.upsert({{"pid", 2}, {"cpu", 20}}));
    ASSERT_TRUE(m.upsert({{"pid", 3}, {"cpu", 30}}));
    // Upsert replaces IN PLACE, preserving order (Table 7.13, AVUI-DAT-031).
    ASSERT_TRUE(m.upsert({{"pid", 2}, {"cpu", 25}}));
    ASSERT_EQ(m.size(), 3u);
    EXPECT_EQ(m.at(1)["cpu"], 25); // position 1 kept
    EXPECT_EQ(m.at(2)["pid"], 3);
    // Missing/null keys are counted malformed and skipped.
    EXPECT_FALSE(m.upsert({{"cpu", 5}}));
    EXPECT_FALSE(m.upsert({{"pid", nullptr}}));
    EXPECT_EQ(m.malformed_count(), 2u);
    // Removal by key; lookup and key enumeration.
    EXPECT_TRUE(m.remove(1));
    ASSERT_EQ(m.size(), 2u);
    EXPECT_EQ(m.keys(), (std::vector<json>{2, 3}));
    EXPECT_NE(m.get(3), nullptr);
    EXPECT_FALSE(m.contains_key(99));
    // Sorting preserves keys (AVUI-DAT-031).
    m.sort_by([](const json& a, const json& b) {
        return a["pid"].get<int>() > b["pid"].get<int>();
    });
    EXPECT_EQ(m.at(0)["pid"], 3);
    EXPECT_EQ(m.at(1)["pid"], 2);
    // replace_all is atomic and counts malformed entries.
    m.replace_all({{{"pid", 9}, {"cpu", 1}},
                   {{"pid", 8}},
                   {{"pid", 9}, {"cpu", 2}},
                   {{"bad", true}}});
    ASSERT_EQ(m.size(), 2u);
    EXPECT_EQ(m.at(0)["pid"], 9); // first position, last value
    EXPECT_EQ(m.at(0)["cpu"], 2);
    EXPECT_EQ(m.at(1)["pid"], 8);
    EXPECT_EQ(m.malformed_count(), 3u);
    EXPECT_EQ(m.key_collisions(), 1u);
}

TEST(KeyedListModel, BufferBoundsIdentityAndLossAccounting) {
    KeyedListModel model("rows", "id", 2, EvictionPolicy::DropOldest);
    ASSERT_TRUE(model.upsert({{"id", "a"}}));
    ASSERT_TRUE(model.upsert({{"id", "b"}}));
    const std::uint64_t b_seq = model.buffer().at(1).seq;
    ASSERT_TRUE(model.upsert({{"id", "b"}, {"value", 2}}));
    EXPECT_EQ(model.buffer().at(1).seq, b_seq);
    ASSERT_TRUE(model.upsert({{"id", "c"}}));
    EXPECT_EQ(model.keys(), (std::vector<json>{"b", "c"}));
    EXPECT_EQ(model.buffer().dropped(), 1u);
    EXPECT_EQ(model.buffer().at(0).seq, 1u);
    EXPECT_EQ(model.buffer().at(1).seq, 2u);
    const json projection = model.to_json();
    EXPECT_EQ(projection["capacity"], 2);
    EXPECT_EQ(projection["eviction"], "drop-oldest");
    EXPECT_EQ(projection["dropped"], 1);
    EXPECT_EQ(projection["buffer_records"][0]["seq"], 1);
    model.sort_by([](const json& left, const json& right) {
        return left.at("id").get<std::string>() >
               right.at("id").get<std::string>();
    });
    EXPECT_EQ(model.keys(), (std::vector<json>{"c", "b"}));
    EXPECT_EQ(model.buffer().find_by_seq(1), 1u);
    EXPECT_EQ(model.buffer().find_by_seq(2), 0u);

    KeyedListModel first("first", "id", 1, EvictionPolicy::DropNewest);
    EXPECT_TRUE(first.upsert({{"id", 1}}));
    EXPECT_FALSE(first.upsert({{"id", 2}}));
    EXPECT_EQ(first.keys(), (std::vector<json>{1}));
    EXPECT_EQ(first.buffer().dropped(), 1u);

    KeyedListModel blocked("blocked", "id", 1, EvictionPolicy::Block);
    blocked.replace_all({{{"id", 1}}});
    EXPECT_THROW(blocked.replace_all({{{"id", 2}}, {{"id", 3}}}),
                 ModelError);
    EXPECT_EQ(blocked.keys(), (std::vector<json>{1}));
}

TEST(KeyedListModel, SummarizeMarkerKeepsAStableKey) {
    KeyedListModel model("summary", "id", 3, EvictionPolicy::Summarize);
    model.replace_all(
        {{{"id", 0}}, {{"id", 1}}, {{"id", 2}}, {{"id", 3}}, {{"id", 4}}});
    ASSERT_EQ(model.size(), 3u);
    EXPECT_EQ(model.buffer().dropped(), 3u);
    EXPECT_EQ(model.buffer().summarized(), 3u);
    EXPECT_EQ(model.keys().size(), 3u);
    EXPECT_TRUE(model.at(0).value("_summary", false));
    EXPECT_TRUE(model.at(0).at("id").is_string());
}

TEST(KeyedListModel, MergeAlgebra) {
    KeyedListModel m("rows", "k");
    // Upsert merge: in-place replace + appends, in-batch duplicate collapse.
    MergeOutcome out = m.apply_merge(
        json::array({{{"k", "a"}, {"v", 1}},
                     {{"k", "b"}, {"v", 2}},
                     {{"k", "a"}, {"v", 3}}}), // duplicate: last wins
        MergePolicy::Upsert);
    EXPECT_TRUE(out.ok());
    EXPECT_EQ(out.applied, 2u);
    EXPECT_EQ(out.key_collisions, 1u); // counted (AVUI-DAT-024)
    EXPECT_EQ(m.get("a")->at("v"), 3);
    EXPECT_EQ(m.at(0)["k"], "a"); // order = first-appearance of survivors
    out = m.apply_merge(json::array({{{"k", "a"}, {"v", 9}}}),
                        MergePolicy::Upsert);
    EXPECT_EQ(m.at(0)["v"], 9); // still first
    EXPECT_EQ(m.at(1)["k"], "b");
    // Replace merge: atomic swap.
    out = m.apply_merge(json::array({{{"k", "z"}}}), MergePolicy::Replace);
    EXPECT_EQ(m.size(), 1u);
    EXPECT_EQ(m.at(0)["k"], "z");
    // Non-array batches are batch-level errors.
    out = m.apply_merge(json(42), MergePolicy::Upsert);
    EXPECT_FALSE(out.ok());
    // Append is inapplicable to keyed lists (unique keys).
    out = m.apply_merge(json::array(), MergePolicy::Append);
    EXPECT_FALSE(out.ok());
}

TEST(KeyedListModel, TypedScalarKeysUseExactIndexedIdentity) {
    KeyedListModel model("typed", "id");
    model.replace_all({{{"id", false}, {"value", "boolean"}},
                       {{"id", 0}, {"value", "integer"}},
                       {{"id", ""}, {"value", "string"}},
                       {{"id", 0.0}, {"value", "number replacement"}}});

    ASSERT_EQ(model.size(), 3u);
    EXPECT_EQ(model.key_collisions(), 1u);
    ASSERT_NE(model.get(false), nullptr);
    EXPECT_EQ(model.get(false)->at("value"), "boolean");
    ASSERT_NE(model.get(0), nullptr);
    EXPECT_EQ(model.get(0)->at("value"), "number replacement");
    ASSERT_NE(model.get(""), nullptr);
    EXPECT_EQ(model.get("")->at("value"), "string");
}

// --- selection ---

TEST(SelectionModel, CursorAndSelectionPruneWithHost) {
    auto host = std::make_unique<KeyedListModel>("procs", "pid");
    KeyedListModel& h = *host;
    SelectionModel sel("sel", h, h);
    h.upsert({{"pid", 1}});
    h.upsert({{"pid", 2}});
    h.upsert({{"pid", 3}});

    EXPECT_TRUE(sel.set_cursor(2));
    EXPECT_FALSE(sel.set_cursor(99)); // must exist in the host
    EXPECT_TRUE(sel.select(1));
    EXPECT_TRUE(sel.select(2));
    EXPECT_TRUE(sel.toggle(3));
    EXPECT_TRUE(sel.toggle(3)); // back off
    EXPECT_EQ(sel.selected().size(), 2u);

    // Host removal prunes the dangling anchor (AVUI-DAT-031).
    h.remove(2);
    EXPECT_FALSE(sel.cursor().has_value());
    EXPECT_FALSE(sel.is_selected(2));
    EXPECT_TRUE(sel.is_selected(1));

    h.remove(1);
    EXPECT_TRUE(sel.selected().empty());
    // Full replacement keeps surviving keys selected.
    h.upsert({{"pid", 7}});
    h.upsert({{"pid", 8}});
    ASSERT_TRUE(sel.select(7));
    h.replace_all({{{"pid", 7}, {"cpu", 1}}});
    EXPECT_TRUE(sel.is_selected(7));
}

// --- tree ---

TEST(TreeModel, StructureOpsAndCycleGuard) {
    TreeModel t("fs", "name");
    std::string err;
    ASSERT_TRUE(t.add_node({{"name", "root"}}, nullptr, err));
    ASSERT_TRUE(t.add_node({{"name", "usr"}}, "root", err));
    ASSERT_TRUE(t.add_node({{"name", "etc"}}, "root", err));
    ASSERT_TRUE(t.add_node({{"name", "bin"}}, "usr", err));
    EXPECT_EQ(t.size(), 4u);
    EXPECT_EQ(t.children_of("root"), (std::vector<json>{"usr", "etc"}));
    EXPECT_EQ(t.roots(), (std::vector<json>{"root"}));
    EXPECT_EQ(*t.parent_of("bin"), "usr");
    // Duplicate keys and missing parents fail.
    EXPECT_FALSE(t.add_node({{"name", "usr"}}, "root", err));
    EXPECT_FALSE(t.add_node({{"name", "x"}}, "missing", err));
    // Move: usr (with bin) under etc.
    ASSERT_TRUE(t.move_node("usr", "etc", err));
    EXPECT_EQ(t.children_of("etc"), (std::vector<json>{"usr"}));
    EXPECT_EQ(*t.parent_of("bin"), "usr"); // subtree intact
    // Cycles are rejected.
    EXPECT_FALSE(t.move_node("etc", "usr", err));
    EXPECT_NE(err.find("cycle"), std::string::npos);
    EXPECT_FALSE(t.move_node("etc", "bin", err));
    const auto parent_before = *t.parent_of("bin");
    const auto children_before = t.children_of("usr");
    const auto version_before_update = t.version();
    ASSERT_TRUE(
        t.update_node("bin", {{"name", "bin"}, {"label", "Binary"}}, err));
    EXPECT_EQ(t.get("bin")->at("label"), "Binary");
    EXPECT_EQ(*t.parent_of("bin"), parent_before);
    EXPECT_EQ(t.children_of("usr"), children_before);
    EXPECT_EQ(t.version(), version_before_update + 1);
    EXPECT_TRUE(
        t.update_node("bin", {{"name", "bin"}, {"label", "Binary"}}, err));
    EXPECT_EQ(t.version(), version_before_update + 1);
    EXPECT_FALSE(t.update_node("bin", {{"name", "other"}}, err));
    EXPECT_NE(err.find("preserve"), std::string::npos);
    EXPECT_FALSE(t.update_node("missing", {{"name", "missing"}}, err));
    EXPECT_NE(err.find("not found"), std::string::npos);
    // Removal takes the whole subtree.
    EXPECT_EQ(t.remove_node("usr"), 2u);
    EXPECT_FALSE(t.contains("bin"));
    EXPECT_EQ(t.size(), 2u);
}

TEST(TreeModel, ChildBatchesAreAtomicIndexedAndSingleNotification) {
    TreeModel tree("remote", "id");
    std::string error;
    ASSERT_TRUE(tree.add_node({{"id", "root"}}, nullptr, error));
    std::uint64_t notifications = 0;
    tree.subscribe([&](Model&) { ++notifications; });
    const std::uint64_t before = tree.version();

    EXPECT_FALSE(
        tree.add_children("root", {{{"id", "a"}}, {{"id", "a"}}}, error));
    EXPECT_NE(error.find("duplicate"), std::string::npos);
    EXPECT_EQ(tree.size(), 1u);
    EXPECT_EQ(tree.version(), before);
    EXPECT_EQ(notifications, 0u);

    ASSERT_TRUE(tree.add_children(
        "root", {{{"id", "a"}}, {{"id", "b"}}, {{"id", 3}}}, error))
        << error;
    EXPECT_EQ(tree.size(), 4u);
    EXPECT_EQ(tree.children_of("root"), (std::vector<json>{"a", "b", 3}));
    EXPECT_TRUE(tree.contains(3));
    EXPECT_EQ(tree.version(), before + 1);
    EXPECT_EQ(notifications, 1u);

    EXPECT_FALSE(tree.add_children("root", {{{"id", "b"}}}, error));
    EXPECT_EQ(tree.size(), 4u);
    EXPECT_EQ(tree.version(), before + 1);

    std::vector<json> oversized(TreeModel::kMaxNodes);
    EXPECT_FALSE(tree.add_children("root", std::move(oversized), error));
    EXPECT_NE(error.find("bound"), std::string::npos);
    EXPECT_EQ(tree.size(), 4u);
    EXPECT_EQ(tree.version(), before + 1);
}

// --- table ---

TableModel make_table(std::size_t capacity = RecordBuffer::kDefaultCapacity) {
    return TableModel(
        "containers", "container",
        {ColumnMeta{"container", "string", "auto", true, true},
         ColumnMeta{"cpu_pct", "float", "auto", true, true},
         ColumnMeta{"mem_bytes", "int", "fixed(12)", false, true}},
        capacity);
}

TEST(TableModel, ColumnMetadataAndRowKey) {
    TableModel t = make_table();
    ASSERT_EQ(t.columns().size(), 3u);
    EXPECT_EQ(t.columns()[1].name, "cpu_pct");
    EXPECT_FALSE(t.columns()[2].sortable); // sort/filter participation
    EXPECT_EQ(t.columns()[2].width_policy, "fixed(12)");
    EXPECT_NE(t.column("mem_bytes"), nullptr);
    EXPECT_EQ(t.column("nope"), nullptr);
    // Column metadata JSON round-trip.
    const ColumnMeta round = ColumnMeta::from_json(t.columns()[2].to_json());
    EXPECT_EQ(round.name, "mem_bytes");
    EXPECT_FALSE(round.sortable);
    // The row key must have a matching column declaration.
    EXPECT_THROW(
        TableModel("bad", "missing_key",
                   {ColumnMeta{"other", "string", "auto", true, true}}),
        ModelError);
    EXPECT_THROW(ColumnMeta::from_json(json({{"type", "int"}})), ModelError);
}

TEST(TableModel, UpsertMergePreservesOrderAndIdentity) {
    TableModel t = make_table();
    // The §7.6.6 worked-example shape: ps-style refresh by stable key.
    MergeOutcome out =
        t.apply_merge(json::array({{{"container", "a"}, {"cpu_pct", 1.0}},
                                   {{"container", "b"}, {"cpu_pct", 2.0}},
                                   {{"container", "c"}, {"cpu_pct", 3.0}}}),
                      MergePolicy::Upsert);
    EXPECT_TRUE(out.ok());
    EXPECT_EQ(t.row_count(), 3u);
    const BufferedRecord* a_before = t.find_by_key("a");
    ASSERT_NE(a_before, nullptr);
    const std::uint64_t a_seq = a_before->seq;

    // Refresh: update a + c, drop b, add d; in-batch duplicate collapses.
    out = t.apply_merge(json::array({{{"container", "c"}, {"cpu_pct", 3.5}},
                                     {{"container", "a"}, {"cpu_pct", 1.5}},
                                     {{"container", "a"}, {"cpu_pct", 1.7}},
                                     {{"container", "d"}, {"cpu_pct", 4.0}},
                                     {{"mem_bytes", 5}}}), // no key: malformed
                        MergePolicy::Upsert);
    EXPECT_TRUE(out.ok());
    EXPECT_EQ(out.key_collisions, 1u);
    EXPECT_EQ(out.malformed, 1u);
    ASSERT_EQ(t.row_count(), 4u); // b survives (upsert never removes)
    const BufferedRecord* a_after = t.find_by_key("a");
    ASSERT_NE(a_after, nullptr);
    EXPECT_EQ(a_after->seq, a_seq); // record identity preserved (§7.5.1)
    EXPECT_EQ(a_after->record["cpu_pct"], 1.7);      // last in batch wins
    EXPECT_EQ(t.rows()[0].record["container"], "a"); // buffer order kept
    EXPECT_EQ(t.rows()[1].record["container"], "b");
    EXPECT_EQ(t.rows()[2].record["cpu_pct"], 3.5);
    EXPECT_EQ(t.rows()[3].record["container"], "d"); // new keys append
    EXPECT_EQ(t.malformed_count(), 1u);
    EXPECT_EQ(t.key_collisions(), 1u);
}

TEST(TableModel, ReplaceAppendAndEviction) {
    TableModel t = make_table(3); // tiny capacity for the eviction check
    MergeOutcome out =
        t.apply_merge(json::array({{{"container", "a"}}, {{"container", "b"}}}),
                      MergePolicy::Replace);
    EXPECT_EQ(t.row_count(), 2u);
    out = t.apply_merge(json::array({{{"container", "c"}}}),
                        MergePolicy::Replace);
    ASSERT_EQ(t.row_count(), 1u);
    EXPECT_EQ(t.rows()[0].record["container"], "c");
    out = t.apply_merge(
        json::array(
            {{{"container", "d"}}, {{"container", "e"}}, {{"container", "f"}}}),
        MergePolicy::Append);
    EXPECT_EQ(out.applied, 3u);
    EXPECT_EQ(t.row_count(), 3u);        // capacity 3, drop-oldest
    EXPECT_EQ(t.buffer().dropped(), 1u); // silent loss forbidden
    EXPECT_EQ(t.rows()[0].record["container"], "d");
}

// --- validation ---

TEST(ValidationModel, FieldErrorsAndFormValidity) {
    ObjectModel form("form", {{"name", ""}, {"port", 80}});
    ValidationModel v("form_validation", form);
    EXPECT_TRUE(v.valid()); // no validators yet

    v.add_validator(
        "name", [](const json& value) -> std::optional<std::string> {
            if (!value.is_string() || value.get<std::string>().empty()) {
                return std::string("name is required");
            }
            return std::nullopt;
        });
    v.add_validator("port",
                    [](const json& value) -> std::optional<std::string> {
                        if (!value.is_number_integer()) {
                            return std::string("port must be an integer");
                        }
                        const auto p = value.get<int>();
                        if (p < 1 || p > 65535) {
                            return std::string("port out of range");
                        }
                        return std::nullopt;
                    });
    ASSERT_FALSE(v.valid());
    EXPECT_NE(v.field_error("name"), nullptr);
    EXPECT_EQ(v.field_error("port"), nullptr);

    std::string err;
    v.set_field("name", "web", err); // host change revalidates
    EXPECT_TRUE(v.valid());
    v.set_field("port", 70000, err);
    ASSERT_FALSE(v.valid());
    EXPECT_EQ(*v.field_error("port"), "port out of range");
    EXPECT_EQ(v.to_json()["valid"], false);
}

// --- stream/log ---

TEST(StreamModel, BoundedAppendOnlyWithSeq) {
    StreamModel s("logs", "", 3);
    EXPECT_EQ(s.append({{"line", "one"}}), IngestResult::Appended);
    EXPECT_EQ(s.append({{"line", "two"}}), IngestResult::Appended);
    EXPECT_EQ(s.append({{"line", "three"}}), IngestResult::Appended);
    EXPECT_EQ(s.append({{"line", "four"}}), IngestResult::AppendedWithEviction);
    EXPECT_EQ(s.size(), 3u);
    EXPECT_EQ(s.buffer().dropped(), 1u);
    // Record identity is monotonic per buffer (§7.5.1).
    EXPECT_EQ(s.buffer().front().seq, 1u);
    EXPECT_EQ(s.buffer().back().seq, 3u);
    EXPECT_TRUE(s.buffer().contains_seq(2));
    EXPECT_FALSE(s.buffer().contains_seq(0));
    EXPECT_EQ(s.value_at("records").size(), 3u);

    // Merge: append default; upsert requires a declared key.
    MergeOutcome out =
        s.apply_merge(json::array({{"line", "x"}}), MergePolicy::Upsert);
    EXPECT_FALSE(out.ok());
    StreamModel keyed("events", "id", 8);
    out = keyed.apply_merge(json::array({{{"id", 1}, {"v", "a"}},
                                         {{"id", 1}, {"v", "b"}},
                                         {{"v", "no-key"}}}),
                            MergePolicy::Upsert);
    EXPECT_TRUE(out.ok());
    EXPECT_EQ(out.malformed, 1u);
    EXPECT_EQ(keyed.buffer().at(0).record["v"], "b");
}

// --- observability through the runtime queue + registry (AVUI-DAT-030) ---

TEST(ModelObservability, QueueMediatedCoalescedNotification) {
    VirtualClock clock;
    Application app("models", clock);
    ModelRegistry registry(app);

    auto& m = static_cast<ScalarModel&>(
        registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0)));
    std::vector<std::uint64_t> seen_versions;
    m.subscribe(
        [&m, &seen_versions](Model&) { seen_versions.push_back(m.version()); });

    std::string err;
    m.set(1.0, err); // queued, not synchronous, when wired
    EXPECT_TRUE(seen_versions.empty());
    m.set(2.0, err); // coalesced into the pending notification
    app.drain(16);
    // One delivery; the observer re-reads the LATEST version (latest-value
    // coalescing, Table 4.7 lane 2).
    ASSERT_EQ(seen_versions.size(), 1u);
    EXPECT_EQ(seen_versions[0], 2u);
}

TEST(ModelObservability, RejectedNotificationRecoversLatestVersion) {
    VirtualClock clock;
    Application app("models-rejected", clock);
    ModelRegistry registry(app);
    auto& model = static_cast<ScalarModel&>(
        registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0)));
    std::vector<std::uint64_t> seen_versions;
    model.subscribe([&seen_versions](Model& changed) {
        seen_versions.push_back(changed.version());
    });

    app.queue().set_shutdown_admission(true);
    std::string error;
    ASSERT_TRUE(model.set(1.0, error));
    EXPECT_TRUE(seen_versions.empty());
    EXPECT_EQ(model.notification_counters().queue_rejected, 1u);
    app.queue().set_shutdown_admission(false);
    clock.advance_ms(kModelNotificationRecoveryMs);
    app.drain(4096);

    EXPECT_EQ(seen_versions, (std::vector<std::uint64_t>{1}));
    EXPECT_EQ(model.notification_counters().recovered, 1u);
}

TEST(ModelObservability, EvictedNotificationRecoversLatestVersion) {
    VirtualClock clock;
    Application app("models-evicted", clock);
    ModelRegistry registry(app);
    auto& model = static_cast<ScalarModel&>(
        registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0)));
    std::vector<std::uint64_t> seen_versions;
    model.subscribe([&seen_versions](Model& changed) {
        seen_versions.push_back(changed.version());
    });

    std::string error;
    ASSERT_TRUE(model.set(1.0, error));
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key = "model-filler:" + std::to_string(index);
        filler.fn = [] {};
        ASSERT_EQ(app.queue().post(std::move(filler)), PostResult::Accepted);
    }
    clock.advance_ms(kModelNotificationRecoveryMs);
    app.drain(4096);

    EXPECT_EQ(seen_versions, (std::vector<std::uint64_t>{1}));
    EXPECT_EQ(model.notification_counters().recovered, 1u);
}

TEST(ModelObservability, ReentrantMutationSchedulesAnotherNotification) {
    VirtualClock clock;
    Application app("models-reentrant", clock);
    ModelRegistry registry(app);
    auto& model = static_cast<ScalarModel&>(
        registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0)));
    std::vector<std::uint64_t> seen_versions;
    std::string error;
    model.subscribe([&](Model& changed) {
        seen_versions.push_back(changed.version());
        if (changed.version() == 1) {
            EXPECT_TRUE(model.set(2.0, error));
        }
    });

    ASSERT_TRUE(model.set(1.0, error));
    app.drain(4096);

    EXPECT_EQ(seen_versions, (std::vector<std::uint64_t>{1, 2}));
    EXPECT_EQ(model.notification_counters().recovered, 0u);
}

TEST(ModelRegistry, AddressesAndEnumeration) {
    VirtualClock clock;
    Application app("demo", clock);
    ModelRegistry registry(app);
    auto& a = registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0));
    registry.add(std::make_unique<ObjectModel>("cfg"));
    // avui://app/{app}/model/{id} (file 02 §3.5).
    EXPECT_EQ(a.address(), "avui://app/demo/model/cpu");
    EXPECT_EQ(registry.address_of("cfg"), "avui://app/demo/model/cfg");
    EXPECT_TRUE(avui::validate(a.address())); // codec round-trip
    EXPECT_EQ(registry.model_ids(),
              (std::vector<std::string>{"cfg", "cpu"})); // sorted
    EXPECT_THROW(
        registry.add(std::make_unique<ScalarModel>("cpu", "float", 0.0)),
        ModelError); // duplicate
    EXPECT_NE(registry.lookup("cpu"), nullptr);
    EXPECT_EQ(registry.lookup("missing"), nullptr);
    // Ids that cannot form an address segment are rejected at registration.
    EXPECT_THROW(
        registry.add(std::make_unique<ScalarModel>("..", "float", 0.0)),
        ModelError);
    // Models exist independently of any provider (AVUI-DAT-030): no
    // ProviderManager is involved anywhere in this test.
}

} // namespace
} // namespace avui::data::test
