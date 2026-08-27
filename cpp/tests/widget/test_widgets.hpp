// Shared real-Widget fixtures for the M3a widget tests: a text label, a
// vertical stack container (M2c StackLayout policy), a data widget with the
// Table 6.4 presentation machine, and a hook-order recorder (Table 6.1).
#pragma once

#include <algorithm>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/layout/containers.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widget::test {

// Hook-order recorder (Table 6.1): each hook appends its name.
class RecordingWidget : public Widget {
  public:
    RecordingWidget(std::string id, std::vector<std::string>& log,
                    std::string type_name = "Label", bool focusable = false)
        : Widget(make_config(std::move(id), std::move(type_name), focusable)),
          log_(&log) {}

    void on_create() override { log_->push_back("create:" + std::string(id())); }
    void on_mount() override { log_->push_back("mount:" + std::string(id())); }
    void on_ready() override { log_->push_back("ready:" + std::string(id())); }
    void on_show() override { log_->push_back("show:" + std::string(id())); }
    void on_hide() override { log_->push_back("hide:" + std::string(id())); }
    void on_suspend() override { log_->push_back("suspend:" + std::string(id())); }
    void on_resume() override { log_->push_back("resume:" + std::string(id())); }
    void on_unmount() override { log_->push_back("unmount:" + std::string(id())); }
    void on_dispose() override { log_->push_back("dispose:" + std::string(id())); }

  protected:
    static WidgetConfig make_config(std::string id, std::string type_name,
                                    bool focusable = false,
                                    std::string style_role = "") {
        WidgetConfig c;
        c.id = std::move(id);
        c.type_name = std::move(type_name);
        c.style_role = std::move(style_role);
        c.focusable = focusable;
        return c;
    }

  private:
    std::vector<std::string>* log_;
};

// Text label with a reactive text property (AVUI-STA-003): assignment marks
// PAINT invalidation through the tree and never draws.
class TestLabel final : public RecordingWidget {
  public:
    TestLabel(std::string id, std::string text, std::vector<std::string>& log,
              bool focusable = false)
        : RecordingWidget(std::move(id), log, "Label", focusable),
          text_(&properties(), "text", make_text_decl(std::move(text))) {}

    Property<std::string>& text() { return text_; }

    Size on_measure(layout::LayoutContext&, Size available) override {
        const auto w =
            static_cast<std::int32_t>(text_.get().size()); // ASCII tests
        return Size{std::min(w, available.width), 1};
    }
    void on_paint(Painter& painter) const override {
        painter.write_text(content_rect().origin, text_.get(),
                           resolved_style());
    }

  private:
    static PropertyDeclaration<std::string> make_text_decl(std::string initial) {
        PropertyDeclaration<std::string> d;
        d.initial = std::move(initial);
        d.invalidation = InvalidationClass::Paint;
        return d;
    }
    Property<std::string> text_;
};

// Vertical stack container delegating to the M2c StackLayout policy.
class TestStack final : public Widget {
  public:
    explicit TestStack(std::string id) : Widget(make_config(std::move(id))) {}

    Size on_measure(layout::LayoutContext& ctx, Size available) override {
        return stack_.measure(ctx, *this, available);
    }
    void on_arrange(layout::LayoutContext& ctx, Rect) override {
        // The policy arranges within the frame (it applies the box model).
        stack_.arrange(ctx, *this, arranged_rect());
    }

  private:
    static WidgetConfig make_config(std::string id) {
        WidgetConfig c;
        c.id = std::move(id);
        c.type_name = "View";
        c.style_role = "view";
        return c;
    }
    layout::StackLayout stack_{};
};

// Data widget with scripted rows (Table 6.4 placeholder tests).
class TestData final : public DataWidget {
  public:
    TestData(std::string id, std::string rows, bool focusable = false)
        : DataWidget(make_config(std::move(id), focusable)),
          rows_(std::move(rows)) {}

    Size on_measure(layout::LayoutContext&, Size available) override {
        const auto w = static_cast<std::int32_t>(rows_.size());
        return Size{std::min(w, available.width), 1};
    }

  protected:
    void paint_content(Painter& painter) const override {
        painter.write_text(content_rect().origin, rows_, resolved_style());
    }

  private:
    static WidgetConfig make_config(std::string id, bool focusable) {
        WidgetConfig c;
        c.id = std::move(id);
        c.type_name = "ListView";
        c.style_role = "list";
        c.focusable = focusable;
        return c;
    }
    std::string rows_;
};

} // namespace avui::widget::test
