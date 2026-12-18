// Uniform group-operation foundation — file 08 §9.5
// (AVUI-TAG-019…023 local-authority rows; AVUI-TAG-022 external authority).
//
// Every invocation snapshots stable widget IDs in document order before it
// mutates anything, validates and applies each target independently, and
// accounts for every target in a structured result. Local initiators operate
// under application authority. Externally initiated group command requests
// derive the scoped grant required by [file 10, §11.7] from the command's
// registered exposure, plan per-target authorization before any mutation,
// and recheck every target at its own mutation point, so revocation between
// plan and mutation executes nothing and later widening never resurrects a
// target the plan denied.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/state.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/persistence/export.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui {

class Widget;
class WidgetTree;

namespace commands {
class CommandRegistry;
}

namespace tags {

class SelectionSet;
class Tag;

// The group export row routes through each member's registered
// `model.export` command, so worker-side streaming, overwrite policy, and
// per-export audit records stay owned by the canonical export machinery.
inline constexpr std::string_view kGroupExportCommand = "model.export";
// Group snapshot fragments serialize through the same section schema the
// runtime persistence host uses for declared widget fields (AVUI-SER-002/003).
inline constexpr std::string_view kGroupSnapshotSectionSchema =
    "avui.widgets/v1";
inline constexpr std::uint64_t kGroupSnapshotSectionVersion = 1;

enum class GroupTargetStatus : std::uint8_t { Applied, Skipped, Failed };
const char* to_string(GroupTargetStatus status) noexcept;

struct GroupTargetRecord {
    std::string address;
    GroupTargetStatus status = GroupTargetStatus::Skipped;
    std::string code;
    std::string message;

    nlohmann::json to_json() const;
};

struct GroupResult {
    std::size_t requested = 0;
    std::size_t applied = 0;
    std::size_t skipped = 0;
    std::size_t failed = 0;
    std::vector<GroupTargetRecord> records;

    bool fully_accounted() const noexcept {
        return requested == applied + skipped + failed &&
               requested == records.size();
    }
    nlohmann::json to_json() const;
};

struct GroupSnapshotResult {
    GroupResult accounting;
    persistence::SnapshotSection section;

    nlohmann::json to_json() const;
};

class GroupOperationError : public Error {
public:
    explicit GroupOperationError(std::string message)
        : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.widget_error";
            options.scope = ErrorScope::Widget;
            options.remediation = "Correct the widget identity, state, or tree operation.";
            return options;
        }()) {}
};

// --- externally initiated group command authority (AVUI-TAG-022) ---

// Request-wide bound on group command execution. The bound is
// implementation-defined (the specification fixes no number); exceeding it
// rejects the whole request before any mutation.
inline constexpr std::size_t kMaxGroupCommandTargets = 256;

inline constexpr const char* kGrantCommandInvoke = "command.invoke";
inline constexpr const char* kGrantProviderExec = "provider.exec";

enum class GroupAuthorityVerdict : std::uint8_t {
    Granted,
    Denied,
    ConsentRequired,
};
const char* to_string(GroupAuthorityVerdict verdict) noexcept;

struct GroupAuthorizationDecision {
    GroupAuthorityVerdict verdict = GroupAuthorityVerdict::Denied;
    std::string reason;

    static GroupAuthorizationDecision granted();
    static GroupAuthorizationDecision denied(std::string reason);
    static GroupAuthorizationDecision consent(std::string reason);
};

using GroupAuthorityCheck = std::function<GroupAuthorizationDecision(
    const std::string& grant, const std::string& address)>;

// Authority seam for one group command request. A default-constructed (or
// otherwise check-less) authority is the local application authority and
// never consults grants; a check-carrying authority is an external initiator.
class ScopedGroupAuthority;
struct GroupCommandAuthority {
    GroupAuthorityCheck authorize;

    GroupCommandAuthority() = default;
    explicit GroupCommandAuthority(GroupAuthorityCheck check)
        : authorize(std::move(check)) {}
    // Copies the scoped authority's shared state, so revocations observed by
    // the original object apply to this authority as well.
    explicit GroupCommandAuthority(ScopedGroupAuthority scoped);

    [[nodiscard]] bool is_local() const noexcept {
        return !static_cast<bool>(authorize);
    }
};

// A revocable, address-pattern-scoped grant set for one external session.
// Deny-by-default; qualifiers match exactly, by trailing-'*' prefix, or '*';
// grants are independently revocable and revocation is terminal for the
// session authority. Shared-state copies observe each other's revocations.
class ScopedGroupAuthority {
public:
    explicit ScopedGroupAuthority(std::string session_id);
    ScopedGroupAuthority(std::string session_id,
                         std::map<std::string, std::string> grants,
                         std::set<std::string> consent_grants = {});

    [[nodiscard]] GroupAuthorizationDecision
    authorize(const std::string& grant, const std::string& address) const;
    bool grant(const std::string& grant_id, std::string qualifier);
    bool revoke(const std::string& grant_id);
    void revoke_all();
    [[nodiscard]] const std::string& session_id() const noexcept {
        return session_;
    }

private:
    struct State {
        std::map<std::string, std::string> qualifiers;
        std::set<std::string> consent;
        bool revoked_all = false;
    };

    std::string session_;
    std::shared_ptr<State> state_;
};

// Derives the control-plane grant an external group invocation requires from
// the requested entry's registered exposure: safe commands need
// `command.invoke`, provider-backed commands need `provider.exec`, and
// locally exposed commands are never agent-exposable. Throws
// GroupOperationError for unregistered and non-exposable commands.
std::string required_group_grant(const commands::CommandRegistry& registry,
                                 std::string_view command_id);

class GroupOperations {
public:
    explicit GroupOperations(WidgetTree& tree) : tree_(&tree) {}

    GroupResult set_visibility(SelectionSet& selection, Visibility value);
    GroupResult set_visibility(std::string_view query, Visibility value);
    GroupResult show(SelectionSet& selection);
    GroupResult show(std::string_view query);
    GroupResult hide(SelectionSet& selection);
    GroupResult hide(std::string_view query);
    GroupResult collapse(SelectionSet& selection);
    GroupResult collapse(std::string_view query);

    GroupResult set_enablement(SelectionSet& selection, Enablement value);
    GroupResult set_enablement(std::string_view query, Enablement value);
    GroupResult enable(SelectionSet& selection);
    GroupResult enable(std::string_view query);
    GroupResult disable(SelectionSet& selection);
    GroupResult disable(std::string_view query);

    GroupResult set_property(SelectionSet& selection, std::string property,
                             nlohmann::json value);
    GroupResult set_property(std::string_view query, std::string property,
                             nlohmann::json value);

    GroupResult focus_first_eligible(SelectionSet& selection);
    GroupResult focus_first_eligible(std::string_view query);

    GroupResult apply_style_class(SelectionSet& selection,
                                  std::string_view tag);
    GroupResult apply_style_class(std::string_view query, std::string_view tag);
    GroupResult remove_style_class(SelectionSet& selection,
                                   std::string_view tag);
    GroupResult remove_style_class(std::string_view query,
                                   std::string_view tag);

    GroupResult invoke_command(SelectionSet& selection, std::string command,
                               nlohmann::json args = nullptr,
                               const GroupCommandAuthority& authority = {});
    GroupResult invoke_command(std::string_view query, std::string command,
                               nlohmann::json args = nullptr,
                               const GroupCommandAuthority& authority = {});
    GroupResult refresh_providers(SelectionSet& selection);
    GroupResult refresh_providers(std::string_view query);

    // Exports every member's bound model through its registered
    // `model.export` command (Table 9.8, AVUI-TAG-023, AVUI-SER-014…018/028).
    // A single-member group uses the request destination verbatim; a
    // multi-member group requires explicit per-member destinations keyed by
    // stable widget ID, and every destination must be distinct. All member
    // audit records share `trace_id` (generated when empty). Members that do
    // not register the export command are skipped.
    GroupResult
    export_models(SelectionSet& selection,
                  const persistence::ExportRequest& request,
                  const std::map<std::string, std::filesystem::path>*
                      destinations = nullptr,
                  std::string_view trace_id = {});
    GroupResult
    export_models(std::string_view query,
                  const persistence::ExportRequest& request,
                  const std::map<std::string, std::filesystem::path>*
                      destinations = nullptr,
                  std::string_view trace_id = {});

    // Captures only the declared opt-in persistence fields of the members
    // (Table 9.8, AVUI-TAG-023, AVUI-SER-002…004). The fragment is keyed by
    // resolved stable widget IDs — the selector itself is never persisted.
    // Secret-classified values that reach capture fail their target without
    // being retained; sensitive values require a redactor.
    GroupSnapshotResult snapshot_selected_state(
        SelectionSet& selection, const persistence::Redactor& redactor = {});
    GroupSnapshotResult snapshot_selected_state(
        std::string_view query, const persistence::Redactor& redactor = {});

private:
    struct Target {
        std::string id;
        std::string address;
        std::uint32_t rank = 0;
        std::optional<std::string> selection_address;
    };

    struct TargetOutcome {
        GroupTargetStatus status;
        std::string code;
        std::string message;
    };

    std::vector<Target> resolve(SelectionSet& selection) const;
    std::vector<Target> resolve(std::string_view query) const;
    GroupResult apply(const std::vector<Target>& targets,
                      std::string success_message,
                      const std::function<void(Widget&)>& operation) const;
    GroupResult
    apply_checked(const std::vector<Target>& targets,
                  const std::function<TargetOutcome(Widget&, const Target&)>&
                      operation) const;
    GroupResult set_property(std::vector<Target> targets, std::string property,
                             nlohmann::json value);
    GroupResult focus_first_eligible(std::vector<Target> targets);
    GroupResult set_style_class(std::vector<Target> targets, const Tag& tag,
                                bool present);
    GroupResult invoke_command(std::vector<Target> targets, std::string command,
                               nlohmann::json args,
                               const GroupCommandAuthority& authority);
    GroupResult refresh_providers(std::vector<Target> targets);
    GroupResult
    export_models(std::vector<Target> targets,
                  const persistence::ExportRequest& request,
                  const std::map<std::string, std::filesystem::path>*
                      destinations,
                  std::string trace_id);
    std::map<std::string, persistence::ExportRequest> export_member_requests(
        const persistence::ExportRequest& request,
        const std::vector<Target>& targets,
        const std::map<std::string, std::filesystem::path>* destinations) const;
    GroupSnapshotResult snapshot_selected_state(std::vector<Target> targets,
                                                const persistence::Redactor&
                                                    redactor);

    WidgetTree* tree_ = nullptr;
};

} // namespace tags
} // namespace avui
