// Golden display-list test harness (AVUI-REN-003/005, AVUI-BCK-008): runs a
// scripted scenario — mount paintables, feed scripted normalized events,
// advance the VirtualClock, commit frames — entirely headlessly, and
// captures the committed DisplayList JSON stream for comparison against
// golden files under tests/golden/display-lists/ (the shared corpus
// AVUI_UPDATE_GOLDEN=1.
//
// Test-only helper (not part of avui_core).
#pragma once

#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

namespace avui::golden {

// Minimal text paintable for scripted scenarios. Uses Painter::write_text
// (the M1c text engine, AVUI-TXT-001) — scenarios stick to ASCII labels.
class Label : public render::Paintable {
public:
    Label(std::string text, Point at = {0, 0}, Style style = {})
        : text_(std::move(text)), at_(at), style_(style) {}

    void set_text(std::string text) { text_ = std::move(text); }
    void set_cursor_request(Cursor cursor) { cursor_ = cursor; }
    void set_title_request(std::string title) { title_ = std::move(title); }

    Size measure(Size available) override {
        const auto w = static_cast<std::int32_t>(text_.size());
        return Size{w < available.width ? w : available.width, 1};
    }
    void arrange(Rect final_rect) override { rect_ = final_rect; }
    void paint(Painter& painter) const override {
        painter.write_text(at_, text_, style_);
    }
    std::optional<Cursor> cursor_request() const override { return cursor_; }
    std::optional<std::string> title_request() const override { return title_; }

private:
    std::string text_;
    Point at_;
    Style style_;
    Rect rect_;
    std::optional<Cursor> cursor_;
    std::optional<std::string> title_;
};

// One scripted end-to-end scenario driver. Owns the Application (sequence
// domain), a VirtualClock, the headless backend, and the frame pipeline.
class Harness {
public:
    explicit Harness(Size size = {80, 24})
        : backend_(backend::HeadlessBackend::Config{size}),
          app_("golden", clock_),
          pipeline_(backend_, clock_),
          emitter_([this] { return app_.next_sequence(); }, clock_,
                   "backend:headless") {
        backend_.initialize();
        pipeline_.set_sequence_source([this] { return app_.next_sequence(); });
        pipeline_.set_frame_observer([this](const DisplayList& dl) {
            frames_.push_back(dl.serialize());
        });
    }

    VirtualClock& clock() { return clock_; }
    backend::HeadlessBackend& backend() { return backend_; }
    render::FramePipeline& pipeline() { return pipeline_; }
    Application& app() { return app_; }
    const EventEmitter& emitter() const { return emitter_; }

    void mount(const std::string& id, std::unique_ptr<render::Paintable> node) {
        pipeline_.mount(id, std::move(node));
    }

    void advance_ms(std::int64_t delta) { clock_.advance_ms(delta); }

    // One pipeline pass; returns true when a frame was committed.
    bool render() {
        const auto m = pipeline_.render_frame();
        return m.has_value() && m->commit_succeeded;
    }

    // Deliver every scripted input event to `handler` (M1b: no router —
    // the scenario mutates paintables and invalidates directly; routing is
    // AVUI-EVT-006, M2).
    template <typename Fn>
    void pump_input(Fn&& handler) {
        while (auto event = backend_.poll_event()) {
            handler(*event);
        }
    }

    // The committed DisplayList JSON stream (one canonical JSON line per
    // frame, in commit order).
    const std::vector<std::string>& frames() const { return frames_; }

    // Compare the DisplayList stream against golden file <name>.jsonl (one
    // DisplayList per line). With AVUI_UPDATE_GOLDEN=1 the file is
    // (re)generated instead.
    void expect_golden(const std::string& name) const {
        std::string actual;
        for (const std::string& f : frames_) {
            actual += f;
            actual += '\n';
        }
        const std::string path = std::string(AVUI_GOLDEN_DIR) + "/" + name + ".jsonl";
        const char* update = std::getenv("AVUI_UPDATE_GOLDEN");
        if (update != nullptr && std::string(update) == "1") {
            std::ofstream out(path, std::ios::binary | std::ios::trunc);
            ASSERT_TRUE(out.good()) << "cannot write golden file " << path;
            out << actual;
            return;
        }
        std::ifstream in(path, std::ios::binary);
        ASSERT_TRUE(in.good()) << "missing golden file " << path
                               << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
        std::ostringstream expected;
        expected << in.rdbuf();
        EXPECT_EQ(actual, expected.str())
            << "DisplayList stream diverged from " << path
            << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
    }

private:
    VirtualClock clock_;
    backend::HeadlessBackend backend_;
    Application app_;
    render::FramePipeline pipeline_;
    EventEmitter emitter_;
    std::vector<std::string> frames_;
};

} // namespace avui::golden
