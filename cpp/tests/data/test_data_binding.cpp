// Binding engine tests — Schema 7.2 `avui.binding/v1` (AVUI-DAT-032),
// resolution + graph-build cycle detection (AVUI-DAT-033), the §7.6.4
// failure policies (AVUI-DAT-034) with error records (AVUI-DAT-037), the
// bounded per-binding delivery queue (AVUI-DAT-028), two-way echo
// suppression, record-batch merge into models (Table 7.13), and the
// Table 7.20 freshness path through real bindings (AVUI-DAT-038/039).
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <functional>
#include <limits>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/core/address.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/command.hpp>
#include <avui/data/exec.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/runtime/application.hpp>
#include <avui/widget/presentation.hpp>

#include "../test_async.hpp"

namespace avui::data::test {
namespace {

using nlohmann::json;
using namespace std::chrono_literals;

// A DataWidget with two reactive properties exposed to the binding engine:
// `text` (string) and `value` (float).
class BoundPanel final : public DataWidget {
  public:
    BoundPanel(std::string id, WidgetBindingRegistry& registry)
        : DataWidget(make_config(id)),
          id_copy_(std::move(id)),
          text_(&properties(), "text", text_decl()),
          value_(&properties(), "value", value_decl()) {
        registry.register_widget(id_copy_, this);
        registry.expose(id_copy_, "text",
                        make_property_adapter<std::string>(
                            text_, "string", json_to_string,
                            [](const std::string& s) { return json(s); }));
        registry.expose(id_copy_, "value",
                        make_property_adapter<double>(
                            value_, "float", json_to_double,
                            [](const double& v) { return json(v); }));
    }

    Property<std::string>& text() { return text_; }
    Property<double>& value() { return value_; }

  private:
    static WidgetConfig make_config(const std::string& id) {
        WidgetConfig c;
        c.id = id;
        c.type_name = "Panel";
        c.style_role = "panel";
        return c;
    }
    static PropertyDeclaration<std::string> text_decl() {
        PropertyDeclaration<std::string> d;
        d.initial = "";
        d.invalidation = InvalidationClass::Paint;
        return d;
    }
    static PropertyDeclaration<double> value_decl() {
        PropertyDeclaration<double> d;
        d.initial = 0.0;
        d.invalidation = InvalidationClass::Paint;
        return d;
    }
    std::string id_copy_;
    Property<std::string> text_;
    Property<double> value_;
};

class CooperativePushProvider final : public Provider {
  public:
    explicit CooperativePushProvider(ProviderConfig config)
        : Provider(std::move(config)) {
        mutable_config().mode = ProviderMode::Push;
        mutable_config().coalesce = CoalesceMode::None;
    }

    bool supports_flow_control() const override { return true; }
    bool emit(nlohmann::json value) {
        if (flow_paused()) {
            return false;
        }
        deliver(PollResult::good(std::move(value)));
        return true;
    }
    std::uint64_t pauses() const { return pauses_; }
    std::uint64_t resumes() const { return resumes_; }

  protected:
    void on_flow_paused() override { ++pauses_; }
    void on_flow_resumed() override { ++resumes_; }

  private:
    std::uint64_t pauses_ = 0;
    std::uint64_t resumes_ = 0;
};

BindingDeclaration decl(std::string id, std::string source,
                        std::string target) {
    BindingDeclaration d;
    d.id = std::move(id);
    d.source = std::move(source);
    d.target = std::move(target);
    return d;
}

ProviderConfig provider_config(std::string id) {
    ProviderConfig c;
    c.id = std::move(id);
    c.interval_ms = 60000;
    c.jitter = 0.0;
    return c;
}

// --- Schema 7.2 declaration (AVUI-DAT-032) ---

TEST(BindingDeclaration, JsonRoundTrip) {
    BindingDeclaration d;
    d.id = "cpu-text";
    d.source = "provider:cpu_load.value.percent";
    d.target = "widget:panel.text";
    d.type = "string";
    d.direction = BindingDirection::TwoWay;
    d.transform = {"clamp", "min(value, 100)"};
    d.on_null = NullPolicy::Fallback;
    d.fallback = json("n/a");
    d.on_error = ErrorPolicy::AssignFallback;
    d.disable_after = 3;
    d.merge = MergePolicy::Upsert;
    d.stale_after = 2.5;
    d.update_mode = UpdateMode::SampleEveryN;
    d.sample_n = 5;
    d.queue_depth = 32;
    d.queue_overflow = BindingOverflow::DropOldest;
    d.validate = json{{"min", 0}, {"max", 100}};
    d.location = SourceLocation{"app.av", 12, 4};

    const json j = d.to_json();
    EXPECT_EQ(j.at("$schema"), "avui.binding/v1");
    EXPECT_EQ(j.at("direction"), "two-way");
    EXPECT_EQ(j.at("stale_after"), 2.5); // seconds (Schema 7.2)
    const BindingDeclaration back = BindingDeclaration::from_json(j);
    EXPECT_EQ(back.id, d.id);
    EXPECT_EQ(back.source, d.source);
    EXPECT_EQ(back.target, d.target);
    EXPECT_EQ(back.type, d.type);
    EXPECT_EQ(back.direction, d.direction);
    EXPECT_EQ(back.transform, d.transform);
    EXPECT_EQ(back.on_null, d.on_null);
    EXPECT_EQ(back.fallback, d.fallback);
    EXPECT_EQ(back.on_error, d.on_error);
    EXPECT_EQ(back.disable_after, 3u);
    ASSERT_TRUE(back.merge.has_value());
    EXPECT_EQ(*back.merge, MergePolicy::Upsert);
    ASSERT_TRUE(back.stale_after.has_value());
    EXPECT_DOUBLE_EQ(*back.stale_after, 2.5);
    EXPECT_EQ(back.update_mode, UpdateMode::SampleEveryN);
    EXPECT_EQ(back.sample_n, 5u);
    EXPECT_EQ(j.at("update"), json({{"mode", "sample-every-N"}, {"n", 5}}));
    EXPECT_EQ(back.queue_depth, 32u);
    EXPECT_EQ(back.queue_overflow, BindingOverflow::DropOldest);
    EXPECT_EQ(back.validate, d.validate);
    ASSERT_TRUE(back.location.has_value());
    EXPECT_EQ(back.location->line, 12u);
    // Canonical: a second round-trip is byte-stable.
    EXPECT_EQ(back.to_json(), j);
}

TEST(BindingDeclaration, RejectsInvalid) {
    const auto parse = [](json j) {
        j["id"] = "b";
        j["source"] = "model:m";
        j["target"] = "widget:w.text";
        return BindingDeclaration::from_json(j);
    };
    // AVUI-DAT-034: silent dropping is forbidden — not a valid on_error.
    EXPECT_THROW(parse(json{{"on_error", "silent-drop"}}), BindingError);
    EXPECT_THROW(parse(json{{"on_error", "drop"}}), BindingError);
    EXPECT_THROW(parse(json{{"direction", "sideways"}}), BindingError);
    EXPECT_THROW(parse(json{{"on_null", "ignore"}}), BindingError);
    EXPECT_THROW(parse(json{{"queue", json{{"depth", 0}}}}), BindingError);
    EXPECT_THROW(parse(json{{"queue", json{{"overflow", "explode"}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"on_null", "fallback"}}),
                 BindingError); // no fallback value declared
    EXPECT_THROW(parse(json{{"on_error", "assign-fallback"}}), BindingError);
    EXPECT_THROW(parse(json{{"stale_after", 0}}), BindingError);
    EXPECT_THROW(parse(json{{"stale_after", -1.5}}), BindingError);
    EXPECT_THROW(parse(json{{"stale_after",
                             std::numeric_limits<double>::infinity()}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"$schema", "avui.binding/v2"}}), BindingError);
    EXPECT_THROW(parse(json{{"$schema", 2}}), BindingError);
    EXPECT_THROW(parse(json{{"type", ""}}), BindingError);
    EXPECT_THROW(parse(json{{"update", json::array()}}), BindingError);
    EXPECT_THROW(parse(json{{"update", json{{"mode", "sometimes"}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"update",
                             json{{"mode", "sample-every-N"}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"update",
                             json{{"mode", "sample-every-N"}, {"n", -1}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"update", json{{"mode", "window"}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"update", json{{"mode", "window"},
                                              {"window", 0.0}}}}),
                 BindingError);
    EXPECT_THROW(parse(json{{"queue", json::array()}}), BindingError);
    EXPECT_THROW(parse(json{{"location", json::array()}}), BindingError);
    EXPECT_THROW(parse(json{{"location", json{{"line", -1}}}}), BindingError);
    EXPECT_THROW(parse(json{{"fallback", json::binary({1, 2, 3})}}),
                 BindingError);
    EXPECT_THROW(BindingDeclaration::from_json(json{{"source", "model:m"}}),
                 BindingError); // missing id/target
}

TEST(BindingDeclaration, WindowRoundTripUsesPositiveSeconds) {
    const json source{{"id", "b"},
                      {"source", "model:m"},
                      {"target", "widget:w.text"},
                      {"update", json{{"mode", "window"},
                                      {"window", 0.125}}}};
    const BindingDeclaration declaration =
        BindingDeclaration::from_json(source);
    EXPECT_EQ(declaration.update_mode, UpdateMode::Window);
    EXPECT_DOUBLE_EQ(declaration.update_window_seconds, 0.125);
    EXPECT_EQ(declaration.to_json().at("update"), source.at("update"));
}

TEST(BindingRefParsing, NamespacedReferences) {
    const BindingRef ref = parse_binding_ref("provider:cpu_load.value.percent");
    EXPECT_EQ(ref.kind, BindingRef::Kind::Provider);
    EXPECT_EQ(ref.id, "cpu_load");
    EXPECT_EQ(ref.path, "value.percent");
    EXPECT_EQ(ref.node(), "provider:cpu_load.value.percent");
    EXPECT_EQ(parse_binding_ref("widget:w.text").kind, BindingRef::Kind::Widget);
    EXPECT_EQ(parse_binding_ref("model:m").path, "");
    EXPECT_EQ(parse_binding_ref("provider:feed./items/0").path, "/items/0");
    EXPECT_THROW(parse_binding_ref("cpu_load.value"), BindingError); // no ns
    EXPECT_THROW(parse_binding_ref("thing:x"), BindingError);        // bad ns
    EXPECT_THROW(parse_binding_ref("model:"), BindingError);         // empty id
    EXPECT_THROW(parse_binding_ref("model:m."), BindingError); // empty path
}

TEST(WidgetBindingRegistry, RejectsInvalidAndDuplicateEndpointRegistrations) {
    WidgetBindingRegistry registry;
    BoundPanel first("panel", registry);
    EXPECT_THROW((void)BoundPanel("panel", registry), BindingError);
    EXPECT_THROW(registry.register_widget("", &first), BindingError);
    EXPECT_THROW(registry.register_widget("null", nullptr), BindingError);
    EXPECT_THROW(registry.register_widget("alias", &first), BindingError);

    PropertyAdapter valid = make_property_adapter<double>(
        first.value(), "float", json_to_double,
        [](const double& value) { return json(value); });
    EXPECT_THROW(registry.expose("panel", "", valid), BindingError);

    PropertyAdapter missing_type = valid;
    missing_type.type.clear();
    EXPECT_THROW(registry.expose("panel", "missing-type", missing_type),
                 BindingError);
    PropertyAdapter missing_assign = valid;
    missing_assign.assign = {};
    EXPECT_THROW(registry.expose("panel", "missing-assign", missing_assign),
                 BindingError);
    PropertyAdapter unpaired = valid;
    unpaired.unobserve = {};
    EXPECT_THROW(registry.expose("panel", "unpaired", unpaired), BindingError);
    EXPECT_EQ(registry.widget_ids(), std::vector<std::string>({"panel"}));
}

// --- the engine fixture ---

struct BindingFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"bind", clock};
    ProviderManager manager{app};
    ModelRegistry models{app};
    WidgetBindingRegistry widgets;
    // Declared BEFORE the engine: bindings detach at engine destruction and
    // unobserve widget properties, so panels must outlive the engine.
    std::vector<std::unique_ptr<BoundPanel>> panels;
    std::shared_ptr<TransformRegistry> transforms =
        TransformRegistry::with_builtins();
    std::vector<BindingErrorRecord> sink;
    BindingEngine engine{app, BindingContext{&manager, &models, &widgets},
                         transforms};

    BindingFixture() {
        engine.set_error_sink(
            [this](const BindingErrorRecord& r) { sink.push_back(r); });
    }

    void pump() { app.drain(4096); }
    void advance_to(std::int64_t now_ms) {
        clock.set_ms(now_ms);
        pump();
    }

    // A widgets-registered panel; storage must outlive the binding.
    BoundPanel& panel(const std::string& id) {
        panels.push_back(std::make_unique<BoundPanel>(id, widgets));
        return *panels.back();
    }

    ScalarModel& scalar(const std::string& id, double initial) {
        return static_cast<ScalarModel&>(
            models.add(std::make_unique<ScalarModel>(id, "float", initial)));
    }
    ObjectModel& object(const std::string& id, json initial) {
        return static_cast<ObjectModel&>(
            models.add(std::make_unique<ObjectModel>(id, std::move(initial))));
    }
    TableModel& table(const std::string& id) {
        std::vector<ColumnMeta> columns{
            ColumnMeta{"container", "string", "auto", true, true},
            ColumnMeta{"cpu_pct", "float", "auto", true, true}};
        return static_cast<TableModel&>(models.add(
            std::make_unique<TableModel>(id, "container", std::move(columns))));
    }
};

// --- one-way delivery (AVUI-DAT-032, Table 7.19) ---

TEST_F(BindingFixture, OneWayProviderToWidgetScalar) {
    manager.add(std::make_unique<CallableProvider>(
        provider_config("cpu"),
        [] { return PollResult::good(json{{"value", {{"percent", 63}}}}); }));
    BoundPanel& w = panel("panel");
    const std::uint64_t invalidations_before =
        w.properties().invalidation_count();

    Binding& b = engine.add(
        decl("b-cpu", "provider:cpu.value.percent", "widget:panel.value"));
    // Construction already projects the no-sample-yet row (Table 7.20).
    EXPECT_EQ(w.presentation_state(), PresentationState::Loading);
    EXPECT_EQ(b.address(), "avui://app/bind/binding/b-cpu");

    manager.start("cpu");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] { return b.counters().updates == 1; }));
    EXPECT_DOUBLE_EQ(w.value().get(), 63.0);
    EXPECT_GT(w.properties().invalidation_count(),
              invalidations_before); // AVUI-STA-003 through the seam
    EXPECT_EQ(w.presentation_state(), PresentationState::Normal);
    EXPECT_EQ(b.counters().updates, 1u);
    EXPECT_EQ(b.counters().errors, 0u);
}

TEST_F(BindingFixture, ProviderJsonPointerPathUsesRfc6901Tokens) {
    manager.add(std::make_unique<StaticProvider>(
        provider_config("feed"),
        json{{"items", json::array({json{{"percent/value", 42}}})}}));
    BoundPanel& w = panel("panel");

    Binding& b = engine.add(decl("b-pointer",
                                 "provider:feed./items/0/percent~1value",
                                 "widget:panel.value"));
    manager.start("feed");
    pump();

    EXPECT_DOUBLE_EQ(w.value().get(), 42.0);
    EXPECT_EQ(b.counters().updates, 1u);
    EXPECT_EQ(b.counters().errors, 0u);
}

TEST_F(BindingFixture, WindowModeSelectsProviderPathForEverySample) {
    TestStep flood;
    flood.kind = TestStep::Kind::Flood;
    flood.value = json{{"metric", {{"value", 7}}}};
    flood.count = 3;
    ProviderConfig feed_config = provider_config("feed");
    feed_config.default_merge = "append";
    manager.add(std::make_unique<TestProvider>(
        std::move(feed_config), std::vector<TestStep>{flood}));
    ObjectModel& target = object("target", json{{"values", nullptr}});
    BindingDeclaration d = decl("window-path",
                                "provider:feed.metric.value",
                                "model:target.values");
    d.type = "array";
    d.update_mode = UpdateMode::Window;
    d.update_window_seconds = 0.05;
    Binding& binding = engine.add(std::move(d));

    manager.start("feed");
    pump();
    EXPECT_EQ(target.value_at("values"), nullptr);
    advance_to(50);

    EXPECT_EQ(target.value_at("values"), json::array({7, 7, 7}));
    EXPECT_EQ(binding.counters().updates, 1u);
}

TEST_F(BindingFixture, ReverseLookupFollowsOnlyActiveUpstreamProviderPaths) {
    manager.add(std::make_unique<StaticProvider>(provider_config("feed"), 7));
    manager.add(
        std::make_unique<StaticProvider>(provider_config("unrelated"), 9));
    ObjectModel& state =
        object("state", json{{"value", 0.0}, {"other", 0.0}});
    (void)state;
    BoundPanel& target = panel("target");
    (void)target;

    Binding& feed = engine.add(
        decl("feed-model", "provider:feed", "model:state.value"));
    engine.add(decl("other-model", "provider:unrelated",
                    "model:state.other"));
    engine.add(
        decl("model-widget", "model:state.value", "widget:target.value"));

    EXPECT_EQ(engine.provider_ids_bound_to_widget("target"),
              std::vector<std::string>({"feed"}));
    EXPECT_TRUE(engine.provider_ids_bound_to_widget("missing").empty());

    feed.detach();
    EXPECT_TRUE(engine.provider_ids_bound_to_widget("target").empty());
}

TEST_F(BindingFixture, OnNullSkipFallbackError) {
    ObjectModel& m = object("cfg", json{{"host", "edge"}});
    BoundPanel& w_skip = panel("w-skip");
    BoundPanel& w_fallback = panel("w-fallback");
    BoundPanel& w_error = panel("w-error");

    Binding& b_skip =
        engine.add(decl("b-skip", "model:cfg.host", "widget:w-skip.text"));
    BindingDeclaration d_fb =
        decl("b-fallback", "model:cfg.host", "widget:w-fallback.text");
    d_fb.on_null = NullPolicy::Fallback;
    d_fb.fallback = json("n/a");
    Binding& b_fb = engine.add(std::move(d_fb));
    BindingDeclaration d_err =
        decl("b-error", "model:cfg.host", "widget:w-error.text");
    d_err.on_null = NullPolicy::Error;
    Binding& b_err = engine.add(std::move(d_err));

    m.set_field("host", json(nullptr)); // explicit null, not a missing path
    pump();
    // skip: counted, nothing assigned, not an error (Table 7.19).
    EXPECT_EQ(b_skip.counters().null_skips, 1u);
    EXPECT_EQ(b_skip.counters().errors, 0u);
    EXPECT_EQ(w_skip.text().get(), "");
    // fallback: the declared value is assigned.
    EXPECT_EQ(w_fallback.text().get(), "n/a");
    EXPECT_EQ(b_fb.counters().updates, 1u);
    // error: routes to on_error (keep-last-good default → stale target).
    EXPECT_EQ(b_err.counters().errors, 1u);
    EXPECT_EQ(w_error.presentation_state(), PresentationState::Stale);
    ASSERT_EQ(sink.size(), 1u);
    EXPECT_EQ(sink[0].binding_id, "b-error");
    EXPECT_EQ(sink[0].received_type, "null");
}

// --- §7.6.4 failure policies (AVUI-DAT-034/037) ---

TEST_F(BindingFixture, ErrorPolicyKeepLastGoodMarksStale) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    Binding& b = engine.add(decl("b", "model:m.v", "widget:w.value"));
    m.set_field("v", 5.0); // bindings deliver on change, not at subscribe
    pump();
    ASSERT_DOUBLE_EQ(w.value().get(), 5.0);

    m.set_field("v", "loud"); // type mismatch against float
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 5.0); // last good retained
    EXPECT_EQ(b.counters().errors, 1u);
    EXPECT_EQ(w.presentation_state(), PresentationState::Stale);
    EXPECT_TRUE(w.stale());
    ASSERT_EQ(b.errors().size(), 1u);
    EXPECT_EQ(b.errors()[0].expected_type, "float");
    EXPECT_EQ(b.errors()[0].received_type, "string");
    // The model's change version rides along as the sample sequence.
    EXPECT_EQ(b.errors()[0].sample_sequence, m.version());
}

TEST_F(BindingFixture, ErrorPolicyAssignFallback) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.on_error = ErrorPolicy::AssignFallback;
    d.fallback = json(-1.0);
    Binding& b = engine.add(std::move(d));
    m.set_field("v", 5.0);
    pump();
    ASSERT_DOUBLE_EQ(w.value().get(), 5.0);

    m.set_field("v", "loud");
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), -1.0); // the declared fallback
    EXPECT_EQ(b.counters().errors, 1u);
}

TEST_F(BindingFixture, ErrorPolicyMarkTargetError) {
    ObjectModel& m = object("m", json{{"v", 5.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.on_error = ErrorPolicy::MarkTargetError;
    engine.add(std::move(d));
    pump();

    m.set_field("v", "loud");
    pump();
    EXPECT_EQ(w.presentation_state(), PresentationState::Error);
    EXPECT_EQ(w.availability(), Availability::ERROR);
}

TEST_F(BindingFixture, ErrorPolicyDisableBindingAfterDeclaredFailures) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.on_error = ErrorPolicy::DisableBinding;
    d.disable_after = 2;
    Binding& b = engine.add(std::move(d));
    m.set_field("v", 5.0);
    pump();

    m.set_field("v", "one");
    pump();
    EXPECT_TRUE(b.enabled()); // first failure below the declared count
    m.set_field("v", "two");
    pump();
    EXPECT_FALSE(b.enabled()); // detached after 2 consecutive failures
    EXPECT_EQ(b.counters().errors, 2u);
    EXPECT_EQ(b.counters().consecutive_failures, 2u);
    m.set_field("v", 9.0); // detached: no further updates
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 5.0);
}

TEST_F(BindingFixture, ErrorPolicyFailApplicationEscalatesToBoundary) {
    ObjectModel& m = object("m", json{{"v", 5.0}});
    BoundPanel& w = panel("w");
    (void)w;
    std::vector<BindingErrorRecord> boundary;
    engine.set_error_boundary(
        [&boundary](const BindingErrorRecord& r) { boundary.push_back(r); });
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.on_error = ErrorPolicy::FailApplication;
    d.location = SourceLocation{"app.av", 7, 1};
    engine.add(std::move(d));
    pump();

    m.set_field("v", "loud");
    pump();
    ASSERT_EQ(boundary.size(), 1u);
    EXPECT_EQ(boundary[0].binding_id, "b");
    ASSERT_TRUE(boundary[0].location.has_value());
    EXPECT_EQ(boundary[0].location->file, "app.av");
    EXPECT_NE(boundary[0].message.find("type mismatch"), std::string::npos);
    EXPECT_EQ(app.state(), AppState::CREATED); // custom boundary: no transition
}

TEST_F(BindingFixture, ErrorRecordNamesTheFailingTransform) {
    // clamp on a string input: the transform error is a VALUE routed to the
    // binding error policy (AVUI-DAT-036), recorded with name + index
    // (AVUI-DAT-037).
    ObjectModel& m = object("m", json{{"v", "ok"}});
    (void)m;
    BoundPanel& w = panel("w");
    (void)w;
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.transform = {"clamp"};
    Binding& b = engine.add(std::move(d));
    m.set_field("v", "loud"); // the failing input arrives as a change
    pump();
    EXPECT_EQ(b.counters().errors, 1u);
    ASSERT_EQ(b.errors().size(), 1u);
    const BindingErrorRecord& r = b.errors()[0];
    ASSERT_TRUE(r.transform_name.has_value());
    EXPECT_EQ(*r.transform_name, "clamp");
    ASSERT_TRUE(r.transform_index.has_value());
    EXPECT_EQ(*r.transform_index, 0u);
    EXPECT_EQ(r.received_type, "string");
    EXPECT_EQ(r.source, "model:m.v");
    EXPECT_EQ(r.target, "widget:w.value");
    EXPECT_EQ(r.policy, ErrorPolicy::KeepLastGood);
    // The record serializes for the inspector (§7.6.4 diagnostics seam).
    const json j = r.to_json();
    EXPECT_EQ(j.at("binding_id"), "b");
    EXPECT_EQ(j.at("transform"), "clamp");
    EXPECT_EQ(j.at("transform_index"), 0);
}

TEST_F(BindingFixture, NonFiniteTransformOutputRoutesToErrorPolicy) {
    transforms->add("nonfinite", [](const json&, const json&) {
        return TransformResult::success(
            json(std::numeric_limits<double>::infinity()));
    });
    ObjectModel& m = object("m", json{{"v", 1.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.transform = {"nonfinite"};
    Binding& b = engine.add(std::move(d));

    m.set_field("v", 2.0);
    pump();

    EXPECT_DOUBLE_EQ(w.value().get(), 0.0);
    EXPECT_EQ(b.counters().errors, 1u);
    ASSERT_EQ(b.errors().size(), 1u);
    EXPECT_EQ(b.errors()[0].transform_name, "nonfinite");
    EXPECT_EQ(b.errors()[0].transform_index, 0u);
    EXPECT_NE(b.errors()[0].message.find("transform.value"),
              std::string::npos);
}

TEST_F(BindingFixture, TransformChainRegisteredAndExpression) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    // clamp with no args is identity on numbers; the expression caps at 100.
    d.transform = {"clamp", "min(value, 100)"};
    engine.add(std::move(d));
    m.set_field("v", 250.0);
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 100.0);
}

TEST_F(BindingFixture, ManagedTransformRunsOffWriterAndReturnsThroughLaneTwo) {
    const std::thread::id writer = std::this_thread::get_id();
    std::thread::id worker;
    std::thread::id inline_before;
    std::thread::id inline_after;
    transforms->add("inline-before",
                    [&inline_before](const json& input, const json&) {
                        inline_before = std::this_thread::get_id();
                        return TransformResult::success(input);
                    });
    transforms->add(
        "heavy-double",
        [&worker](const json& input, const json&) {
            worker = std::this_thread::get_id();
            const double value = input.get<double>();
            if (value < 0.0) {
                throw std::runtime_error("heavy transform rejected value");
            }
            return TransformResult::success(json(value * 2.0));
        },
        "", false, TransformPlacement::ManagedWorker);
    transforms->add("inline-after",
                    [&inline_after](const json& input, const json&) {
                        inline_after = std::this_thread::get_id();
                        return TransformResult::success(input);
                    });

    ObjectModel& model = object("m", json{{"v", 0.0}});
    BoundPanel& target = panel("w");
    BindingDeclaration declaration =
        decl("heavy", "model:m.v", "widget:w.value");
    declaration.transform = {"inline-before", "heavy-double", "inline-after"};
    Binding& binding = engine.add(std::move(declaration));

    const auto wait_for = [this](const std::function<bool()>& ready) {
        const auto deadline = std::chrono::steady_clock::now() + 5s;
        while (!ready() && std::chrono::steady_clock::now() < deadline) {
            pump();
            std::this_thread::sleep_for(1ms);
        }
        pump();
        return ready();
    };

    model.set_field("v", 21.0);
    ASSERT_TRUE(wait_for([&binding] {
        return binding.counters().updates == 1;
    }));
    EXPECT_DOUBLE_EQ(target.value().get(), 42.0);
    EXPECT_NE(worker, writer);
    EXPECT_EQ(inline_before, writer);
    EXPECT_EQ(inline_after, writer);
    EXPECT_EQ(binding.counters().worker_submitted, 1u);
    EXPECT_EQ(binding.counters().worker_completed, 1u);
    EXPECT_EQ(binding.counters().worker_rejected, 0u);

    model.set_field("v", -1.0);
    ASSERT_TRUE(wait_for([&binding] {
        return binding.counters().errors == 1;
    }));
    EXPECT_DOUBLE_EQ(target.value().get(), 42.0); // keep-last-good
    ASSERT_EQ(binding.errors().size(), 1u);
    EXPECT_EQ(binding.errors()[0].transform_name, "heavy-double");
    EXPECT_NE(binding.errors()[0].message.find("transform.failure"),
              std::string::npos);
    EXPECT_EQ(binding.counters().worker_submitted, 2u);
    EXPECT_EQ(binding.counters().worker_completed, 2u);
}

TEST_F(BindingFixture, SaturatedManagedTransformExecutorUsesErrorPolicy) {
    transforms->add(
        "heavy", [](const json& input, const json&) {
            return TransformResult::success(input);
        },
        "", false, TransformPlacement::ManagedWorker);
    ObjectModel& model = object("m", json{{"v", 1.0}});
    (void)model;
    BoundPanel& target = panel("w");
    (void)target;

    ThreadExecutor executor(1, 1);
    std::mutex mutex;
    std::condition_variable changed;
    bool entered = false;
    bool release = false;
    EXPECT_TRUE(executor.try_submit([&] {
        std::unique_lock<std::mutex> lock(mutex);
        entered = true;
        changed.notify_all();
        changed.wait(lock, [&release] { return release; });
    }));
    {
        std::unique_lock<std::mutex> lock(mutex);
        if (!changed.wait_for(lock, 5s, [&entered] { return entered; })) {
            release = true;
            lock.unlock();
            changed.notify_all();
            executor.shutdown();
            FAIL() << "blocking transform-executor task did not start";
            return;
        }
    }
    // One running task plus one queued task saturates the executor's pending
    // queue, so the binding's non-blocking submission must be rejected.
    EXPECT_TRUE(executor.try_submit([] {}));

    BindingServices services;
    services.queue = &app.queue();
    services.scheduler = &app.scheduler();
    services.clock = &clock;
    services.transform_executor = &executor;
    BindingDeclaration declaration =
        decl("busy", "model:m.v", "widget:w.value");
    declaration.transform = {"heavy"};
    Binding binding(std::move(declaration),
                    BindingContext{&manager, &models, &widgets}, services,
                    transforms.get());
    model.set_field("v", 2.0);
    pump();
    const auto counters = binding.counters();
    const auto errors = binding.errors();
    binding.detach();
    {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
    }
    changed.notify_all();
    executor.shutdown();

    EXPECT_EQ(counters.worker_submitted, 0u);
    EXPECT_EQ(counters.worker_rejected, 1u);
    EXPECT_EQ(counters.errors, 1u);
    ASSERT_EQ(errors.size(), 1u);
    EXPECT_NE(errors[0].message.find("transform.worker_busy"),
              std::string::npos);
    EXPECT_EQ(errors[0].transform_name, "heavy");
}

TEST_F(BindingFixture, ManagedTransformTimeoutRecoversQueuedSamples) {
    std::mutex mutex;
    std::condition_variable changed;
    bool entered = false;
    bool release = false;
    transforms->add(
        "deadline-heavy",
        [&](const json& input, const json&) {
            if (input == 1.0) {
                std::unique_lock<std::mutex> lock(mutex);
                entered = true;
                changed.notify_all();
                changed.wait(lock, [&release] { return release; });
            }
            return TransformResult::success(input);
        },
        "", false, TransformPlacement::ManagedWorker);
    ObjectModel& source = object("deadline-source", json{{"v", 0.0}});
    ObjectModel& target = object("deadline-target", json{{"v", 0.0}});
    ThreadExecutor executor(2, 4);
    BindingServices services;
    services.queue = &app.queue();
    services.scheduler = &app.scheduler();
    services.clock = &clock;
    services.transform_executor = &executor;
    services.transform_timeout_ms = 25;
    BindingDeclaration declaration = decl(
        "deadline", "model:deadline-source.v", "model:deadline-target.v");
    declaration.type = "float";
    declaration.transform = {"deadline-heavy"};
    declaration.update_mode = UpdateMode::EverySample;
    Binding binding(std::move(declaration),
                    BindingContext{&manager, &models, &widgets}, services,
                    transforms.get());

    source.set_field("v", 1.0);
    pump();
    {
        std::unique_lock<std::mutex> lock(mutex);
        if (!changed.wait_for(lock, 5s, [&entered] { return entered; })) {
            release = true;
            lock.unlock();
            changed.notify_all();
            binding.detach();
            executor.shutdown();
            FAIL() << "managed transform did not start";
            return;
        }
    }
    source.set_field("v", 2.0);
    pump();
    clock.advance_ms(25);
    pump();
    const bool recovered = test_support::wait_until(
        app, [&target] { return target.value_at("v") == 2.0; });

    EXPECT_EQ(binding.counters().worker_timed_out, 1u);
    EXPECT_EQ(binding.counters().worker_late_discarded, 1u);
    EXPECT_EQ(binding.counters().worker_submitted, 2u);
    EXPECT_EQ(binding.counters().worker_completed, 1u);
    EXPECT_EQ(binding.counters().errors, 1u);
    EXPECT_EQ(binding.errors().size(), 1u);
    if (!binding.errors().empty()) {
        EXPECT_NE(binding.errors()[0].message.find("transform.worker_timeout"),
                  std::string::npos);
    }

    {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
    }
    changed.notify_all();
    const bool workers_completed = test_support::wait_until(app, [&executor] {
        return executor.counters().completed == 2;
    });
    pump();
    EXPECT_TRUE(recovered);
    EXPECT_TRUE(workers_completed);
    EXPECT_EQ(target.value_at("v"), 2.0);
    EXPECT_EQ(binding.counters().worker_completed, 1u);
    binding.detach();
    executor.shutdown();
}

TEST_F(BindingFixture, RejectedManagedTransformCompletionTimesOutAndRecovers) {
    std::mutex mutex;
    std::condition_variable changed;
    bool entered = false;
    bool release = false;
    transforms->add(
        "queue-heavy",
        [&](const json& input, const json&) {
            if (input == 1.0) {
                std::unique_lock<std::mutex> lock(mutex);
                entered = true;
                changed.notify_all();
                changed.wait(lock, [&release] { return release; });
            }
            return TransformResult::success(input);
        },
        "", false, TransformPlacement::ManagedWorker);
    ObjectModel& source = object("queue-source", json{{"v", 0.0}});
    ObjectModel& target = object("queue-target", json{{"v", 0.0}});
    ThreadExecutor executor(1, 2);
    BindingServices services;
    services.queue = &app.queue();
    services.scheduler = &app.scheduler();
    services.clock = &clock;
    services.transform_executor = &executor;
    services.transform_timeout_ms = 25;
    BindingDeclaration declaration = decl(
        "queue-rejection", "model:queue-source.v", "model:queue-target.v");
    declaration.type = "float";
    declaration.transform = {"queue-heavy"};
    Binding binding(std::move(declaration),
                    BindingContext{&manager, &models, &widgets}, services,
                    transforms.get());

    source.set_field("v", 1.0);
    pump();
    {
        std::unique_lock<std::mutex> lock(mutex);
        if (!changed.wait_for(lock, 5s, [&entered] { return entered; })) {
            release = true;
            lock.unlock();
            changed.notify_all();
            binding.detach();
            executor.shutdown();
            FAIL() << "managed transform did not start";
            return;
        }
    }
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.fn = [] {};
        EXPECT_EQ(app.queue().post(std::move(filler)), PostResult::Accepted);
    }
    {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
    }
    changed.notify_all();
    const auto rejected_deadline = std::chrono::steady_clock::now() + 5s;
    while (binding.counters().worker_queue_rejected != 1u &&
           std::chrono::steady_clock::now() < rejected_deadline) {
        std::this_thread::sleep_for(1ms);
    }
    ASSERT_EQ(binding.counters().worker_queue_rejected, 1u);

    clock.advance_ms(25);
    pump();
    EXPECT_EQ(binding.counters().worker_timed_out, 1u);
    ASSERT_EQ(binding.errors().size(), 1u);
    EXPECT_NE(binding.errors()[0].message.find("transform.worker_timeout"),
              std::string::npos);

    source.set_field("v", 2.0);
    pump();
    ASSERT_TRUE(test_support::wait_until(
        app, [&target] { return target.value_at("v") == 2.0; }));
    EXPECT_EQ(binding.counters().worker_submitted, 2u);
    EXPECT_EQ(binding.counters().worker_completed, 1u);
    binding.detach();
    executor.shutdown();
}

TEST_F(BindingFixture, ManagedTransformsPreserveEverySampleOrder) {
    std::mutex mutex;
    std::condition_variable changed;
    bool entered = false;
    bool release = false;
    std::vector<int> calls;
    transforms->add(
        "ordered-heavy",
        [&](const json& input, const json&) {
            const int value = input.get<int>();
            {
                std::unique_lock<std::mutex> lock(mutex);
                calls.push_back(value);
                if (value == 1) {
                    entered = true;
                    changed.notify_all();
                    changed.wait(lock, [&release] { return release; });
                }
            }
            return TransformResult::success(input);
        },
        "", false, TransformPlacement::ManagedWorker);
    ObjectModel& source = object("source", json{{"v", 0}});
    ObjectModel& target = object("target", json{{"v", 0}});
    BindingDeclaration declaration =
        decl("ordered", "model:source.v", "model:target.v");
    declaration.type = "int";
    declaration.transform = {"ordered-heavy"};
    declaration.update_mode = UpdateMode::EverySample;
    Binding& binding = engine.add(std::move(declaration));

    source.set_field("v", 1);
    pump();
    {
        std::unique_lock<std::mutex> lock(mutex);
        if (!changed.wait_for(lock, 5s, [&entered] { return entered; })) {
            release = true;
            lock.unlock();
            changed.notify_all();
            FAIL() << "first managed transform did not start";
            return;
        }
    }
    source.set_field("v", 2);
    pump();
    source.set_field("v", 3);
    pump();
    EXPECT_EQ(binding.counters().worker_submitted, 1u);
    EXPECT_EQ(target.value_at("v"), 0);
    {
        std::lock_guard<std::mutex> lock(mutex);
        release = true;
    }
    changed.notify_all();

    const auto deadline = std::chrono::steady_clock::now() + 5s;
    while (binding.counters().updates != 3 &&
           std::chrono::steady_clock::now() < deadline) {
        pump();
        std::this_thread::sleep_for(1ms);
    }
    pump();
    EXPECT_EQ(binding.counters().updates, 3u);
    EXPECT_EQ(binding.counters().worker_completed, 3u);
    EXPECT_EQ(calls, std::vector<int>({1, 2, 3}));
    EXPECT_EQ(target.value_at("v"), 3);
}

TEST_F(BindingFixture, TargetSideValidationRoutesToErrorPolicy) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m.v", "widget:w.value");
    d.validate = json{{"min", 0}, {"max", 100}};
    Binding& b = engine.add(std::move(d));
    m.set_field("v", 50.0);
    pump();
    ASSERT_DOUBLE_EQ(w.value().get(), 50.0);

    m.set_field("v", 500.0);
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 50.0);
    EXPECT_EQ(b.counters().errors, 1u);
    EXPECT_NE(b.errors()[0].message.find("validate.max"), std::string::npos);
}

// --- cycle detection (AVUI-DAT-033) ---

TEST_F(BindingFixture, CycleDetectionRejectsCrossBindingLoops) {
    ScalarModel& m = scalar("m", 1.0);
    BoundPanel& w = panel("w");
    (void)m;
    (void)w;
    engine.add(decl("b1", "model:m", "widget:w.value")); // one-way: fine

    // A single two-way binding is its own two legitimate flows, not a cycle.
    ScalarModel& m2 = scalar("m2", 2.0);
    BoundPanel& w2 = panel("w2");
    (void)m2;
    (void)w2;
    BindingDeclaration two = decl("b2", "model:m2", "widget:w2.value");
    two.direction = BindingDirection::TwoWay;
    EXPECT_NO_THROW(engine.add(two));

    // Closing a loop across two DISTINCT bindings is rejected with the
    // dependency path in the diagnostic.
    BindingDeclaration closing = decl("b3", "widget:w.value", "model:m");
    closing.direction = BindingDirection::TwoWay;
    try {
        engine.add(closing);
        FAIL() << "expected a binding.cycle rejection";
    } catch (const BindingError& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("binding.cycle"), std::string::npos);
        EXPECT_NE(what.find("model:m"), std::string::npos);
        EXPECT_NE(what.find("widget:w.value"), std::string::npos);
    }
    EXPECT_EQ(engine.size(), 2u); // the rejected binding was not added
}

// --- two-way / to-source flows (echo guard, AVUI-DAT-033) ---

TEST_F(BindingFixture, TwoWaySyncsBothDirectionsWithoutLooping) {
    ScalarModel& m = scalar("m", 0.0);
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m", "widget:w.value");
    d.direction = BindingDirection::TwoWay;
    Binding& b = engine.add(std::move(d));
    pump();
    // No change yet: bindings deliver on change, not at subscribe.
    EXPECT_DOUBLE_EQ(w.value().get(), 0.0);

    // Widget edit writes back to the model (synchronously through the
    // property observer); the echo guard stops the bounce.
    w.value().set(42.0);
    pump();
    EXPECT_DOUBLE_EQ(m.value().get<double>(), 42.0);
    EXPECT_EQ(b.counters().errors, 0u);

    // Model change flows to the widget.
    std::string error;
    ASSERT_TRUE(m.set(7.0, error)) << error;
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 7.0);
    // Two model→widget deliveries: the write-back's own change echoes back
    // once (the echo guard stops recursion; the property's equal-value
    // assignment is a no-op) plus the explicit model set.
    EXPECT_EQ(b.counters().updates, 2u);
    EXPECT_EQ(b.counters().errors, 0u);
}

TEST_F(BindingFixture, OneWayToSourceWritesBackOnly) {
    ScalarModel& m = scalar("m", 1.0);
    BoundPanel& w = panel("w");
    BindingDeclaration d = decl("b", "model:m", "widget:w.value");
    d.direction = BindingDirection::OneWayToSource;
    Binding& b = engine.add(std::move(d));
    pump();
    // No forward flow: the widget keeps its initial value.
    EXPECT_DOUBLE_EQ(w.value().get(), 0.0);

    w.value().set(9.0);
    pump();
    EXPECT_DOUBLE_EQ(m.value().get<double>(), 9.0);
    EXPECT_EQ(b.counters().updates, 0u); // write-back is not an update

    std::string error;
    ASSERT_TRUE(m.set(3.0, error)) << error;
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 9.0); // still no forward flow
}

TEST_F(BindingFixture, WidgetBindingOwnsResolvedAdaptersAcrossRegistryMutation) {
    BoundPanel& source = panel("source");
    BoundPanel& target = panel("target");
    BoundPanel& replacement = panel("replacement");
    BindingDeclaration d =
        decl("widget-snapshot", "widget:source.value", "widget:target.value");
    d.direction = BindingDirection::TwoWay;
    Binding& binding = engine.add(std::move(d));

    // Re-exposing the same endpoint mutates registry storage. An established
    // binding must retain the adapter it resolved, just as Python retains the
    // original PropertyAdapter object.
    widgets.expose("source", "value",
                   make_property_adapter<double>(
                       replacement.value(), "float", json_to_double,
                       [](const double& value) { return json(value); }));
    widgets.unregister_widget("source");
    EXPECT_EQ(widgets.widget("source"), nullptr);

    source.value().set(31.0);
    pump();
    EXPECT_DOUBLE_EQ(target.value().get(), 31.0);
    EXPECT_DOUBLE_EQ(replacement.value().get(), 0.0);

    target.value().set(64.0);
    pump();
    EXPECT_DOUBLE_EQ(source.value().get(), 64.0);
    EXPECT_DOUBLE_EQ(replacement.value().get(), 0.0);
    EXPECT_EQ(binding.counters().errors, 0u);
}

TEST_F(BindingFixture, ConstructorFailureUnwindsPartialWidgetSubscription) {
    BoundPanel& source = panel("source");
    (void)panel("target");
    const PropertyAdapter* registered = widgets.property("target", "value");
    ASSERT_NE(registered, nullptr);
    PropertyAdapter failing = *registered;
    failing.observe = [](std::function<void()>) -> std::uint64_t {
        throw std::runtime_error("target observe failed");
    };
    widgets.expose("target", "value", std::move(failing));

    const std::size_t observers_before = source.value().observer_count();
    BindingDeclaration d = decl("partial", "widget:source.value",
                                "widget:target.value");
    d.direction = BindingDirection::TwoWay;
    EXPECT_THROW(engine.add(std::move(d)), std::runtime_error);
    EXPECT_EQ(source.value().observer_count(), observers_before);
    EXPECT_EQ(engine.size(), 0u);
}

// --- record-batch merge into models (Table 7.13, AVUI-DAT-024) ---

TEST_F(BindingFixture, ProviderBatchUpsertMergesIntoTableModel) {
    TableModel& t = table("containers");
    auto batch = std::make_shared<json>(json::array(
        {json{{"container", "web"}, {"cpu_pct", 12.5}},
         json{{"container", "db"}, {"cpu_pct", 40.0}}}));
    manager.add(std::make_unique<CallableProvider>(
        provider_config("feed"),
        [batch] { return PollResult::good(*batch); }));

    BindingDeclaration d = decl("b", "provider:feed", "model:containers");
    d.merge = MergePolicy::Upsert;
    Binding& b = engine.add(std::move(d));
    manager.start("feed");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] { return b.counters().updates == 1; }));
    ASSERT_EQ(t.row_count(), 2u);
    EXPECT_EQ(b.counters().updates, 1u);
    const BufferedRecord* web = t.find_by_key("web");
    ASSERT_NE(web, nullptr);
    const std::uint64_t web_seq = web->seq;
    EXPECT_DOUBLE_EQ(web->record.at("cpu_pct").get<double>(), 12.5);

    // Second run: an updated row merges IN PLACE (stable identity,
    // AVUI-DAT-031) and a new key appends.
    *batch = json::array({json{{"container", "web"}, {"cpu_pct", 90.0}},
                          json{{"container", "cache"}, {"cpu_pct", 3.0}}});
    advance_to(60001); // the 60s polling interval elapses
    ASSERT_TRUE(test_support::wait_until(
        app, [&] { return b.counters().updates == 2; }));
    ASSERT_EQ(t.row_count(), 3u);
    web = t.find_by_key("web");
    ASSERT_NE(web, nullptr);
    EXPECT_EQ(web->seq, web_seq); // in-place refresh preserves record identity
    EXPECT_DOUBLE_EQ(web->record.at("cpu_pct").get<double>(), 90.0);
    EXPECT_NE(t.find_by_key("cache"), nullptr);
    EXPECT_EQ(b.counters().updates, 2u);
}

TEST_F(BindingFixture, MergeConfigTimeRejections) {
    table("containers");
    models.add(std::make_unique<StreamModel>("events")); // keyless
    models.add(std::make_unique<KeyedListModel>("items", "name"));
    scalar("gauge", 0.0);

    BindingDeclaration upsert_keyless =
        decl("b1", "model:gauge", "model:events");
    upsert_keyless.merge = MergePolicy::Upsert;
    EXPECT_THROW(engine.add(upsert_keyless), BindingError)
        << "upsert requires the target's declared key (Table 7.13)";

    BindingDeclaration merge_scalar = decl("b2", "model:gauge", "model:gauge");
    merge_scalar.merge = MergePolicy::Replace;
    EXPECT_THROW(engine.add(merge_scalar), BindingError)
        << "merge is inapplicable to scalar bindings (Table 7.19)";

    BindingDeclaration append_keyed =
        decl("b3", "model:gauge", "model:items");
    append_keyed.merge = MergePolicy::Append;
    EXPECT_THROW(engine.add(append_keyed), BindingError)
        << "append is inapplicable to keyed lists (unique keys)";

    // Validation is side-effect free: nothing was registered.
    EXPECT_EQ(engine.size(), 0u);
}

// --- freshness through the real binding path (AVUI-DAT-038/039) ---

TEST_F(BindingFixture, BindingStaleAfterOverridesProviderWindow) {
    ProviderConfig config = provider_config("metrics");
    config.stale_after_ms = 10000; // the provider's own window
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [] { return PollResult::good(json(1)); }));
    BoundPanel& w = panel("w");

    BindingDeclaration d = decl("b", "provider:metrics", "widget:w.value");
    d.stale_after = 2.0; // seconds (Schema 7.2); takes precedence
    engine.add(std::move(d));
    manager.start("metrics");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return w.presentation_state() == PresentationState::Normal;
        }));
    ASSERT_EQ(w.presentation_state(), PresentationState::Normal);

    advance_to(1999);
    EXPECT_EQ(w.presentation_state(), PresentationState::Normal);
    advance_to(2001); // binding window crossed; provider window is 10s
    EXPECT_EQ(manager.lookup("metrics")->state(), ProviderState::READY);
    EXPECT_EQ(w.presentation_state(), PresentationState::Stale);
    EXPECT_TRUE(w.stale());
}

TEST_F(BindingFixture, ProviderFailureProjectsErrorThroughBinding) {
    ProviderConfig config = provider_config("bad");
    config.retry.max = 1;
    config.retry.cap_ms = 60000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config),
        [] { return PollResult::failure("connection refused"); }));
    BoundPanel& w = panel("w");
    Binding& b = engine.add(decl("b", "provider:bad", "widget:w.value"));
    manager.start("bad");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return w.presentation_state() == PresentationState::Error;
        }));
    EXPECT_EQ(w.presentation_state(), PresentationState::Error);
    EXPECT_EQ(w.availability(), Availability::ERROR);
    // Non-good envelopes are counted, never assigned (Table 7.20).
    EXPECT_EQ(b.counters().updates, 0u);
    EXPECT_DOUBLE_EQ(w.value().get(), 0.0);
}

// --- the bounded per-binding queue (Table 7.16 stage 4, AVUI-DAT-028) ---
//
// Direct Binding construction against a STANDALONE ModelRegistry (no app
// queue → synchronous model change notification) so pushes accumulate in
// the binding queue until the app queue is drained.

struct QueueFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"queue", clock};
    ModelRegistry models{"queue"}; // standalone: synchronous notify
    std::shared_ptr<TransformRegistry> transforms =
        TransformRegistry::with_builtins();

    ObjectModel& src() {
        return static_cast<ObjectModel&>(
            models.add(std::make_unique<ObjectModel>("src", json{{"v", 0}})));
    }
    ObjectModel& dst() {
        return static_cast<ObjectModel&>(
            models.add(std::make_unique<ObjectModel>("dst", json{{"v", 0}})));
    }

    std::unique_ptr<Binding> bind(BindingDeclaration d) {
        BindingServices services;
        services.queue = &app.queue();
        services.scheduler = &app.scheduler();
        services.clock = &app.clock();
        return std::make_unique<Binding>(std::move(d),
                                         BindingContext{nullptr, &models,
                                                        nullptr},
                                         services, transforms.get());
    }

    json dst_value() { return dst_model_->value_at("v"); }
    ObjectModel* dst_model_ = nullptr;
};

TEST_F(QueueFixture, RejectedPumpRecoversPendingUpdate) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    auto b = bind(decl("rejected", "model:src.v", "model:dst.v"));

    app.queue().set_shutdown_admission(true);
    m.set_field("v", 17);
    EXPECT_EQ(b->counters().pump_queue_rejected, 1u);
    EXPECT_EQ(b->queue_counters().delivered, 0u);
    EXPECT_EQ(dst_value(), 0);

    app.queue().set_shutdown_admission(false);
    clock.advance_ms(kBindingPumpRecoveryMs);
    app.drain(4096);

    EXPECT_EQ(dst_value(), 17);
    EXPECT_EQ(b->queue_counters().delivered, 1u);
    EXPECT_EQ(b->counters().pump_recovered, 1u);
}

TEST_F(QueueFixture, EvictedPumpRecoversPendingUpdate) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    auto b = bind(decl("evicted", "model:src.v", "model:dst.v"));

    m.set_field("v", 23);
    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key = "binding-filler:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_EQ(app.queue().post(std::move(filler)), PostResult::Accepted);
    }
    EXPECT_EQ(b->queue_counters().delivered, 0u);

    clock.advance_ms(kBindingPumpRecoveryMs);
    app.drain(4096);

    EXPECT_EQ(dst_value(), 23);
    EXPECT_EQ(b->queue_counters().delivered, 1u);
    EXPECT_EQ(b->counters().pump_queue_rejected, 0u);
    EXPECT_EQ(b->counters().pump_recovered, 1u);
}

TEST_F(QueueFixture, DropOldestEvictsCounted) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    BindingDeclaration d = decl("b", "model:src.v", "model:dst.v");
    d.update_mode = UpdateMode::EverySample;
    d.queue_depth = 2;
    d.queue_overflow = BindingOverflow::DropOldest;
    auto b = bind(std::move(d));

    for (int i = 1; i <= 5; ++i) {
        m.set_field("v", i); // synchronous push; no drain between sets
    }
    EXPECT_EQ(b->queue_counters().pushed, 5u);
    EXPECT_EQ(b->queue_counters().dropped_oldest, 3u);

    app.drain(4096);
    EXPECT_EQ(b->queue_counters().delivered, 2u); // only the last two
    EXPECT_EQ(dst_value(), 5);
    EXPECT_EQ(b->counters().updates, 2u);
}

TEST_F(QueueFixture, CoalesceLatestKeepsNewest) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    BindingDeclaration d = decl("b", "model:src.v", "model:dst.v");
    d.update_mode = UpdateMode::EverySample;
    d.queue_depth = 2;
    d.queue_overflow = BindingOverflow::CoalesceLatest;
    auto b = bind(std::move(d));

    for (int i = 1; i <= 5; ++i) {
        m.set_field("v", i);
    }
    EXPECT_EQ(b->queue_counters().coalesced, 3u);
    app.drain(4096);
    EXPECT_EQ(b->queue_counters().delivered, 2u);
    EXPECT_EQ(dst_value(), 5); // the latest wins
}

TEST_F(QueueFixture, LatestValueModeDeliversOnlyTheNewest) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    auto b = bind(decl("b", "model:src.v", "model:dst.v")); // defaults
    for (int i = 1; i <= 5; ++i) {
        m.set_field("v", i);
    }
    EXPECT_EQ(b->queue_counters().coalesced, 4u);
    app.drain(4096);
    EXPECT_EQ(b->queue_counters().delivered, 1u);
    EXPECT_EQ(dst_value(), 5);
    EXPECT_EQ(b->counters().updates, 1u);
}

TEST_F(QueueFixture, WindowModeCollectsUntilItsMonotonicDeadline) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    BindingDeclaration d = decl("b", "model:src.v", "model:dst.v");
    d.type = "array";
    d.update_mode = UpdateMode::Window;
    d.update_window_seconds = 0.05;
    auto b = bind(std::move(d));

    for (int value = 1; value <= 3; ++value) {
        m.set_field("v", value);
    }
    app.drain(4096);
    EXPECT_EQ(dst_value(), 0);
    clock.advance_ms(49);
    EXPECT_EQ(app.scheduler().run_due(), 0u);
    clock.advance_ms(1);
    EXPECT_EQ(app.scheduler().run_due(), 1u);
    app.drain(4096);

    EXPECT_EQ(dst_value(), json::array({1, 2, 3}));
    EXPECT_EQ(b->queue_counters().delivered, 1u);
    EXPECT_EQ(b->counters().updates, 1u);

    m.set_field("v", 4);
    EXPECT_EQ(app.scheduler().pending_count(), 1u);
    b->detach();
    EXPECT_EQ(app.scheduler().pending_count(), 0u);
}

TEST_F(QueueFixture, ExplicitScopeOwnsWindowTimer) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    Scope scope(ScopeKind::Binding, "binding:scoped-window");
    BindingServices services;
    services.queue = &app.queue();
    services.scheduler = &app.scheduler();
    services.clock = &app.clock();
    services.scope = &scope;
    BindingDeclaration d =
        decl("scoped-window", "model:src.v", "model:dst.v");
    d.type = "array";
    d.update_mode = UpdateMode::Window;
    d.update_window_seconds = 0.05;
    auto binding = std::make_unique<Binding>(
        std::move(d), BindingContext{nullptr, &models, nullptr}, services,
        transforms.get());

    m.set_field("v", 7);
    ASSERT_EQ(app.scheduler().pending_count(), 1u);
    scope.teardown();
    EXPECT_EQ(app.scheduler().pending_count(), 0u);
    clock.advance_ms(50);
    app.drain(4096);
    EXPECT_EQ(dst_value(), 0);
    EXPECT_EQ(binding->counters().updates, 0u);
}

TEST_F(QueueFixture, PauseUpstreamRejectsNonProviderSource) {
    ObjectModel& m = src();
    dst_model_ = &dst();
    BindingDeclaration d = decl("b", "model:src.v", "model:dst.v");
    d.update_mode = UpdateMode::EverySample;
    d.queue_depth = 1;
    d.queue_overflow = BindingOverflow::PauseUpstream;
    EXPECT_THROW(bind(std::move(d)), BindingError);
    (void)m;
}

TEST_F(BindingFixture, PauseUpstreamDefersAndResumesWithoutLoss) {
    ProviderConfig config = provider_config("flow");
    auto provider = std::make_unique<CooperativePushProvider>(config);
    CooperativePushProvider* raw = provider.get();
    manager.add(std::move(provider));
    ObjectModel& target = object("target", json{{"v", 0}});
    BindingDeclaration d =
        decl("flow-binding", "provider:flow", "model:target.v");
    d.update_mode = UpdateMode::EverySample;
    d.queue_depth = 1;
    d.queue_overflow = BindingOverflow::PauseUpstream;
    Binding& binding = engine.add(std::move(d));

    manager.start("flow");
    for (int value = 1; value <= 5; ++value) {
        ASSERT_TRUE(raw->emit(value));
    }
    pump();

    EXPECT_EQ(target.value_at("v"), 5);
    EXPECT_EQ(binding.queue_counters().pause_requests, 2u);
    EXPECT_EQ(binding.queue_counters().delivered, 5u);
    EXPECT_EQ(raw->pauses(), 2u);
    EXPECT_EQ(raw->resumes(), 2u);
    EXPECT_FALSE(raw->flow_paused());
    EXPECT_EQ(manager.counters().flow_deferred, 2u);
    EXPECT_EQ(manager.counters().flow_pauses, 2u);
    EXPECT_EQ(manager.counters().flow_resumes, 2u);
    EXPECT_EQ(raw->counters().dropped, 0u);
}

TEST_F(QueueFixture, AppendMergeUpgradesToEverySample) {
    // latest-value would silently collapse record batches (AVUI-DAT-028
    // stream/log rule): append-merge bindings are auto-upgraded.
    models.add(std::make_unique<StreamModel>("events"));
    ObjectModel& m = src();
    BindingDeclaration d = decl("b", "model:src.batch", "model:events");
    d.merge = MergePolicy::Append;
    d.update_mode = UpdateMode::LatestValue; // declared default…
    auto b = bind(std::move(d));

    // Merge batches are record arrays (Table 7.13).
    m.set_field("batch", json::array({json{{"n", 1}}}));
    m.set_field("batch", json::array({json{{"n", 2}}, json{{"n", 3}}}));
    app.drain(4096);
    auto* events = static_cast<StreamModel*>(models.lookup("events"));
    ASSERT_NE(events, nullptr);
    // …the runtime upgrade delivered BOTH batches (no silent collapse).
    EXPECT_EQ(b->queue_counters().delivered, 2u);
    EXPECT_EQ(b->counters().updates, 2u);
    EXPECT_EQ(b->counters().errors, 0u);
    EXPECT_EQ(events->size(), 3u);
}

// --- teardown (§7.6.2 per-binding scopes) ---

TEST_F(BindingFixture, ScopeTeardownDetachesBindings) {
    ObjectModel& m = object("m", json{{"v", 0.0}});
    BoundPanel& w = panel("w");
    Binding& b = engine.add(decl("b", "model:m.v", "widget:w.value"));
    m.set_field("v", 1.0);
    pump();
    ASSERT_DOUBLE_EQ(w.value().get(), 1.0);

    app.root_scope().teardown();
    EXPECT_FALSE(b.enabled());
    m.set_field("v", 99.0);
    pump();
    EXPECT_DOUBLE_EQ(w.value().get(), 1.0); // no delivery after teardown
    EXPECT_EQ(b.counters().updates, 1u);
}

// --- engine housekeeping ---

TEST_F(BindingFixture, AddressesEnumerationAndValidationOnlyPass) {
    scalar("m", 1.0);
    BoundPanel& w = panel("w");
    engine.add(decl("b2", "model:m", "widget:w.value"));
    (void)w;
    ObjectModel& cfg = object("cfg", json{{"host", "edge"}});
    (void)cfg;
    engine.add(decl("b1", "model:cfg.host", "widget:w.text"));

    EXPECT_EQ(engine.address_of("b1"), "avui://app/bind/binding/b1");
    EXPECT_TRUE(validate(engine.address_of("b2"))); // address codec
    EXPECT_EQ(engine.binding_ids(),
              (std::vector<std::string>{"b1", "b2"})); // sorted
    EXPECT_EQ(engine.size(), 2u);
    EXPECT_NE(engine.lookup("b1"), nullptr);
    EXPECT_EQ(engine.lookup("missing"), nullptr);

    // validate(): the full pre-instantiation pass (file-07 seam).
    EXPECT_NO_THROW(engine.validate(decl("b3", "model:m", "widget:w.value")));
    EXPECT_THROW(engine.validate(decl("b3", "model:nope", "widget:w.value")),
                 BindingError);
    EXPECT_THROW(engine.validate(decl("b1", "model:m", "widget:w.value")),
                 BindingError); // duplicate id
    EXPECT_THROW(engine.address_of("missing"), BindingError);

    ASSERT_TRUE(engine.remove("b1"));
    EXPECT_FALSE(engine.remove("b1"));
    EXPECT_EQ(engine.size(), 1u);
}

TEST_F(BindingFixture, ResolutionFailuresNameTheBinding) {
    scalar("m", 1.0);
    BoundPanel& w = panel("w");
    (void)w;
    EXPECT_THROW(engine.add(decl("b", "provider:ghost", "widget:w.value")),
                 BindingError);
    EXPECT_THROW(engine.add(decl("b", "model:m", "widget:w.missing")),
                 BindingError);
    // Providers are not writable binding targets.
    EXPECT_THROW(engine.add(decl("b", "model:m", "provider:ghost")),
                 BindingError);
    // Transform entries must be registered names or valid expressions.
    BindingDeclaration d = decl("b", "model:m", "widget:w.value");
    d.transform = {"import os"};
    EXPECT_THROW(engine.add(std::move(d)), BindingError);
    EXPECT_EQ(engine.size(), 0u);
}

// --- M3c integration: command provider → jsonl → binding merge ---

struct CommandBindingFixture : BindingFixture {
    std::shared_ptr<ThreadExecutor> exec = std::make_shared<ThreadExecutor>(4);

    bool wait_until(const std::function<bool()>& done,
                    std::chrono::milliseconds budget = 5s) {
        const auto deadline = std::chrono::steady_clock::now() + budget;
        while (std::chrono::steady_clock::now() < deadline) {
            pump();
            if (done()) {
                return true;
            }
            std::this_thread::sleep_for(2ms);
        }
        pump();
        return done();
    }
};

TEST_F(CommandBindingFixture, CommandJsonlBatchUpsertsIntoTableModel) {
    // The full pipeline under the VirtualClock: CommandProvider (injected
    // synchronous exec returning canned JSONL) → sanitize → jsonl parser →
    // envelope array → binding upsert merge → TableModel rows.
    TableModel& t = table("containers");
    CommandSpec spec;
    spec.argv = {"/fake/inventory"};
    spec.parser = ParserSpec{"jsonl", json::object(), std::nullopt};
    ExecFn fn = [](const ExecSpec&, std::shared_ptr<ProcessCancellation>,
                   const OutputChunkSink&) {
        ExecResult r;
        r.outcome = ExecOutcome::Exited;
        r.exit_code = 0;
        r.stdout_bytes =
            "{\"container\":\"web\",\"cpu_pct\":12.5}\n"
            "{\"container\":\"db\",\"cpu_pct\":40.0}\n";
        r.duration_ms = 3;
        return r;
    };
    ProviderConfig config = provider_config("inventory");
    config.interval_ms = std::nullopt; // one-shot
    manager.add(std::make_unique<CommandProvider>(std::move(config),
                                                  std::move(spec), exec, fn));

    BindingDeclaration d = decl("b", "provider:inventory", "model:containers");
    d.merge = MergePolicy::Upsert;
    Binding& b = engine.add(std::move(d));
    manager.start("inventory");
    ASSERT_TRUE(wait_until([&] { return t.row_count() == 2u; }));

    const BufferedRecord* web = t.find_by_key("web");
    ASSERT_NE(web, nullptr);
    EXPECT_DOUBLE_EQ(web->record.at("cpu_pct").get<double>(), 12.5);
    EXPECT_NE(t.find_by_key("db"), nullptr);
    EXPECT_EQ(b.counters().updates, 1u);
    EXPECT_EQ(b.counters().errors, 0u);
}

} // namespace
} // namespace avui::data::test
