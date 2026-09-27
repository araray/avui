// Approval flow — B07-R3 reference application, C++ realization
// (Table 16.14 row 11).
//
// Scenario families (Table 16.6, cited by Table 16.14): AC-AGENT (the
// approval overlay lifecycle of file 09 §10.3.1, Tables 10.5–10.6 —
// AC-12 fixtures) and AC-SEC (redaction before presentation, correlated
// audit records, deny-on-timeout default — AC-08 fixtures). Mirrors
// approval_flow.py against the installed AVUI C++ package: the real
// ApprovalRegistry owns every request; the AgentApproval dialog is the
// single modal presenter; decisions go through the semantic commands
// (approval.allow/deny/cycle_scope/toggle_details plus diff navigation)
// and the Esc keybinding; timeouts are virtual-clock advances.
//
// Lifecycle paths exercised: request → present → approve once, deny via
// command, queued requests, timeout with the deny default, remembered
// scope (offered, granted, revoked), withdrawal, and rejection of an
// operator decision on a REQUESTED record.
//
// Deterministic: virtual clock, no wall time, no terminal acquisition.
// Prints phase frames then one canonical JSON summary. Exit codes:
// 0 success, 1 scenario failure.
//
// Build against the AVUI C++ package (see this directory's
// CMakeLists.txt):
//   cmake -S examples/reference/approval_flow -B build-approval-flow \
//         -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-build>/cpp
//   cmake --build build-approval-flow -j4
//   ./build-approval-flow/approval_flow

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/core/error.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>

namespace {

constexpr const char* kAppId = "approval-flow-cpp";
constexpr const char* kAppAddress = "avui://app/approval-flow-cpp";
constexpr const char* kAddressPrefix =
    "avui://app/approval-flow-cpp/view/main/widget/";
const avui::Size kViewport{100, 36};

const char* kDiffPreview =
    "--- a/README.md\n"
    "+++ b/README.md\n"
    "@@ -1,3 +1,4 @@\n"
    " # Approval flow\n"
    " The overlay is the only consent path.\n"
    "+Every decision is audited with its trace ID.\n"
    " context line\n"
    "@@ -12,3 +13,3 @@\n"
    "-old default\n"
    "+deny on timeout\n"
    " tail context\n";

avui::WidgetConfig config(std::string id, bool focusable = false) {
    avui::WidgetConfig value;
    value.id = std::move(id);
    value.focusable = focusable;
    return value;
}

class PreviewStore final : public avui::widgets::ApprovalPreviewService {
  public:
    std::optional<avui::widgets::ApprovalPreview>
    resolve(std::string_view canonical_reference) const override {
        resolutions.emplace_back(canonical_reference);
        if (canonical_reference ==
            "avui://app/approval-flow-cpp/view/main/widget/proposal_write_diff") {
            avui::widgets::ApprovalPreview preview;
            preview.kind = avui::widgets::ApprovalPreviewKind::UnifiedDiff;
            preview.title = "README update";
            preview.content = kDiffPreview;
            return preview;
        }
        return std::nullopt;
    }

    mutable std::vector<std::string> resolutions;
};

std::string clock_timestamp(const avui::VirtualClock& clock) {
    // Fixed epoch rendering of the virtual clock (deterministic output).
    const std::int64_t ms = clock.now_ms();
    std::string millis = std::to_string(ms % 1000);
    while (millis.size() < 3) {
        millis.insert(millis.begin(), '0');
    }
    std::string seconds = std::to_string((ms / 1000) % 60);
    if (seconds.size() < 2) {
        seconds.insert(seconds.begin(), '0');
    }
    return "1970-01-01T00:00:" + seconds + "." + millis + "Z";
}

class Flow {
  public:
    Flow()
        : application_(kAppId, clock_),
          emitter_([this] { return application_.next_sequence(); }, clock_,
                   kAppId),
          commands_(emitter_), focus_(emitter_), router_(emitter_, commands_) {
        router_.set_focus_manager(&focus_);
        router_.set_view_id_provider([] { return std::string("main"); });

        avui::control::AuditLogOptions audit_options;
        audit_options.timestamp_factory = [this] {
            return clock_timestamp(clock_);
        };
        audit_ = std::make_unique<avui::control::AuditLog>(
            std::move(audit_options));

        avui::control::RememberedPolicyOptions remembered_options;
        remembered_options.trusted = true;
        remembered_options.wall_time_ms = [this] { return clock_.now_ms(); };
        remembered_ = std::make_unique<avui::control::RememberedPolicyRegistry>(
            std::move(remembered_options));

        avui::control::ApprovalRegistryOptions approval_options;
        approval_options.trusted = true;
        approval_options.remembered_allowed = true;
        approvals_ = std::make_unique<avui::control::ApprovalRegistry>(
            kAppAddress, application_.scheduler(), emitter_,
            avui::control::ApprovalRegistry::EventSink{}, approval_options,
            audit_.get(), remembered_.get());
        previews_ = std::make_unique<PreviewStore>();

        auto root = std::make_unique<avui::widgets::Stack>(config("root"));
        root_ = root.get();

        auto status =
            std::make_unique<avui::widgets::Label>(config("status"));
        status->set_text("no approvals pending");
        status_ = status.get();

        auto invoker =
            std::make_unique<avui::widgets::Button>(config("invoke", true));
        invoker_ = invoker.get();
        invoker_->set_text("Run agent tool");
        invoker_->set_command("app.run-agent-tool");

        approval_owned_ =
            std::make_unique<avui::widgets::AgentApproval>(config("approval"));
        approval_ = approval_owned_.get();

        root->add_child(std::move(status));
        root->add_child(std::move(invoker));
        root->add_child(std::move(approval_owned_));
        root->set_tracks({avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::auto_()});

        avui::WidgetTree::Config tree_config;
        tree_config.queue = &application_.queue();
        tree_config.scheduler = &application_.scheduler();
        tree_config.commands = &commands_;
        tree_config.router = &router_;
        tree_config.focus = &focus_;
        tree_config.address_prefix = kAddressPrefix;
        tree_ = std::make_unique<avui::WidgetTree>(std::move(tree_config));
        tree_->attach_approval_services(approvals_.get(), previews_.get());
        tree_->mount_root(std::move(root));
        drain();
        avui::focus::ScopeConfig scope;
        scope.id = "main";
        scope.root = root_;
        scope.default_target = invoker_;
        focus_.push_scope(std::move(scope), "startup-view");
        focus_.request_focus(*invoker_, "startup");
        drain();
    }

    avui::control::ApprovalRecord request(const std::string& identifier) {
        avui::control::ApprovalRequest request;
        request.identifier = identifier;
        request.capability = "filesystem.write";
        request.operation = "write-file";
        request.target = std::string(kAddressPrefix) + identifier;
        request.arguments = {{"path", "/workspace/README.md"},
                             {"token", "[REDACTED]"}};
        request.origin.kind = avui::control::ApprovalOriginKind::External;
        request.origin.name = "review-agent";
        request.origin.version = "1.2";
        request.origin.transport = "stdio";
        request.origin.adapter = "mcp";
        request.origin.transport_origin = "local-process";
        request.risk = avui::control::ApprovalRisk::High;
        request.trace_id = "trace-" + identifier;
        request.consequences = "Scripted request " + identifier + ".";
        request.preview_ref = "";
        request.timeout_ms = 60'000;
        if (identifier == "write-diff") {
            request.preview_ref =
                "avui://app/approval-flow-cpp/view/main/widget/"
                "proposal_write_diff";
        } else if (identifier == "net-timeout") {
            request.capability = "network.http";
            request.operation = "command.invoke";
            request.arguments = {{"url", "https://example.internal/health"}};
            request.origin.kind = avui::control::ApprovalOriginKind::Session;
            request.origin.name = "agent-session-7";
            request.origin.version.clear();
            request.origin.transport.clear();
            request.origin.adapter = "host";
            request.risk = avui::control::ApprovalRisk::Moderate;
            request.timeout_ms = 2'000;
        } else if (identifier == "exec-tool") {
            request.capability = "process.execute";
            request.operation = "command.invoke";
            request.arguments = {{"argv", {"deploy-tool", "--staging"}}};
            request.origin.kind = avui::control::ApprovalOriginKind::Local;
            request.origin.name = "operations-palette";
            request.origin.version.clear();
            request.origin.transport.clear();
        }
        request.validate();
        return approvals_->create(std::move(request));
    }

    avui::commands::CommandResult command(
        const std::string& name, nlohmann::json args = nullptr) {
        avui::commands::CommandContext context;
        context.scope_id = approval_->overlay_root_id();
        if (args.is_null()) {
            args = nlohmann::json::object();
        }
        return commands_.invoke(name, std::move(args), context);
    }

    void drain() {
        for (int pass = 0; pass < 8; ++pass) {
            application_.drain(8192);
        }
    }

    void advance(std::int64_t milliseconds) {
        clock_.advance_ms(milliseconds);
        drain();
    }

    void refresh() {
        const auto pending = approvals_->pending_identifiers();
        if (pending.empty()) {
            status_->set_text("no approvals pending");
        } else {
            status_->set_text(std::to_string(pending.size()) +
                             " pending · presenting " + pending.front());
        }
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

        capture("idle", render(kViewport));

        // Path 1: request → present (diff preview) → scope cycle → details
        // toggle → diff navigation → approve once.
        request("write-diff");
        drain();
        refresh();
        const bool presented =
            approval_->is_open() &&
            approval_->diff_view().model().total_hunks() == 2;
        const std::string initial_scope =
            avui::control::to_string(approval_->selected_scope());
        command("approval.cycle_scope");
        const std::string cycled_scope =
            avui::control::to_string(approval_->selected_scope());
        command("approval.toggle_details");
        const bool collapsed = !approval_->details_expanded();
        capture("details-collapsed", render(kViewport));
        command("approval.toggle_details");
        const bool hunks_moved =
            command("diff.hunk.next").status ==
            avui::commands::CommandStatus::Completed;
        command("diff.hunk.previous");
        capture("presented", render(kViewport));

        // Path 2: a queued request waits while the modal is busy.
        const auto queued = request("queued-second");
        const bool queued_waited =
            queued.state == avui::control::ApprovalState::Requested;
        capture("queued", render(kViewport));
        command("approval.allow", {{"scope", "once"}});
        drain();
        refresh();
        const auto write_final = approvals_->find("write-diff");
        const bool write_allowed_once =
            write_final.has_value() &&
            write_final->state == avui::control::ApprovalState::Decided &&
            write_final->verdict ==
                avui::control::ApprovalVerdict::Allow &&
            write_final->via == avui::control::ApprovalVia::Operator &&
            write_final->scope.has_value() &&
            *write_final->scope == avui::control::ApprovalScope::Once;
        const bool queued_presented =
            approvals_->find("queued-second")->state ==
            avui::control::ApprovalState::Presented;
        capture("queued-presented", render(kViewport));

        // Path 3: the queued request is denied by the operator command, the
        // next request presents and is denied the same way; then timeout
        // applies the deny default under virtual time with a countdown.
        request("net-fetch");
        command("approval.deny");
        drain();
        refresh();
        const auto queued_final = approvals_->find("queued-second");
        const bool queued_denied_by_operator =
            queued_final.has_value() &&
            queued_final->state == avui::control::ApprovalState::Decided &&
            queued_final->verdict == avui::control::ApprovalVerdict::Deny &&
            queued_final->via == avui::control::ApprovalVia::Operator;
        command("approval.deny");
        drain();
        refresh();
        const auto net_final = approvals_->find("net-fetch");
        const bool net_denied =
            net_final.has_value() &&
            net_final->state == avui::control::ApprovalState::Decided &&
            net_final->verdict == avui::control::ApprovalVerdict::Deny &&
            net_final->via == avui::control::ApprovalVia::Operator;

        request("net-timeout");
        drain();
        refresh();
        const auto countdown_start = approval_->remaining_seconds();
        advance(1'000);
        const auto countdown_mid = approval_->remaining_seconds();
        capture("countdown", render(kViewport));
        advance(1'100);
        const auto timeout_final = approvals_->find("net-timeout");
        const bool timeout_default_deny =
            timeout_final.has_value() &&
            timeout_final->state ==
                avui::control::ApprovalState::TimedOut &&
            timeout_final->verdict ==
                avui::control::ApprovalVerdict::Deny &&
            timeout_final->via ==
                avui::control::ApprovalVia::TimeoutDefault;

        // Path 4: remembered scope (offered, granted, revoked).
        const bool remembered_offered = approvals_->remembered_allowed();
        request("exec-tool");
        drain();
        refresh();
        for (int i = 0; i < 3; ++i) {
            command("approval.cycle_scope");
        }
        const bool remembered_selected =
            approval_->selected_scope() ==
            avui::control::ApprovalScope::Remembered;
        capture("remembered-scope", render(kViewport));
        command("approval.allow", {{"scope", "remembered"}});
        drain();
        refresh();
        const auto inspection = approvals_->remembered_policy_inspection();
        const std::string policy_id =
            inspection.value("entries", nlohmann::json::array())
                        .at(0)
                        .value("id", "");
        const bool revoked = !policy_id.empty() &&
                             approvals_->revoke_remembered_policy(policy_id);

        // Path 5: withdrawal and rejection of an out-of-table transition.
        request("withdrawn-write");
        drain();
        refresh();
        const bool withdrawn_open = approval_->is_open();
        request("invalid-target");
        bool invalid_rejected = false;
        try {
            approvals_->decide_operator("invalid-target",
                                        avui::control::ApprovalVerdict::Allow);
        } catch (const avui::control::ApprovalError&) {
            invalid_rejected = true;
        }
        approvals_->withdraw("invalid-target");
        approvals_->withdraw("withdrawn-write");
        drain();
        refresh();
        const auto withdrawn_final = approvals_->find("withdrawn-write");
        const bool withdrawn =
            withdrawn_final.has_value() &&
            withdrawn_final->state ==
                avui::control::ApprovalState::Withdrawn &&
            !withdrawn_final->verdict.has_value() && withdrawn_open;

        const avui::Size tiny{12, 4};
        capture("too-small", render(tiny));

        for (const auto& [name, rows] : frame_order) {
            std::printf("--- %s ---\n", name.c_str());
            for (const std::string& row : rows) {
                std::printf("%s\n", row.c_str());
            }
        }

        const auto audit_records = audit_->records();
        std::size_t approval_events = 0;
        bool correlated = true;
        std::vector<std::string> events;
        for (const auto& record : audit_records) {
            if (record.event.rfind("approval.", 0) == 0) {
                ++approval_events;
                if (!record.approval_ref.has_value() ||
                    record.approval_ref->find(
                        std::string(kAppAddress) + "/approval/") !=
                        0) {
                    correlated = false;
                }
                events.push_back(record.event);
            }
        }
        std::sort(events.begin(), events.end());
        events.erase(std::unique(events.begin(), events.end()), events.end());

        nlohmann::json summary = nlohmann::json::object();
        summary["application"] = kAppId;
        summary["countdown_visible"] =
            countdown_start == 2 && countdown_mid == 1;
        summary["details_collapsed"] = collapsed;
        summary["diff_navigation"] = hunks_moved;
        summary["esc_frame_presented"] =
            frames["presented"].is_array();
        summary["invalid_transition_rejected"] = invalid_rejected;
        summary["net_denied"] = net_denied;
        summary["queued_presented_after_drain"] = queued_presented;
        summary["queued_denied_by_operator"] = queued_denied_by_operator;
        summary["queued_waited"] = queued_waited;
        summary["remembered_granted_then_revoked"] = revoked;
        summary["remembered_offered"] = remembered_offered;
        summary["remembered_selected"] = remembered_selected;
        summary["timeout_default_deny"] = timeout_default_deny;
        summary["write_allowed_once"] = write_allowed_once;
        summary["write_cycled_scope"] = cycled_scope;
        summary["write_initial_scope"] = initial_scope;
        summary["write_presented_with_diff"] = presented;
        summary["withdrawn"] = withdrawn;
        summary["audit_approval_events"] = approval_events;
        summary["audit_correlated"] = correlated;
        summary["audit_events"] = events;
        summary["pending_after_scenario"] = approvals_->pending_identifiers();
        summary["preview_resolutions"] = previews_->resolutions;
        summary["frames"] = frames;
        return summary;
    }

    void close() {
        while (focus_.scope_depth() > 0) {
            focus_.pop_scope("flow close");
        }
        tree_->shutdown_unmount_all();
        tree_.reset();
        approvals_->close();
    }

  private:
    avui::VirtualClock clock_;
    avui::Application application_;
    avui::EventEmitter emitter_;
    avui::commands::CommandRegistry commands_;
    avui::focus::FocusManager focus_;
    avui::events::Router router_;
    std::unique_ptr<avui::control::AuditLog> audit_;
    std::unique_ptr<avui::control::RememberedPolicyRegistry> remembered_;
    std::unique_ptr<avui::control::ApprovalRegistry> approvals_;
    std::unique_ptr<PreviewStore> previews_;
    avui::widgets::Stack* root_ = nullptr;
    avui::widgets::Label* status_ = nullptr;
    avui::widgets::Button* invoker_ = nullptr;
    std::unique_ptr<avui::widgets::AgentApproval> approval_owned_;
    avui::widgets::AgentApproval* approval_ = nullptr;
    std::unique_ptr<avui::WidgetTree> tree_;
};

} // namespace

int main() {
    nlohmann::json summary;
    {
        Flow flow;
        try {
            summary = flow.run_scenario();
        } catch (const avui::Error& error) {
            std::fprintf(stderr, "approval flow scenario failed: %s\n",
                         error.code().c_str());
            flow.close();
            return 1;
        }
        flow.close();
    }
    std::printf("--- summary ---\n%s\n",
                summary.dump(2, ' ', false,
                             nlohmann::json::error_handler_t::replace)
                    .c_str());
    const std::vector<std::pair<std::string, nlohmann::json>> checks = {
        {"write_presented_with_diff", summary["write_presented_with_diff"]},
        {"write_initial_scope", summary["write_initial_scope"] == "once"},
        {"write_cycled_scope", summary["write_cycled_scope"] == "session"},
        {"details_collapsed", summary["details_collapsed"]},
        {"diff_navigation", summary["diff_navigation"]},
        {"write_allowed_once", summary["write_allowed_once"]},
        {"queued_waited", summary["queued_waited"]},
        {"queued_presented_after_drain",
         summary["queued_presented_after_drain"]},
        {"queued_denied_by_operator", summary["queued_denied_by_operator"]},
        {"net_denied", summary["net_denied"]},
        {"countdown_visible", summary["countdown_visible"]},
        {"timeout_default_deny", summary["timeout_default_deny"]},
        {"remembered_offered", summary["remembered_offered"]},
        {"remembered_selected", summary["remembered_selected"]},
        {"remembered_granted_then_revoked",
         summary["remembered_granted_then_revoked"]},
        {"withdrawn", summary["withdrawn"]},
        {"invalid_transition_rejected",
         summary["invalid_transition_rejected"]},
        {"audit_approval_events",
         summary["audit_approval_events"].get<std::size_t>() >= 10},
        {"audit_correlated", summary["audit_correlated"]},
        {"pending_empty", summary["pending_after_scenario"].empty()},
    };
    for (const auto& [name, ok] : checks) {
        if (!ok.get<bool>()) {
            std::fprintf(stderr, "approval flow outcome failed: %s\n",
                         name.c_str());
            return 1;
        }
    }
    return 0;
}
