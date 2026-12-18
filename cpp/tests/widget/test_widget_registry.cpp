// Widget registry tests — AVUI-WID-002 (stable external names independent
// of class names), §6.5.1 registration metadata (factory, config schema,
// state version, capabilities, origin), duplicate rules with both-origins
// diagnostics, and the §6.5.2 `avui::registry::register_widget<T>` sketch
// shape.
// AVUI-ARCH-005: the pinned builtin set ships no VT-emulator widget.
#include <gtest/gtest.h>

#include <map>
#include <memory>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <avui/widget/registry.hpp>

#include <avui/core/persistence.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/tree_view.hpp>

#include "test_widgets.hpp"

namespace avui::widget::test {
namespace {

struct RegistryFixture : ::testing::Test {
    WidgetRegistry registry;
    std::vector<std::string> log;

    WidgetRegistration make_registration(std::string name,
                                         std::string origin = "core") {
        WidgetRegistration r;
        r.name = std::move(name);
        r.config_schema = "avui.widget/" + r.name + ".config/v1";
        r.state_version = 1;
        r.origin = std::move(origin);
        return r;
    }
};

class Sparkline final : public Widget {
  public:
    Sparkline() : Widget(make_config()) {}

  private:
    static WidgetConfig make_config() {
        WidgetConfig c;
        c.id = "sparkline-1";
        c.type_name = "Sparkline";
        c.style_role = "sparkline";
        return c;
    }
};

class ConfiguredProbe final : public Widget {
  public:
    explicit ConfiguredProbe(WidgetConfig config) : Widget(std::move(config)) {}
};

TEST_F(RegistryFixture, RegisterLookupAndCreate) {
    // The §6.5.2 C++17 registration sketch shape.
    WidgetRegistration r = make_registration("sparkline");
    r.capabilities = {{"unicode", "preferred"}, {"unicode_fallback", "ascii"}};
    const RegistrationResult result =
        registry::register_widget<Sparkline>(registry, std::move(r));
    ASSERT_TRUE(result.ok) << result.diagnostic;

    const WidgetRegistration* found = registry.lookup("sparkline");
    ASSERT_TRUE(found != nullptr);
    // Metadata round-trip.
    EXPECT_EQ(found->name, "sparkline");
    EXPECT_EQ(found->type_name, "Sparkline"); // derived spelling
    EXPECT_EQ(found->config_schema, "avui.widget/sparkline.config/v1");
    EXPECT_EQ(found->state_version, 1u);
    EXPECT_EQ(found->origin, "core");
    EXPECT_EQ(found->capabilities.at("unicode"), "preferred");
    EXPECT_EQ(found->capabilities.at("unicode_fallback"), "ascii");

    // The factory produces the widget; the registered type name is
    // independent of the config name (AVUI-WID-002).
    std::unique_ptr<Widget> w = registry.create("sparkline");
    ASSERT_TRUE(w != nullptr);
    EXPECT_EQ(w->type_name(), "Sparkline");
}

TEST_F(RegistryFixture, TypeSpellingDerivesFromConfigName) {
    EXPECT_EQ(registered_type_spelling("label"), "Label");
    EXPECT_EQ(registered_type_spelling("text-input"), "Text-input");
    EXPECT_TRUE(valid_widget_name("text-input"));
    EXPECT_TRUE(valid_widget_name("sparkline"));
    EXPECT_FALSE(valid_widget_name("Sparkline"));  // uppercase rejected
    EXPECT_FALSE(valid_widget_name("text_input")); // underscores rejected
    EXPECT_FALSE(valid_widget_name("-lead"));
    EXPECT_FALSE(valid_widget_name("trail-"));
    EXPECT_FALSE(valid_widget_name("double--hyphen"));
    EXPECT_FALSE(valid_widget_name(""));
}

TEST_F(RegistryFixture, DuplicateRegistrationFailsNamingBothOrigins) {
    // §6.5.1: duplicate registration fails unless an explicit override is
    // requested; the diagnostic identifies both origins.
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                       registry, make_registration("sparkline", "core"))
                       .ok);
    const RegistrationResult dup = registry::register_widget<Sparkline>(
        registry, make_registration("sparkline", "plugin:charts"));
    EXPECT_FALSE(dup.ok);
    EXPECT_NE(dup.diagnostic.find("core"), std::string::npos);
    EXPECT_NE(dup.diagnostic.find("plugin:charts"), std::string::npos);
    // The original registration survives the conflict.
    EXPECT_EQ(registry.lookup("sparkline")->origin, "core");
}

TEST_F(RegistryFixture, ExplicitOverrideReplacesAndNotesBothOrigins) {
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                       registry, make_registration("sparkline", "core"))
                       .ok);
    WidgetRegistration over = make_registration("sparkline", "plugin:charts");
    over.override_existing = true;
    over.state_version = 2;
    const RegistrationResult result =
        registry::register_widget<Sparkline>(registry, std::move(over));
    EXPECT_TRUE(result.ok);
    EXPECT_NE(result.diagnostic.find("core"), std::string::npos);
    EXPECT_NE(result.diagnostic.find("plugin:charts"), std::string::npos);
    EXPECT_EQ(registry.lookup("sparkline")->origin, "plugin:charts");
    EXPECT_EQ(registry.lookup("sparkline")->state_version, 2u);
}

TEST_F(RegistryFixture, FactoriesRetainTheirActiveCallbackAcrossOverride) {
    auto factory_lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> factory_weak = factory_lifetime;
    WidgetRegistration plain = make_registration("sparkline", "app:first");
    plain.factory = [this, held = factory_lifetime, &factory_weak] {
        WidgetRegistration replacement =
            make_registration("sparkline", "app:replacement");
        replacement.override_existing = true;
        replacement.factory = [] { return std::make_unique<Sparkline>(); };
        EXPECT_TRUE(registry.add(std::move(replacement)).ok);
        EXPECT_FALSE(factory_weak.expired());
        return std::make_unique<Sparkline>();
    };
    ASSERT_TRUE(registry.add(std::move(plain)).ok);
    factory_lifetime.reset();
    EXPECT_NE(registry.create("sparkline"), nullptr);
    EXPECT_TRUE(factory_weak.expired());

    auto configured_lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> configured_weak = configured_lifetime;
    WidgetRegistration configured =
        make_registration("configured-probe", "app:first");
    configured.configured_factory =
        [this, held = configured_lifetime,
         &configured_weak](WidgetConfig config) {
            WidgetRegistration replacement =
                make_registration("configured-probe", "app:replacement");
            replacement.override_existing = true;
            replacement.configured_factory = [](WidgetConfig value) {
                return std::make_unique<ConfiguredProbe>(std::move(value));
            };
            EXPECT_TRUE(registry.add(std::move(replacement)).ok);
            EXPECT_FALSE(configured_weak.expired());
            return std::make_unique<ConfiguredProbe>(std::move(config));
        };
    ASSERT_TRUE(registry.add(std::move(configured)).ok);
    configured_lifetime.reset();
    WidgetConfig configured_config;
    configured_config.id = "configured";
    EXPECT_NE(registry.create("configured-probe", std::move(configured_config)),
              nullptr);
    EXPECT_TRUE(configured_weak.expired());
}

TEST_F(RegistryFixture, UnregisteredNameIsAValidationCaseNotAnImport) {
    // AVUI-WID-002: unknown names never trigger module import — lookup
    // simply fails and create() yields nothing.
    EXPECT_EQ(registry.lookup("nope"), nullptr);
    EXPECT_EQ(registry.create("nope"), nullptr);
    EXPECT_FALSE(registry.is_registered("nope"));
}

TEST_F(RegistryFixture, RegistrationRequiresFactoryAndValidName) {
    WidgetRegistration no_factory = make_registration("sparkline");
    const RegistrationResult r1 = registry.add(std::move(no_factory));
    EXPECT_FALSE(r1.ok);
    EXPECT_NE(r1.diagnostic.find("factory"), std::string::npos);

    WidgetRegistration bad_name = make_registration("Bad Name");
    bad_name.factory = [] { return std::make_unique<Sparkline>(); };
    const RegistrationResult r2 = registry.add(std::move(bad_name));
    EXPECT_FALSE(r2.ok);
}

TEST_F(RegistryFixture, RegistrationRequiresCompleteBoundedMetadata) {
    const auto add = [this](WidgetRegistration registration) {
        registration.factory = [] { return std::make_unique<Sparkline>(); };
        return registry.add(std::move(registration));
    };

    WidgetRegistration missing_schema = make_registration("missing-schema");
    missing_schema.config_schema.clear();
    EXPECT_FALSE(add(std::move(missing_schema)).ok);

    WidgetRegistration missing_origin = make_registration("missing-origin");
    missing_origin.origin.clear();
    EXPECT_FALSE(add(std::move(missing_origin)).ok);

    WidgetRegistration bad_type = make_registration("bad-type");
    bad_type.type_name = "not-a-registered-type";
    EXPECT_FALSE(add(std::move(bad_type)).ok);

    WidgetRegistration bad_requirement = make_registration("bad-requirement");
    bad_requirement.capabilities = {{"unicode", "sometimes"}};
    EXPECT_FALSE(add(std::move(bad_requirement)).ok);

    WidgetRegistration orphan_fallback = make_registration("orphan-fallback");
    orphan_fallback.capabilities = {{"unicode_fallback", "ascii"}};
    EXPECT_FALSE(add(std::move(orphan_fallback)).ok);

    WidgetRegistration required_fallback =
        make_registration("required-fallback");
    required_fallback.capabilities = {{"unicode", "required"},
                                      {"unicode_fallback", "ascii"}};
    EXPECT_FALSE(add(std::move(required_fallback)).ok);

    WidgetRegistration bad_slot = make_registration("bad-slot");
    bad_slot.slots = {"bad slot"};
    EXPECT_FALSE(add(std::move(bad_slot)).ok);
}

TEST_F(RegistryFixture, RegisteredSchemaDocumentMustMatchItsIdentifier) {
    WidgetRegistration registration = make_registration("sparkline");
    registration.factory = [] { return std::make_unique<Sparkline>(); };
    registration.config_schema_document =
        {{"$id", "avui.widget/not-sparkline.config/v1"},
         {"type", "object"}};
    const RegistrationResult result = registry.add(std::move(registration));
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.diagnostic.find("$id"), std::string::npos);
}

TEST_F(RegistryFixture, BuiltinsCarryCompleteRegisteredConfigSchemas) {
    const RegistrationResult result =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(result.ok) << result.diagnostic;
    EXPECT_EQ(registry.size(), widgets::builtin_widget_names().size());
    for (const std::string& name : widgets::builtin_widget_names()) {
        const WidgetRegistration* registration = registry.lookup(name);
        ASSERT_NE(registration, nullptr) << name;
        ASSERT_TRUE(registration->config_schema_document.is_object()) << name;
        EXPECT_EQ(registration->config_schema_document.at("$id"),
                  registration->config_schema);
        EXPECT_EQ(registration->config_schema_document.at("properties")
                      .at("type")
                      .at("const"),
                  name);
        EXPECT_FALSE(registration->config_schema_document.at(
                         "additionalProperties"));
    }
}

TEST_F(RegistryFixture, NamesEnumerateDeterministically) {
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                       registry, make_registration("zeta"))
                       .ok);
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                       registry, make_registration("alpha"))
                       .ok);
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                       registry, make_registration("mid"))
                       .ok);
    EXPECT_EQ(registry.names(),
              (std::vector<std::string>{"alpha", "mid", "zeta"}));
    EXPECT_EQ(registry.size(), 3u);
}

TEST_F(RegistryFixture, ConfigAwareFactoryPreservesValidatedConfiguration) {
    WidgetRegistration registration = make_registration("configured-probe");
    registration.type_name = "ConfiguredProbe";
    ASSERT_TRUE(registry::register_widget<ConfiguredProbe>(
                    registry, std::move(registration))
                    .ok);

    WidgetConfig config;
    config.id = "from-loader";
    config.style_role = "probe";
    config.focusable = true;
    std::unique_ptr<Widget> widget =
        registry.create("configured-probe", std::move(config));

    ASSERT_NE(widget, nullptr);
    EXPECT_EQ(widget->id(), "from-loader");
    EXPECT_EQ(widget->type_name(), "ConfiguredProbe");
    EXPECT_TRUE(widget->focusable());
}

TEST_F(RegistryFixture, RegistersAndConstructsCompleteBuiltinSet) {
    const RegistrationResult result = widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(result.ok) << result.diagnostic;

    const std::vector<std::string> expected_names = {
        "agent-approval", "agent-composer", "agent-diff-view", "agent-graph", "agent-tool-inspector", "agent-transcript", "button",       "canvas",       "checkbox",
        "command-palette", "dialog",       "dock",            "flex",
        "frame",           "grid",         "label",           "list-view",
        "markdown-view",
        "menu",
        "notification-center", "overlay",  "progress-bar",    "radio-group",
        "scroll-view",     "select",       "split",           "stack",
        "status-bar",
        "table",           "tabs",         "text-area",       "text-input",
        "text-view",       "toggle",       "tree-view",
    };
    const std::map<std::string, std::string> expected_types = {
        {"agent-approval", "AgentApproval"},
        {"agent-composer", "AgentComposer"},
        {"agent-diff-view", "AgentDiffView"},
        {"agent-graph", "AgentGraph"},
        {"agent-tool-inspector", "AgentToolInspector"},
        {"agent-transcript", "AgentTranscript"},
        {"button", "Button"},          {"canvas", "Canvas"},
        {"checkbox", "Checkbox"},
        {"command-palette", "CommandPalette"},
        {"dialog", "Dialog"},
        {"dock", "Dock"},              {"flex", "Flex"},
        {"frame", "Frame"},
        {"grid", "Grid"},              {"label", "Label"},
        {"list-view", "ListView"},     {"overlay", "Overlay"},
        {"markdown-view", "MarkdownView"},
        {"menu", "Menu"},
        {"notification-center", "NotificationCenter"},
        {"progress-bar", "ProgressBar"},
        {"radio-group", "RadioGroup"}, {"scroll-view", "ScrollView"},
        {"select", "Select"},
        {"split", "SplitPane"},        {"stack", "Stack"},
        {"status-bar", "StatusBar"},
        {"table", "Table"},            {"tabs", "Tabs"},
        {"text-area", "TextArea"},     {"text-input", "TextInput"},
        {"text-view", "TextView"},     {"toggle", "Toggle"},
        {"tree-view", "TreeView"},
    };
    EXPECT_EQ(widgets::builtin_widget_names(), expected_names);
    EXPECT_EQ(registry.names(), expected_names);

    for (const std::string& name : expected_names) {
        const WidgetRegistration* registration = registry.lookup(name);
        ASSERT_NE(registration, nullptr) << name;
        EXPECT_EQ(registration->type_name, expected_types.at(name));
        EXPECT_EQ(registration->config_schema,
                  "avui.widget/" + name + ".config/v1");
        EXPECT_EQ(registration->state_version, 1u);
        EXPECT_EQ(registration->origin, "core");
        EXPECT_EQ(registration->child_container,
                  name == "dock" || name == "flex" || name == "frame" ||
                      name == "grid" || name == "overlay" ||
                      name == "scroll-view" || name == "split" ||
                      name == "stack" || name == "tabs");
        const std::set<std::string> focusable = {
            "agent-composer", "agent-diff-view", "agent-graph", "agent-tool-inspector", "agent-transcript", "button", "checkbox", "command-palette", "list-view",
            "markdown-view",
            "menu",       "radio-group", "select",          "table",
            "text-area",  "text-input",  "text-view",       "toggle",
            "tree-view",
        };
        EXPECT_EQ(registration->focusable, focusable.count(name) != 0);

        WidgetConfig config;
        config.id = "builtin-" + name;
        std::unique_ptr<Widget> widget =
            registry.create(name, std::move(config));
        ASSERT_NE(widget, nullptr) << name;
        EXPECT_EQ(widget->id(), "builtin-" + name);
        EXPECT_EQ(widget->type_name(), expected_types.at(name));

        std::unique_ptr<Widget> prototype = registry.create(name);
        ASSERT_NE(prototype, nullptr) << name;
        EXPECT_EQ(prototype->id(), name + "-prototype");
        EXPECT_EQ(prototype->type_name(), expected_types.at(name));
    }

    WidgetConfig list_config;
    list_config.id = "owned-list";
    auto list = registry.create("list-view", std::move(list_config));
    auto* list_view = dynamic_cast<widgets::ListView*>(list.get());
    ASSERT_NE(list_view, nullptr);
    EXPECT_TRUE(list_view->model().upsert({{"id", "one"}, {"text", "One"}}));
    EXPECT_EQ(list_view->model().size(), 1u);

    WidgetConfig table_config;
    table_config.id = "owned-table";
    auto table = registry.create("table", std::move(table_config));
    auto* table_view = dynamic_cast<widgets::Table*>(table.get());
    ASSERT_NE(table_view, nullptr);
    EXPECT_EQ(table_view->model()
                  .apply_merge(nlohmann::json::array({{{"id", "one"}}}),
                               data::MergePolicy::Replace)
                  .applied,
              1u);
    EXPECT_EQ(table_view->model().rows().size(), 1u);
}

TEST_F(RegistryFixture, BuiltinRegistrationPreflightsConflictsAtomically) {
    ASSERT_TRUE(registry::register_widget<Sparkline>(
                    registry, make_registration("label", "plugin:test"))
                    .ok);

    const RegistrationResult result = widgets::register_builtin_widgets(registry);
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.diagnostic.find("label"), std::string::npos);
    EXPECT_NE(result.diagnostic.find("plugin:test"), std::string::npos);
    EXPECT_EQ(registry.size(), 1u);
    EXPECT_EQ(registry.lookup("label")->origin, "plugin:test");
}

TEST(RegistryDefault, FreeFunctionSketchShapeWorks) {
    // The exact §6.5.2 sketch: avui::registry::register_widget<T>(reg).
    WidgetRegistration registration;
    registration.name = "sparkline-default-test";
    registration.config_schema = "avui.widget/sparkline.config/v1";
    registration.state_version = 1;
    registration.capabilities = {{"unicode", "preferred"},
                                 {"unicode_fallback", "ascii"}};
    registration.origin = "test";
    const RegistrationResult result =
        registry::register_widget<Sparkline>(std::move(registration));
    ASSERT_TRUE(result.ok) << result.diagnostic;
    EXPECT_TRUE(
        registry::default_widget_registry().is_registered(
            "sparkline-default-test"));
}

// Persisted-state registration metadata (AVUI-WID-033; ADR-0004 §4).
TEST_F(RegistryFixture, ChainMustBeAdjacentAndComplete) {
    WidgetRegistration valid = make_registration("sparkline-chain");
    valid.factory = [] { return std::make_unique<Sparkline>(); };
    valid.state_version = 2;
    valid.minimum_state_version = 0;
    valid.persisted_fields = {
        WidgetPersistedField{"last_value", "float", nlohmann::json(0.0),
                             Sensitivity::Public, WidgetStatePhase::Mounted}};
    valid.state_migrations = {
        {0, [](const nlohmann::json& state) {
             nlohmann::json migrated = nlohmann::json::object();
             for (const auto& [key, value] : state.items()) {
                 if (key != "window") {
                     migrated[key] = value;
                 }
             }
             return migrated;
         }},
        {1, [](const nlohmann::json& state) {
             nlohmann::json migrated = state;
             if (!migrated.contains("show_last")) {
                 migrated["show_last"] = true;
             }
             return migrated;
         }},
    };
    EXPECT_TRUE(registry.add(valid).ok);

    WidgetRegistration hole = valid;
    hole.state_migrations.erase(0);
    const RegistrationResult hole_result = registry.add(hole);
    EXPECT_FALSE(hole_result.ok);
    EXPECT_NE(hole_result.diagnostic.find("no step from version 0 to 1"),
              std::string::npos);

    WidgetRegistration missing_step = valid;
    missing_step.state_migrations.erase(1);
    const RegistrationResult missing_result = registry.add(missing_step);
    EXPECT_FALSE(missing_result.ok);
    EXPECT_NE(missing_result.diagnostic.find("no step from version 1 to 2"),
              std::string::npos);

    WidgetRegistration outside = valid;
    outside.state_migrations = {
        {2, [](const nlohmann::json& state) { return state; }}};
    const RegistrationResult outside_result = registry.add(outside);
    EXPECT_FALSE(outside_result.ok);
    EXPECT_NE(outside_result.diagnostic.find("outside the supported range"),
              std::string::npos);
}

TEST_F(RegistryFixture, StateVersionZeroForbidsStateMetadata) {
    WidgetRegistration inert = make_registration("sparkline-inert");
    inert.factory = [] { return std::make_unique<Sparkline>(); };
    inert.state_version = 0;
    inert.minimum_state_version = 0;
    EXPECT_TRUE(registry.add(inert).ok);

    WidgetRegistration with_state = inert;
    with_state.persisted_fields.push_back(WidgetPersistedField{
        "last_value", "float", nlohmann::json(0.0), Sensitivity::Public,
        WidgetStatePhase::Mounted});
    const RegistrationResult result = registry.add(with_state);
    EXPECT_FALSE(result.ok);
    EXPECT_NE(result.diagnostic.find("no persisted state"),
              std::string::npos);
}

// Persisted-state metadata is opt-in (ADR-0004 §3): a registration with
// neither declared fields nor migrations keeps its historical meaning and is
// not held to the widget-state chain contract.
TEST_F(RegistryFixture, RegistrationsWithoutStateMetadataAreNotHeldToTheChain) {
    WidgetRegistration inert = make_registration("sparkline-legacy");
    inert.factory = [] { return std::make_unique<Sparkline>(); };
    inert.state_version = 1;
    inert.minimum_state_version = 5;
    EXPECT_TRUE(registry.add(inert).ok);

    WidgetRegistration legacy_zero = make_registration("sparkline-legacy-zero");
    legacy_zero.factory = [] { return std::make_unique<Sparkline>(); };
    legacy_zero.state_version = 0;
    EXPECT_TRUE(registry.add(legacy_zero).ok);
}

TEST_F(RegistryFixture, PersistedFieldsRequireUniqueKeysAndValidDefaults) {
    WidgetRegistration base = make_registration("sparkline-fields");
    base.factory = [] { return std::make_unique<Sparkline>(); };
    base.state_version = 1;
    base.minimum_state_version = 0;
    base.state_migrations = {{0, [](const nlohmann::json& state) {
                                  return nlohmann::json(state);
                              }}};
    WidgetRegistration duplicate = base;
    duplicate.persisted_fields = {
        WidgetPersistedField{"last_value", "float", nlohmann::json(0.0),
                             Sensitivity::Public, WidgetStatePhase::Mounted},
        WidgetPersistedField{"last_value", "float", nlohmann::json(0.0),
                             Sensitivity::Public, WidgetStatePhase::Mounted}};
    EXPECT_FALSE(registry.add(duplicate).ok);

    WidgetRegistration invalid_default = base;
    invalid_default.persisted_fields = {
        WidgetPersistedField{"last_value", "float", nlohmann::json("bad"),
                             Sensitivity::Public, WidgetStatePhase::Mounted}};
    EXPECT_FALSE(registry.add(invalid_default).ok);

    WidgetRegistration valid = base;
    valid.persisted_fields = {
        WidgetPersistedField{"last_value", "float", nlohmann::json(0.0),
                             Sensitivity::Public, WidgetStatePhase::Mounted}};
    EXPECT_TRUE(registry.add(valid).ok);
}

TEST_F(RegistryFixture, ExposesTypeNameLookup) {
    WidgetRegistration valid = make_registration("sparkline-lookup");
    valid.factory = [] { return std::make_unique<Sparkline>(); };
    const RegistrationResult result = registry.add(valid);
    ASSERT_TRUE(result.ok) << result.diagnostic;
    EXPECT_NE(registry.lookup_by_type_name("Sparkline-lookup"), nullptr);
    EXPECT_EQ(registry.lookup_by_type_name("Missing"), nullptr);
}

} // namespace
} // namespace avui::widget::test
