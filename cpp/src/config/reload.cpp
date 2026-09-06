// Reload classification and transaction engine — native realization
// (AVUI-CFG-023, ADR-0002 D1-D5). See reload.hpp for the contract.
#include <avui/config/reload.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

#include <avui/data/redaction.hpp>

namespace avui::config {
namespace {

constexpr const char *kTruncatedAction = "truncated";
constexpr const char *kTruncationDiagnosticCode = "AVL-RELOAD-CHANGE-BOUNDS";
constexpr const char *kValidationCode = "config.reload.validation_failed";
constexpr const char *kFailedCode = "config.reload.failed";

bool is_scheduling_scalar(const std::string &leaf) {
  return leaf == "interval" || leaf == "stale_after" || leaf == "max_parallel";
}

bool is_live_safe_section(const std::string &section) {
  return section == "settings" || section == "keymaps" ||
         section == "commands" || section == "themes";
}

bool is_restart_required_section(const std::string &section) {
  return section == "application" || section == "control" ||
         section == "persistence" || section == "secrets" ||
         section == "packages" || section == "plugins" || section == "models" ||
         section == "bindings";
}

void collect_widget_ids(const nlohmann::json &node, const std::string &view_id,
                        nlohmann::json &membership) {
  if (node.is_object()) {
    const auto id = node.find("id");
    if (id != node.end() && id->is_string() &&
        !id->get<std::string>().empty()) {
      const std::string widget_id = id->get<std::string>();
      if (!membership.contains(widget_id)) {
        membership[widget_id] = view_id;
      }
    }
    for (auto entry = node.begin(); entry != node.end(); ++entry) {
      collect_widget_ids(entry.value(), view_id, membership);
    }
    return;
  }
  if (node.is_array()) {
    for (const auto &item : node) {
      collect_widget_ids(item, view_id, membership);
    }
  }
}

nlohmann::json view_membership(const nlohmann::json &document) {
  nlohmann::json membership = nlohmann::json::object();
  const auto views = document.find("views");
  if (views == document.end() || !views->is_object()) {
    return membership;
  }
  for (auto view = views->begin(); view != views->end(); ++view) {
    if (view.value().is_object()) {
      collect_widget_ids(view.value(), view.key(), membership);
    }
  }
  return membership;
}

std::vector<std::string> subtree_widget_ids(const nlohmann::json &node) {
  nlohmann::json membership = nlohmann::json::object();
  collect_widget_ids(node, "", membership);
  std::vector<std::string> found;
  found.reserve(membership.size());
  for (auto entry = membership.begin(); entry != membership.end(); ++entry) {
    found.push_back(entry.key());
  }
  return found;
}

std::vector<std::string> split_path(const std::string &path) {
  std::vector<std::string> segments;
  if (path.empty()) {
    return segments;
  }
  std::size_t start = 0;
  while (true) {
    const std::size_t dot = path.find('.', start);
    if (dot == std::string::npos) {
      segments.push_back(path.substr(start));
      break;
    }
    segments.push_back(path.substr(start, dot - start));
    start = dot + 1;
  }
  return segments;
}

// True when any widget of the moved subtree changed its owning View.
bool subtree_moved_across_views(const nlohmann::json &subtree,
                                const std::string &view_id,
                                const nlohmann::json &other_membership) {
  if (!subtree.is_object() && !subtree.is_array()) {
    return false;
  }
  for (const std::string &widget_id : subtree_widget_ids(subtree)) {
    const auto previous = other_membership.find(widget_id);
    if (previous != other_membership.end() && previous->is_string() &&
        previous->get<std::string>() != view_id) {
      return true;
    }
  }
  return false;
}

ReloadClassification
classify_views_change(const RawReloadChange &change,
                      const nlohmann::json &membership_before,
                      const nlohmann::json &membership_after) {
  const std::vector<std::string> segments = split_path(change.path);
  const std::string view_id = segments.size() > 1 ? segments[1] : "";
  if (segments.size() <= 2) {
    // A whole View was added or removed: whole-View granularity is
    // exactly the view-rebuild class (ADR-0002 D4).
    return ReloadClassification::ViewRebuild;
  }
  // A widget (or subtree) that moved across Views changes the
  // graph-reconstruction surface reserved for restart.
  if ((change.action == "added" || change.action == "updated") &&
      subtree_moved_across_views(change.after, view_id, membership_before)) {
    return ReloadClassification::RestartRequired;
  }
  if ((change.action == "removed" || change.action == "updated") &&
      subtree_moved_across_views(change.before, view_id, membership_after)) {
    return ReloadClassification::RestartRequired;
  }
  // Structural change inside one View (a widget added, removed, or
  // replaced) is a rebuild of that View; scalar property leaves (and
  // the View's declared focus) are live-safe.
  const std::string &leaf = segments.back();
  const std::string parent =
      segments.size() >= 2 ? segments[segments.size() - 2] : "";
  if ((change.action == "added" || change.action == "removed") &&
      parent == "children") {
    return ReloadClassification::ViewRebuild;
  }
  if (leaf == "type" || leaf == "id" || leaf == "children") {
    return ReloadClassification::ViewRebuild;
  }
  return ReloadClassification::LiveSafe;
}

void diff_tree(const nlohmann::json &before, const nlohmann::json &after,
               const std::string &path, std::vector<RawReloadChange> &out) {
  if (before.is_object() && after.is_object()) {
    std::vector<std::string> keys;
    keys.reserve(before.size() + after.size());
    for (auto entry = before.begin(); entry != before.end(); ++entry) {
      keys.push_back(entry.key());
    }
    for (auto entry = after.begin(); entry != after.end(); ++entry) {
      if (!before.contains(entry.key())) {
        keys.push_back(entry.key());
      }
    }
    std::sort(keys.begin(), keys.end());
    for (const std::string &key : keys) {
      const std::string child = path.empty() ? key : path + "." + key;
      const auto previous = before.find(key);
      const auto following = after.find(key);
      if (previous == before.end()) {
        out.push_back({child, "added", nlohmann::json(), following.value()});
        continue;
      }
      if (following == after.end()) {
        out.push_back({child, "removed", previous.value(), nlohmann::json()});
        continue;
      }
      diff_tree(previous.value(), following.value(), child, out);
    }
    return;
  }
  if (before.is_array() && after.is_array()) {
    const std::size_t common = std::min(before.size(), after.size());
    for (std::size_t index = 0; index < common; ++index) {
      diff_tree(before[index], after[index], path + "." + std::to_string(index),
                out);
    }
    for (std::size_t index = common; index < before.size(); ++index) {
      out.push_back({path + "." + std::to_string(index), "removed",
                     before[index], nlohmann::json()});
    }
    for (std::size_t index = common; index < after.size(); ++index) {
      out.push_back({path + "." + std::to_string(index), "added",
                     nlohmann::json(), after[index]});
    }
    return;
  }
  if (before != after) {
    out.push_back({path, "updated", before, after});
  }
}

std::string compact_value(const nlohmann::json &value) {
  if (value.is_object()) {
    return "{...}";
  }
  if (value.is_array()) {
    return "[" + std::to_string(value.size()) + " items]";
  }
  if (value.is_string()) {
    std::string rendered = value.get<std::string>();
    if (rendered.size() > 64) {
      rendered = rendered.substr(0, 61) + "...";
    }
    return rendered;
  }
  return value.dump();
}

bool path_is_secret_bearing(const std::string &path,
                            const std::vector<std::string> &secret_paths) {
  for (const std::string &secret : secret_paths) {
    if (path == secret || path.rfind(secret + ".", 0) == 0 ||
        secret.rfind(path + ".", 0) == 0) {
      return true;
    }
  }
  return false;
}

std::string redacted_detail(const RawReloadChange &change,
                            const std::vector<std::string> &secret_paths) {
  std::string rendered;
  if (path_is_secret_bearing(change.path, secret_paths)) {
    rendered = "(redacted)";
  } else if (change.action == "updated") {
    rendered =
        compact_value(change.before) + " -> " + compact_value(change.after);
  } else if (change.action == "added") {
    rendered = "added " + compact_value(change.after);
  } else {
    rendered = "removed " + compact_value(change.before);
  }
  for (char &character : rendered) {
    if (character == '\n' || character == '\r') {
      character = ' ';
    }
  }
  const data::Redactor redactor;
  rendered = redactor.redact_text(rendered);
  if (rendered.size() > kMaxReloadDetailScalars) {
    rendered = rendered.substr(0, kMaxReloadDetailScalars - 1) + "\xE2\x80\xA6";
  }
  return rendered;
}

std::vector<std::string> affected_ids(const std::vector<ReloadChange> &changes,
                                      const std::string &section) {
  std::vector<std::string> found;
  for (const ReloadChange &change : changes) {
    const std::vector<std::string> segments = split_path(change.path);
    if (segments.size() >= 2 && segments[0] == section) {
      if (std::find(found.begin(), found.end(), segments[1]) == found.end()) {
        found.push_back(segments[1]);
      }
    }
  }
  return found;
}

} // namespace

const char *reload_classification_name(ReloadClassification classification) {
  switch (classification) {
  case ReloadClassification::LiveSafe:
    return "live-safe";
  case ReloadClassification::ProviderRestart:
    return "provider-restart";
  case ReloadClassification::ViewRebuild:
    return "view-rebuild";
  case ReloadClassification::RestartRequired:
    return "restart-required";
  }
  return "restart-required";
}

nlohmann::json ReloadChange::to_json() const {
  return nlohmann::json{
      {"path", path},
      {"action", action},
      {"classification", reload_classification_name(classification)},
      {"detail", detail},
  };
}

nlohmann::json ReloadDiagnostic::to_json() const {
  return nlohmann::json{
      {"code", code},
      {"severity", severity},
      {"message", message},
      {"location", location},
  };
}

nlohmann::json ReloadPlan::to_json() const {
  nlohmann::json report = nlohmann::json::object();
  report["generation"] = generation_before;
  report["outcome"] = applied ? "applied" : "rejected";
  nlohmann::json applied_entries = nlohmann::json::array();
  nlohmann::json rejected_entries = nlohmann::json::array();
  for (const ReloadChange &change : changes) {
    (applied ? applied_entries : rejected_entries).push_back(change.to_json());
  }
  report["applied"] = std::move(applied_entries);
  report["rejected"] = std::move(rejected_entries);
  nlohmann::json diagnostic_entries = nlohmann::json::array();
  for (const ReloadDiagnostic &diagnostic : diagnostics) {
    diagnostic_entries.push_back(diagnostic.to_json());
  }
  report["diagnostics"] = std::move(diagnostic_entries);
  return report;
}

ReloadValidationError::ReloadValidationError(const std::string &message,
                                             nlohmann::json context)
    : Error(message, [&] {
        Options options;
        options.code = kValidationCode;
        options.category = ErrorCategory::Config;
        options.retry_safe = true;
        options.context = std::move(context);
        options.remediation =
            "Correct the candidate document and retry the reload.";
        return options;
      }()) {}

ReloadTransactionError::ReloadTransactionError(const std::string &message,
                                               nlohmann::json context)
    : Error(message, [&] {
        Options options;
        options.code = kFailedCode;
        options.category = ErrorCategory::Config;
        options.retry_safe = true;
        options.context = std::move(context);
        return options;
      }()) {}

ReloadDeniedError::ReloadDeniedError(const std::string &message)
    : Error(message, [] {
        Options options;
        options.code = "capability.denied";
        options.category = ErrorCategory::Capability;
        options.remediation = "Re-acquire the config.reload grant.";
        return options;
      }()) {}

ReloadCancelledError::ReloadCancelledError(const std::string &message)
    : Error(message, [] {
        Options options;
        options.code = "operation.cancelled";
        options.category = ErrorCategory::Runtime;
        options.remediation = "Re-issue the reload with a fresh request.";
        return options;
      }()) {}

std::vector<RawReloadChange>
diff_canonical_documents(const nlohmann::json &before,
                         const nlohmann::json &after) {
  std::vector<RawReloadChange> changes;
  diff_tree(before, after, "", changes);
  std::sort(changes.begin(), changes.end(),
            [](const RawReloadChange &left, const RawReloadChange &right) {
              return left.path < right.path;
            });
  return changes;
}

ReloadClassification
classify_reload_change(const RawReloadChange &change,
                       const nlohmann::json &membership_before,
                       const nlohmann::json &membership_after) {
  const std::vector<std::string> segments = split_path(change.path);
  if (segments.empty()) {
    return ReloadClassification::RestartRequired;
  }
  const std::string &section = segments[0];
  if (section == "views") {
    return classify_views_change(change, membership_before, membership_after);
  }
  if (section == "providers") {
    if (segments.size() < 2) {
      return ReloadClassification::RestartRequired;
    }
    if ((change.action == "added" || change.action == "removed") &&
        segments.size() == 2) {
      // Provider identity add/remove always requires restart.
      return ReloadClassification::RestartRequired;
    }
    if (is_scheduling_scalar(segments.back())) {
      return ReloadClassification::LiveSafe;
    }
    return ReloadClassification::ProviderRestart;
  }
  if (section == "parsers" || section == "transforms") {
    // Parser/transform declarations feed live providers; changing
    // them re-enters the provider pipeline.
    return ReloadClassification::ProviderRestart;
  }
  if (is_live_safe_section(section)) {
    return ReloadClassification::LiveSafe;
  }
  if (is_restart_required_section(section)) {
    return ReloadClassification::RestartRequired;
  }
  // Unknown or unlisted sections are conservative: never applied live.
  return ReloadClassification::RestartRequired;
}

ReloadPlan evaluate_reload_plan(const ReloadCandidate &candidate,
                                ReloadTarget &target,
                                const ReloadAllowance &allowance) {
  const nlohmann::json &before = target.running_document();
  const nlohmann::json &after = candidate.document;
  const nlohmann::json membership_before = view_membership(before);
  const nlohmann::json membership_after = view_membership(after);
  const std::vector<RawReloadChange> raw_changes =
      diff_canonical_documents(before, after);

  ReloadPlan plan;
  plan.generation_before = target.configuration_generation();
  plan.applied = true;
  const bool truncated = raw_changes.size() > kMaxReloadChangeEntries;
  const std::size_t kept =
      truncated ? kMaxReloadChangeEntries - 1 : kMaxReloadChangeEntries;
  for (const RawReloadChange &raw : raw_changes) {
    const ReloadClassification classification =
        classify_reload_change(raw, membership_before, membership_after);
    if (plan.changes.size() < kept) {
      ReloadChange entry;
      entry.path = raw.path;
      entry.action = raw.action;
      entry.classification = classification;
      entry.detail = redacted_detail(raw, candidate.secret_paths);
      plan.changes.push_back(std::move(entry));
      continue;
    }
    // Bounded overflow: one deterministic truncation marker entry.
    ReloadChange marker;
    marker.path = raw.path;
    marker.action = kTruncatedAction;
    marker.classification = classification;
    const std::size_t omitted = raw_changes.size() - kept;
    marker.detail = std::to_string(omitted) + " further change entries omitted";
    plan.changes.push_back(std::move(marker));
    plan.truncated_change_count = omitted;
    break;
  }
  if (plan.truncated_change_count != 0) {
    ReloadDiagnostic diagnostic;
    diagnostic.code = kTruncationDiagnosticCode;
    diagnostic.severity = "warning";
    diagnostic.message = "reload delta truncated at " + std::to_string(kept) +
                         " change entries; " +
                         std::to_string(plan.truncated_change_count) +
                         " further entries omitted";
    diagnostic.location = "reload";
    plan.diagnostics.push_back(std::move(diagnostic));
  }
  for (const ReloadChange &change : plan.changes) {
    const bool unadmitted =
        change.classification == ReloadClassification::RestartRequired ||
        (change.classification == ReloadClassification::ProviderRestart &&
         !allowance.provider_restart) ||
        (change.classification == ReloadClassification::ViewRebuild &&
         !allowance.view_rebuild);
    if (unadmitted) {
      plan.applied = false;
      break;
    }
  }
  if (allowance.provider_restart) {
    plan.restart_provider_ids = affected_ids(plan.changes, "providers");
  }
  if (allowance.view_rebuild) {
    plan.rebuild_view_ids = affected_ids(plan.changes, "views");
  }
  return plan;
}

namespace {

std::string first_path(const ReloadPlan &plan) {
  for (const ReloadChange &change : plan.changes) {
    if (change.action != kTruncatedAction) {
      return change.path;
    }
  }
  return "";
}

} // namespace

nlohmann::json execute_reload_plan(const ReloadPlan &plan, ReloadTarget &target,
                                   const nlohmann::json &candidate_document,
                                   const ReloadHooks &hooks) {
  if (!plan.applied) {
    return plan.to_json();
  }
  if (hooks.authorize) {
    hooks.authorize();
  }
  if (hooks.cancelled && hooks.cancelled()) {
    throw ReloadCancelledError("reload cancelled before application");
  }
  const std::function<std::uint64_t()> transaction_step =
      [&]() -> std::uint64_t {
    if (hooks.authorize) {
      hooks.authorize();
    }
    if (hooks.cancelled && hooks.cancelled()) {
      throw ReloadCancelledError("reload cancelled at the final action point");
    }
    target.apply_reload_changes(plan.changes, candidate_document);
    for (const std::string &provider_id : plan.restart_provider_ids) {
      target.restart_provider(provider_id);
    }
    for (const std::string &view_id : plan.rebuild_view_ids) {
      target.rebuild_view(view_id);
    }
    return target.advance_configuration_generation();
  };
  std::uint64_t generation = 0;
  try {
    generation = target.run_on_writer(transaction_step);
  } catch (const ReloadCancelledError &) {
    // No mutation was attempted yet: cancellation aborts before
    // application, leaving the instance untouched.
    throw;
  } catch (const ReloadDeniedError &) {
    throw;
  } catch (const std::exception &failure) {
    bool rolled_back = true;
    try {
      const std::function<std::uint64_t()> rollback_step =
          [&]() -> std::uint64_t {
        target.restore_reload_changes(plan.changes);
        return target.configuration_generation();
      };
      target.run_on_writer(rollback_step);
    } catch (const std::exception &) {
      rolled_back = false;
    }
    nlohmann::json context = nlohmann::json::object();
    context["generation"] = plan.generation_before;
    context["first_failing_path"] = first_path(plan);
    context["rolled_back"] = rolled_back;
    if (!rolled_back) {
      context["rollback_error"] = "exception";
    }
    throw ReloadTransactionError(
        rolled_back ? "reload delta failed during application; instance state "
                      "restored"
                    : "reload delta failed during application and rollback "
                      "could not restore prior state",
        std::move(context));
  }
  nlohmann::json report = nlohmann::json::object();
  report["generation"] = generation;
  report["outcome"] = "applied";
  nlohmann::json applied_entries = nlohmann::json::array();
  for (const ReloadChange &change : plan.changes) {
    applied_entries.push_back(change.to_json());
  }
  report["applied"] = std::move(applied_entries);
  report["rejected"] = nlohmann::json::array();
  nlohmann::json diagnostic_entries = nlohmann::json::array();
  for (const ReloadDiagnostic &diagnostic : plan.diagnostics) {
    diagnostic_entries.push_back(diagnostic.to_json());
  }
  report["diagnostics"] = std::move(diagnostic_entries);
  return report;
}

nlohmann::json reload_from_candidate(const ReloadCandidate &candidate,
                                     ReloadTarget &target,
                                     const ReloadAllowance &allowance,
                                     const ReloadHooks &hooks) {
  const ReloadPlan plan = evaluate_reload_plan(candidate, target, allowance);
  if (!plan.applied) {
    return plan.to_json();
  }
  return execute_reload_plan(plan, target, candidate.document, hooks);
}

} // namespace avui::config
