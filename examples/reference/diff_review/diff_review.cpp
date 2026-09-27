// Diff review — B07-R3 reference application, C++ realization
// (Table 16.14 row 13).
//
// Scenario families (Table 16.6, cited by Table 16.14): AC-AGENT (the
// diff/patch viewer of file 09 §10.3.3 — AC-12 fixtures) and AC-INPUT
// (keyboard-complete review actions — AC-05 fixtures). Mirrors
// diff_review.py against the installed AVUI C++ package: a bounded
// AgentDiffModel loaded from a unified diff, inline and side-by-side
// projections with syntax-agnostic line classes and intra-line changed
// spans, hunk-index navigation with honest "hunk N/M" position,
// synchronized scrolling, and diff.apply/diff.reject routed through a
// host DiffReviewActionService (the approval seam; the full overlay
// lifecycle is exercised by the approval-flow twin).
//
// States exercised: empty, inline, side-by-side with synchronized
// scroll, changed spans, decided apply/reject through the action
// service, truncated oversize (dropped hunks counted, apply refused),
// and the export round trip. Deterministic: virtual clock, no
// filesystem writes, no terminal acquisition. Prints phase frames
// then one canonical JSON summary. Exit codes: 0 success, 1 failure.
//
// Build against the AVUI C++ package (see this directory's
// CMakeLists.txt):
//   cmake -S examples/reference/diff_review -B build-diff-review \
//         -DCMAKE_BUILD_TYPE=Debug -DCMAKE_PREFIX_PATH=<avui-install>
//   cmake --build build-diff-review -j4
//   ./build-diff-review/diff_review

#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/commands/keymap.hpp>
#include <avui/core/error.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/input/keys.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>

namespace {

constexpr const char* kAppId = "diff-review-cpp";
constexpr const char* kAddressPrefix =
    "avui://app/diff-review-cpp/view/main/widget/";
const avui::Size kViewport{110, 30};

const char* kReviewDiff =
    "--- a/src/router.py\n"
    "+++ b/src/router.py\n"
    "@@ -10,7 +10,7 @@ class Router:\n"
    "     def dispatch(self, request):\n"
    "         handler = self.routes.get(request.path)\n"
    "         if handler is None:\n"
    "-            return NotFound(request.path)\n"
    "+            return NotFound(request.path, hint=self.suggest(request))\n"
    "         return handler(request)\n"
    "--- a/src/cache.py\n"
    "+++ b/src/cache.py\n"
    "@@ -40,6 +40,8 @@ class Cache:\n"
    "     def get(self, key):\n"
    "         entry = self.entries.get(key)\n"
    "         if entry is None:\n"
    "+            self.misses += 1\n"
    "+            self.record_miss(key)\n"
    "             return None\n"
    "         return entry.value\n"
    "@@ -80,4 +82,4 @@ class Cache:\n"
    "     def stats(self):\n"
    "         return {\n"
    "-            'hits': self.hits,\n"
    "+            'hits': self.hits, 'misses': self.misses,\n"
    "         }\n";

std::string oversize_diff() {
    std::string source;
    for (int i = 0; i < 6; ++i) {
        source += "--- a/f" + std::to_string(i) + ".txt\n";
        source += "+++ b/f" + std::to_string(i) + ".txt\n";
        source += "@@ -1,2 +1,2 @@\n";
        source += "-old " + std::to_string(i) + "\n";
        source += "+new " + std::to_string(i) + "\n";
    }
    return source;
}

avui::WidgetConfig config(std::string id, bool focusable = false) {
    avui::WidgetConfig value;
    value.id = std::move(id);
    value.focusable = focusable;
    return value;
}

// Host approval route: apply/reject decisions are recorded here. The
// full overlay lifecycle (request → present → decide) is exercised by
// the approval-flow C++ twin; this seam is what the viewer routes
// through, so no mutation path exists outside it.
class ReviewActions final : public avui::widgets::DiffReviewActionService {
  public:
    bool can_apply(const avui::widgets::DiffReviewRequest& request,
                   const avui::commands::CommandContext&) const override {
        return !request.preview.empty();
    }

    bool can_reject(const avui::widgets::DiffReviewRequest& request,
                    const avui::commands::CommandContext&) const override {
        return !request.preview.empty();
    }

    avui::commands::CommandResult request_apply_approval(
        const avui::widgets::DiffReviewRequest& request,
        const avui::commands::CommandContext&) override {
        nlohmann::json decision = {{"action", "apply"},
                                   {"verdict", "allow"},
                                   {"hunks", request.hunk_count}};
        decisions.push_back(decision);
        return avui::commands::CommandResult::completed(decision);
    }

    avui::commands::CommandResult request_reject_approval(
        const avui::widgets::DiffReviewRequest& request,
        const avui::commands::CommandContext&) override {
        nlohmann::json decision = {{"action", "reject"},
                                   {"verdict", "deny"},
                                   {"hunks", request.hunk_count}};
        decisions.push_back(decision);
        return avui::commands::CommandResult::completed(decision);
    }

    std::vector<nlohmann::json> decisions;
};

class Reviewer {
  public:
    Reviewer()
        : application_(kAppId, clock_),
          emitter_([this] { return application_.next_sequence(); }, clock_,
                   kAppId),
          commands_(emitter_), focus_(emitter_), router_(emitter_, commands_) {
        router_.set_focus_manager(&focus_);
        router_.set_view_id_provider([] { return std::string("review"); });

        avui::widgets::AgentDiffViewConfig model_config;
        model_config.max_hunks = 4;
        model_config.context_lines = 2;
        model_config.projection_hunks = 2;
        model_config.max_projection_lines = 64;
        model_ = std::make_unique<avui::widgets::AgentDiffModel>(
            model_config);

        auto root = std::make_unique<avui::widgets::Stack>(config("root"));
        root_ = root.get();

        auto status = std::make_unique<avui::widgets::Label>(config("status"));
        status->set_text("no diff loaded");
        status_ = status.get();
        root->add_child(std::move(status));
        root->add_child(make_label(
            "heading",
            "Diff review (]/[ hunks · m mode · a apply · r reject)"));

        auto view = std::make_unique<avui::widgets::AgentDiffView>(
            config("diff", true), *model_);
        view_ = view.get();
        root->add_child(std::move(view));
        root->set_tracks({avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::fill()});

        avui::WidgetTree::Config tree_config;
        tree_config.queue = &application_.queue();
        tree_config.scheduler = &application_.scheduler();
        tree_config.commands = &commands_;
        tree_config.router = &router_;
        tree_config.focus = &focus_;
        tree_config.address_prefix = kAddressPrefix;
        tree_config.diff_review_actions = actions_.get();
        tree_ = std::make_unique<avui::WidgetTree>(std::move(tree_config));
        tree_->mount_root(std::move(root));
        drain();
        avui::focus::ScopeConfig scope;
        scope.id = "review";
        scope.root = root_;
        scope.default_target = view_;
        focus_.push_scope(std::move(scope), "startup-view");
        focus_.request_focus(*view_, "startup");
        drain();
    }

    void drain() {
        for (int pass = 0; pass < 6; ++pass) {
            application_.drain(8192);
        }
    }

    avui::commands::CommandResult command(const std::string& name,
                                          nlohmann::json args = nullptr) {
        avui::commands::CommandContext context;
        context.target = view_;
        context.view_id = "review";
        context.scope_id = "review";
        if (args.is_null()) {
            args = nlohmann::json::object();
        }
        return commands_.invoke(name, std::move(args), context);
    }

    void refresh() {
        if (model_->retained_hunks() == 0) {
            status_->set_text("no diff loaded");
            return;
        }
        std::string flags;
        if (model_->truncated()) {
            flags += " · TRUNCATED (dropped hunks=" +
                     std::to_string(model_->dropped_hunks()) + ")";
        }
        status_->set_text("hunk " +
                          std::to_string(view_->current_hunk_index() + 1) +
                          "/" + std::to_string(model_->total_hunks()) +
                          " · mode=" + avui::widgets::to_string(view_->mode()) + flags);
    }

    std::vector<std::string> render(avui::Size viewport) {
        if (viewport.width < avui::layout::kDefaultMinSize.width ||
            viewport.height < avui::layout::kDefaultMinSize.height) {
            const std::string message(avui::layout::kTooSmallMessage);
            const auto padding =
                (viewport.width -
                 static_cast<std::int32_t>(message.size())) /
                2;
            return {std::string(padding > 0 ? padding : 0, ' ') + message};
        }
        for (const auto& root : tree_->roots()) {
            root->measure(viewport);
            root->arrange(avui::Rect{avui::Point{0, 0}, viewport});
        }
        avui::Canvas canvas(viewport);
        avui::Painter painter(canvas, avui::Rect{avui::Point{0, 0}, viewport});
        for (const auto& root : tree_->roots()) {
            root->paint(painter);
        }
        std::vector<std::string> rows;
        for (std::int32_t y = 0; y < viewport.height; ++y) {
            std::string row;
            for (std::int32_t x = 0; x < viewport.width; ++x) {
                row += canvas.cell(avui::Point{x, y}).grapheme;
            }
            const std::size_t last = row.find_last_not_of(' ');
            if (last == std::string::npos) {
                continue;
            }
            rows.push_back(row.substr(0, last + 1));
        }
        return rows;
    }

    nlohmann::json run_scenario() {
        std::vector<std::pair<std::string, std::vector<std::string>>>
            frame_order;
        nlohmann::json frames = nlohmann::json::object();
        auto capture = [&](const std::string& name,
                           std::vector<std::string> rows) {
            frame_order.emplace_back(name, rows);
            frames[name] = rows;
        };

        capture("empty", render(kViewport));

        std::string error;
        model_->load_unified(kReviewDiff, "review-1", "trace-review-1", &error);
        drain();
        refresh();
        capture("inline", render(kViewport));
        const auto review_total = model_->total_hunks();

        std::size_t changed_spans = 0;
        for (const auto& hunk : model_->hunks()) {
            for (const auto& line : hunk.lines) {
                if (line.changed_span.has_value()) {
                    ++changed_spans;
                }
            }
        }

        command("diff.mode.toggle");
        drain();
        refresh();
        capture("side-by-side", render(kViewport));
        const bool side_mode =
            view_->mode() == avui::widgets::DiffViewMode::SideBySide;
        const std::string old_text = view_->old_view().export_text();
        const std::string new_text = view_->new_view().export_text();
        command("diff.scroll.line", {{"delta", 3}});
        drain();
        const bool scroll_synchronized =
            view_->old_view().scroll_line_id() ==
            view_->new_view().scroll_line_id();
        command("diff.scroll.page", {{"pages", -1}});
        drain();

        command("diff.hunk.next");
        drain();
        const bool nav_second = view_->current_hunk_index() == 1;
        command("diff.hunk.next");
        drain();
        const bool nav_third = view_->current_hunk_index() == 2;
        const bool clamped =
            command("diff.hunk.next").status !=
            avui::commands::CommandStatus::Completed;
        command("diff.hunk.previous");
        drain();
        const auto nav_back_index = view_->current_hunk_index();
        capture("hunk-3", render(kViewport));

        const auto applied = command("diff.apply");
        drain();
        refresh();
        const auto rejected = command("diff.reject");
        drain();
        refresh();

        model_->load_unified("", "empty", "trace-empty", &error);
        drain();
        refresh();
        capture("empty-diff", render(kViewport));
        const bool empty_apply_refused =
            command("diff.apply").status !=
            avui::commands::CommandStatus::Completed;

        model_->load_unified(oversize_diff(), "oversize", "trace-oversize",
                             &error);
        drain();
        refresh();
        capture("oversize", render(kViewport));
        const auto oversize_dropped = model_->dropped_hunks();
        const bool oversize_truncated = model_->truncated();
        const bool oversize_apply_refused =
            command("diff.apply").status !=
            avui::commands::CommandStatus::Completed;

        avui::widgets::AgentDiffModel round_trip;
        round_trip.load_unified(model_->export_unified(), "round-trip",
                                "trace-round-trip", &error);

        const avui::Size tiny{12, 4};
        capture("too-small", render(tiny));

        for (const auto& [name, rows] : frame_order) {
            std::printf("--- %s ---\n", name.c_str());
            for (const std::string& row : rows) {
                std::printf("%s\n", row.c_str());
            }
        }

        nlohmann::json summary = nlohmann::json::object();
        summary["application"] = kAppId;
        summary["apply_routed"] =
            applied.status == avui::commands::CommandStatus::Completed;
        summary["changed_span_count"] = changed_spans;
        summary["decisions"] = actions_->decisions;
        summary["empty_apply_refused"] = empty_apply_refused;
        summary["export_round_trip_hunks"] = round_trip.total_hunks();
        summary["hunk_count"] = review_total;
        summary["nav_back"] = nav_back_index == 1;
        summary["nav_clamped_at_end"] = clamped;
        summary["nav_second"] = nav_second;
        summary["nav_third"] = nav_third;
        summary["oversize_apply_refused"] = oversize_apply_refused;
        summary["oversize_dropped_hunks"] = oversize_dropped;
        summary["oversize_truncated"] = oversize_truncated;
        summary["reject_routed"] =
            rejected.status == avui::commands::CommandStatus::Completed;
        summary["scroll_synchronized"] = scroll_synchronized;
        summary["side_added_visible"] =
            new_text.find("hint=self.suggest(request))") != std::string::npos;
        summary["side_mode"] = side_mode;
        summary["side_removed_visible"] =
            old_text.find("NotFound(request.path)") != std::string::npos;
        summary["too_small"] = frames["too-small"].size() == 1 &&
                               frames["too-small"][0].get<std::string>()
                                       .find("terminal too small") !=
                                   std::string::npos;
        summary["frames"] = frames;
        return summary;
    }

    void close() {
        while (focus_.scope_depth() > 0) {
            focus_.pop_scope("review close");
        }
        tree_->shutdown_unmount_all();
        tree_.reset();
    }

  private:
    std::unique_ptr<avui::widgets::Label> make_label(
        const std::string& id, const std::string& text) {
        auto label = std::make_unique<avui::widgets::Label>(config(id));
        label->set_text(text);
        return label;
    }

    avui::VirtualClock clock_;
    avui::Application application_;
    avui::EventEmitter emitter_;
    avui::commands::CommandRegistry commands_;
    avui::focus::FocusManager focus_;
    avui::events::Router router_;
    std::unique_ptr<ReviewActions> actions_ = std::make_unique<ReviewActions>();
    std::unique_ptr<avui::widgets::AgentDiffModel> model_;
    avui::widgets::Stack* root_ = nullptr;
    avui::widgets::Label* status_ = nullptr;
    avui::widgets::AgentDiffView* view_ = nullptr;
    std::unique_ptr<avui::WidgetTree> tree_;
};

} // namespace

int main() {
    nlohmann::json summary;
    {
        Reviewer reviewer;
        try {
            summary = reviewer.run_scenario();
        } catch (const avui::Error& error) {
            std::fprintf(stderr, "diff review scenario failed: %s\n",
                         error.code().c_str());
            reviewer.close();
            return 1;
        }
        reviewer.close();
    }
    std::printf("--- summary ---\n%s\n",
                summary.dump(2, ' ', false,
                             nlohmann::json::error_handler_t::replace)
                    .c_str());
    const std::vector<std::pair<std::string, nlohmann::json>> checks = {
        {"hunk_count", summary["hunk_count"] == 3},
        {"changed_span_count",
         summary["changed_span_count"].get<std::size_t>() >= 2},
        {"side_mode", summary["side_mode"]},
        {"side_removed_visible", summary["side_removed_visible"]},
        {"side_added_visible", summary["side_added_visible"]},
        {"scroll_synchronized", summary["scroll_synchronized"]},
        {"nav_second", summary["nav_second"]},
        {"nav_third", summary["nav_third"]},
        {"nav_clamped_at_end", summary["nav_clamped_at_end"]},
        {"nav_back", summary["nav_back"]},
        {"apply_routed", summary["apply_routed"]},
        {"reject_routed", summary["reject_routed"]},
        {"decisions_recorded", summary["decisions"].size() == 2},
        {"empty_apply_refused", summary["empty_apply_refused"]},
        {"oversize_dropped_hunks", summary["oversize_dropped_hunks"] == 2},
        {"oversize_truncated", summary["oversize_truncated"]},
        {"oversize_apply_refused", summary["oversize_apply_refused"]},
        {"export_round_trip_hunks",
         summary["export_round_trip_hunks"] == 4},
        {"too_small", summary["too_small"]},
    };
    for (const auto& [name, ok] : checks) {
        if (!ok.get<bool>()) {
            std::fprintf(stderr, "diff review outcome failed: %s\n",
                         name.c_str());
            return 1;
        }
    }
    return 0;
}
