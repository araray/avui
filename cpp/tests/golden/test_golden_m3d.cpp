// Golden E2E (M3d): a provider feeding a widget through a real Schema 7.2
// Binding — engine resolution, the lane-2 delivery pump, a transform chain
// (`percent`), and the Table 7.20 freshness path with a binding-level
// stale_after override (AVUI-DAT-032/038/039). The golden DisplayList
// stream pins `loading…` → bound content → `(stale)` across the crossing,
// all on the VirtualClock.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>

#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>

#include "../widget/test_widgets.hpp"
#include "../test_async.hpp"
#include "golden_harness.hpp"

namespace avui::golden {
namespace {

using avui::data::BindingContext;
using avui::data::BindingDeclaration;
using avui::data::BindingEngine;
using avui::data::CallableProvider;
using avui::data::PollResult;
using avui::data::ProviderConfig;
using avui::data::ProviderManager;
using avui::data::TransformRegistry;
using avui::data::WidgetBindingRegistry;
using avui::data::json_to_string;
using avui::data::make_property_adapter;
using nlohmann::json;

// A data label whose content is a bindable reactive text property.
class BoundLabel final : public DataWidget {
  public:
    BoundLabel(std::string id, WidgetBindingRegistry& registry)
        : DataWidget(make_config(id)),
          id_copy_(std::move(id)),
          text_(&properties(), "text", text_decl()) {
        registry.register_widget(id_copy_, this);
        registry.expose(id_copy_, "text",
                        make_property_adapter<std::string>(
                            text_, "string", json_to_string,
                            [](const std::string& s) { return json(s); }));
    }

    Size on_measure(layout::LayoutContext&, Size available) override {
        const auto w =
            static_cast<std::int32_t>(text_.get().size()); // ASCII content
        return Size{std::min(w, available.width), 1};
    }

  protected:
    void paint_content(Painter& painter) const override {
        painter.write_text(content_rect().origin, text_.get(),
                           resolved_style());
    }

  private:
    static WidgetConfig make_config(const std::string& id) {
        WidgetConfig c;
        c.id = id;
        c.type_name = "Label";
        c.style_role = "label";
        return c;
    }
    static PropertyDeclaration<std::string> text_decl() {
        PropertyDeclaration<std::string> d;
        d.initial = "";
        d.invalidation = InvalidationClass::Paint;
        return d;
    }
    std::string id_copy_;
    Property<std::string> text_;
};

backend::CapabilityProfile m3d_caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::TrueColor;
    p.unicode.utf8 = true;
    return p;
}

TEST(GoldenM3d, BindingDeliveryAndFreshnessCrossing) {
    Harness h({40, 4});

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m3d-golden";
    theme.version = "1.0.0";
    theme.defaults.fg = style::ColorRef{Color::rgb(1, 2, 3), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("Label");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3d_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    tree_config.queue = &h.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &h.pipeline();
    tree_config.emitter = &h.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    // The M3d stack: provider manager + widget registry + transform
    // registry + binding engine, all over the harness's VirtualClock app.
    ProviderManager manager{h.app()};
    WidgetBindingRegistry widget_registry;
    std::shared_ptr<TransformRegistry> transforms =
        TransformRegistry::with_builtins();
    BindingEngine engine{h.app(),
                         BindingContext{&manager, nullptr, &widget_registry},
                         transforms};

    auto root = std::make_unique<widget::test::TestStack>("root");
    auto label_holder =
        std::make_unique<BoundLabel>("status", widget_registry);
    root->add_child(std::move(label_holder));

    ProviderConfig config;
    config.id = "cpu";
    config.interval_ms = 60000;
    config.jitter = 0.0;
    config.stale_after_ms = 10000; // the provider's own window…
    manager.add(std::make_unique<CallableProvider>(
        std::move(config),
        [] { return PollResult::good(json{{"value", {{"percent", 63}}}}); }));

    // …overridden by the binding-level stale_after (AVUI-DAT-039).
    BindingDeclaration d;
    d.id = "status-text";
    d.source = "provider:cpu.value.percent";
    d.target = "widget:status.text";
    d.transform = {"percent"}; // 63 → "63%"
    d.stale_after = 2.0;       // seconds (Schema 7.2)
    engine.add(std::move(d));  // ctor projects the no-sample-yet row

    Widget& root_ref = tree.mount_root(std::move(root));
    h.pipeline().set_style_engine(&styles);
    h.pipeline().set_layout_root(&root_ref, &layout);
    h.app().drain(64); // mount/show hooks

    // Frame 1: no sample yet — the exact `loading…` placeholder.
    ASSERT_TRUE(h.render());
    tree.note_frame_committed();
    h.app().drain(64);

    // Frame 2: the first good sample flows through the binding (lane-2
    // pump → percent transform → property assignment → paint invalidation).
    manager.start("cpu");
    h.advance_ms(40); // the pipeline rate-caps back-to-back frames
    ASSERT_TRUE(test_support::wait_until(
        h.app(), [&] { return manager.lookup("cpu")->has_good_sample(); }));
    h.app().drain(4096);
    ASSERT_TRUE(h.render());
    tree.note_frame_committed();

    // Frame 3: the binding-level 2s window crosses while the provider's own
    // 10s window keeps it READY — the `(stale)` marker, scheduler-driven.
    // Last-good is t=40, so the binding timer fires at t=2040.
    h.advance_ms(2001);
    h.app().drain(64);
    ASSERT_TRUE(h.render());

    h.expect_golden("m3d_binding_freshness");
}

} // namespace
} // namespace avui::golden
