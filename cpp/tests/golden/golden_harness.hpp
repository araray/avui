// Golden display-list test harness (AVUI-REN-003/005, AVUI-BCK-008): runs a
// scripted scenario — mount paintables, feed scripted normalized events,
// advance the VirtualClock, commit frames — entirely headlessly, and
// captures the committed DisplayList JSON stream for comparison against the
// shared golden corpus under tests/golden/display-lists/ through the
// versioned manifest (AVUI-TEST-046/047).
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

#include "golden_manifest.hpp"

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

    // Compare the DisplayList stream against golden <name>.jsonl through the
    // shared versioned manifest (AVUI-TEST-046): digest-gated compare under
    // the manifest's closed normalization; a bare-run failure emits the
    // canonical first-difference artifact beside the golden (AVUI-TEST-047).
    // With AVUI_TEST_GOLDEN_UPDATE=1 — or the deprecated
    // AVUI_UPDATE_GOLDEN=1 alias, kept one release — the golden regenerates
    // through the explicit update flow: content snapshot, digest refresh, and
    // the update-diff review artifact.
    void expect_golden(const std::string& name) const {
        std::string actual;
        for (const std::string& f : frames_) {
            actual += f;
            actual += '\n';
        }
        std::optional<manifest::GoldenManifest> golden_manifest;
        try {
            golden_manifest = manifest::GoldenManifest::load_default();
        } catch (const manifest::GoldenManifestError& error) {
            ADD_FAILURE() << error.what();
        }
        ASSERT_TRUE(golden_manifest.has_value())
            << "cannot load the golden manifest ("
            << manifest::update_remediation() << ")";
        const manifest::GoldenEntry* entry = golden_manifest->entry(name);
        ASSERT_NE(entry, nullptr)
            << "golden '" << name << "' is not declared in "
            << golden_manifest->manifest_path().string() << "; "
            << manifest::update_remediation();
        const std::filesystem::path target =
            golden_manifest->corpus_dir() / entry->file;
        ASSERT_TRUE(std::filesystem::is_regular_file(target))
            << "missing golden file " << target.string() << " ("
            << manifest::update_remediation() << ")";
        ASSERT_EQ(manifest::sha256_file_digest(target), entry->digest)
            << "golden file " << target.string()
            << " digest drifted from the manifest ("
            << manifest::update_remediation() << ")";
        const std::string expected = manifest::read_text_file(target);
        const manifest::UpdateMode mode = manifest::update_requested();
        if (mode != manifest::UpdateMode::kNone) {
            manifest::update_golden_file(
                *golden_manifest,
                name,
                actual,
                manifest::artifact_dir(*golden_manifest),
                mode);
            return;
        }
        const auto difference = manifest::find_first_difference(
            expected,
            actual,
            golden_manifest->suppressed());
        if (!difference.has_value()) {
            return;
        }
        const std::filesystem::path artifact = manifest::write_artifact(
            manifest::artifact_dir(*golden_manifest),
            name + ".first-difference.json",
            difference->document(name),
            golden_manifest->max_artifact_files());
        std::ostringstream evidence;
        evidence << "DisplayList stream diverged from " << target.string()
                 << " at frame " << difference->frame_index
                 << ", path " << difference->path;
        if (difference->has_cell) {
            evidence << ", cell (" << difference->cell_x << ","
                     << difference->cell_y << ")";
        }
        evidence << "; expected/actual runs are recorded in the "
                    "first-difference artifact "
                 << artifact.string() << "; "
                 << manifest::update_remediation();
        FAIL() << evidence.str();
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
