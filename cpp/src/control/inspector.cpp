// Dev-inspector projection model implementation — see inspector.hpp for the
// normative references (AVUI-OBS-011..014, AVUI-CTL-024).

#include <avui/control/inspector.hpp>

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/session.hpp>
#include <avui/core/state.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/events/node.hpp>
#include <avui/observability/session.hpp>
#include <avui/observability/telemetry.hpp>
#include <avui/render/display_list.hpp>
#include <avui/render/style.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/diagnostics.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/selector.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

#include <algorithm>
#include <utility>

namespace avui::control {

namespace {

std::string bounded_text(std::string_view value, std::string_view parameter) {
  if (value.empty() || value.find('\0') != std::string_view::npos) {
    throw InspectorError(std::string(parameter) +
                         " must be non-empty text without NUL");
  }
  if (value.size() > 256) {
    throw InspectorError(std::string(parameter) +
                         " exceeds the inspector text bound");
  }
  return std::string(value);
}

std::string optional_bounded_text(std::string_view value,
                                  std::string_view parameter,
                                  std::size_t maximum) {
  if (value.find('\0') != std::string_view::npos) {
    throw InspectorError(std::string(parameter) + " must be text without NUL");
  }
  if (value.size() > maximum) {
    throw InspectorError(std::string(parameter) + " exceeds its bound");
  }
  return std::string(value);
}

std::string outcome_name(data::Binding::ReevaluationOutcome outcome) {
  switch (outcome) {
  case data::Binding::ReevaluationOutcome::Queued:
    return "QUEUED";
  case data::Binding::ReevaluationOutcome::Applied:
    return "APPLIED";
  case data::Binding::ReevaluationOutcome::NoSourceValue:
    return "NO_SOURCE_VALUE";
  case data::Binding::ReevaluationOutcome::Backpressured:
    return "BACKPRESSURED";
  case data::Binding::ReevaluationOutcome::Disabled:
    return "DISABLED";
  case data::Binding::ReevaluationOutcome::Failed:
    return "FAILED";
  }
  return "UNKNOWN";
}

std::int64_t state_int(const nlohmann::json &state, std::string_view key) {
  const auto it = state.find(key);
  if (it == state.end() || !it->is_number_integer()) {
    return 0;
  }
  const auto value = it->get<std::int64_t>();
  return value < 0 ? 0 : value;
}

bool state_bool(const nlohmann::json &state, std::string_view key) {
  const auto it = state.find(key);
  return it != state.end() && it->is_boolean() && it->get<bool>();
}

std::string state_text(const nlohmann::json &state, std::string_view key) {
  const auto it = state.find(key);
  if (it == state.end() || !it->is_string()) {
    return {};
  }
  return it->get<std::string>();
}

} // namespace

// --- view entry JSON --------------------------------------------------------

nlohmann::json StyleWhyStep::to_json() const {
  return {{"origin", origin},
          {"selector", selector},
          {"applied", applied},
          {"note", note}};
}

nlohmann::json StyleWhy::to_json() const {
  auto steps = nlohmann::json::array();
  for (const auto &step : precedence) {
    steps.push_back(step.to_json());
  }
  return {{"widgetId", widget_id},
          {"theme", theme},
          {"winner", winner},
          {"precedence", std::move(steps)}};
}

nlohmann::json LayoutWhy::to_json() const {
  return {
      {"widgetId", widget_id},
      {"constraint",
       {{"width", constraint_width}, {"height", constraint_height}}},
      {"measured", {{"width", measured_width}, {"height", measured_height}}},
      {"arrangedBy", arranged_by},
      {"overflow", overflow},
      {"sourceLocation", source_location.empty()
                             ? nlohmann::json(nullptr)
                             : nlohmann::json(source_location)},
      {"pass", pass_number},
      {"explanation", explanation}};
}

nlohmann::json TreeNodeEntry::to_json() const {
  auto tag_list = nlohmann::json::array();
  for (const auto &tag : tags) {
    tag_list.push_back(tag);
  }
  return {{"id", identifier},
          {"type", widget_type},
          {"depth", depth},
          {"address", address},
          {"lifecycle", lifecycle},
          {"visibility", visibility},
          {"tags", std::move(tag_list)},
          {"focused", focused}};
}

nlohmann::json TagViewEntry::to_json() const {
  auto rows = nlohmann::json::array();
  for (const auto &[tag, provenance] : tags) {
    rows.push_back({{"tag", tag}, {"provenance", provenance}});
  }
  return {{"id", identifier},
          {"address", address},
          {"tags", std::move(rows)},
          {"matched", matched}};
}

nlohmann::json StyleViewEntry::to_json() const {
  return {{"id", identifier},
          {"address", address},
          {"resolvedStyle", resolved_style},
          {"why", why.to_json()}};
}

nlohmann::json LayoutViewEntry::to_json() const {
  return {{"id", identifier},
          {"record", record},
          {"why", why.has_value() ? why->to_json() : nlohmann::json(nullptr)}};
}

nlohmann::json FocusViewEntry::to_json() const {
  return {{"id", identifier},       {"address", address},
          {"focusable", focusable}, {"tabIndex", tab_index},
          {"focused", focused},     {"scopeDepth", scope_depth}};
}

nlohmann::json ProviderViewEntry::to_json() const {
  return {{"id", identifier},
          {"address", address},
          {"status", status},
          {"mode", mode},
          {"samples", samples},
          {"failures", failures},
          {"consecutiveFailures", consecutive_failures},
          {"restarts", restarts},
          {"stale", stale}};
}

nlohmann::json BindingViewEntry::to_json() const {
  return {{"id", identifier},
          {"address", address},
          {"enabled", enabled},
          {"revision", revision},
          {"lastReevaluationOutcome",
           outcome.empty() ? nlohmann::json(nullptr) : nlohmann::json(outcome)},
          {"source", source},
          {"target", target},
          {"sensitive", sensitive},
          {"latestValue",
           sensitive ? nlohmann::json("[REDACTED]") : nlohmann::json(nullptr)},
          {"updates", updates},
          {"errorCount", errors}};
}

nlohmann::json EventViewEntry::to_json() const {
  return {{"sequence", sequence},
          {"timestampMs", timestamp_ms},
          {"traceId", trace_id},
          {"stage", stage},
          {"fields", fields}};
}

nlohmann::json InvalidationViewEntry::to_json() const {
  return {{"sequence", sequence},
          {"class", invalidation_class},
          {"widgetId", widget_id.empty() ? nlohmann::json(nullptr)
                                         : nlohmann::json(widget_id)},
          {"callSite", call_site.empty() ? nlohmann::json(nullptr)
                                         : nlohmann::json(call_site)}};
}

nlohmann::json HitTestSelection::to_json() const {
  if (!hit) {
    return {{"hit", false}, {"origin", origin}};
  }
  auto chain_json = nlohmann::json::array();
  for (const auto &entry : chain) {
    chain_json.push_back(entry);
  }
  return {{"hit", true},
          {"origin", origin},
          {"id", widget_id},
          {"address", address},
          {"eventChain", std::move(chain_json)}};
}

nlohmann::json OversightRecord::to_json() const {
  return {{"recordId", record_id},
          {"timestamp", timestamp},
          {"sessionId", session_id},
          {"event", event},
          {"operation", operation.empty() ? nlohmann::json(nullptr)
                                          : nlohmann::json(operation)},
          {"target",
           target.empty() ? nlohmann::json(nullptr) : nlohmann::json(target)},
          {"status", status},
          {"errorCode", error_code.empty() ? nlohmann::json(nullptr)
                                           : nlohmann::json(error_code)}};
}

nlohmann::json SessionOversightEntry::to_json() const {
  auto versions = nlohmann::json::array();
  for (const auto &version : negotiated_versions) {
    versions.push_back(version);
  }
  auto grant_rows = nlohmann::json::array();
  for (const auto &[grant, resource] : grants) {
    grant_rows.push_back({{"grant", grant}, {"resource", resource}});
  }
  return {{"id", identifier},
          {"address", address},
          {"adapter", adapter},
          {"state", state},
          {"identity", identity_name},
          {"negotiatedVersions", std::move(versions)},
          {"grants", std::move(grant_rows)},
          {"pendingApprovals", pending_approvals},
          {"recentRequests", recent_requests},
          {"recentFailures", recent_failures}};
}

void InspectorSnapshot::validate() const {
  if (tree.size() > kMaxInspectorTreeNodes ||
      styles.size() > kMaxInspectorTreeNodes ||
      tags.size() > kMaxInspectorTagEntries ||
      layout.size() > kMaxInspectorLayoutRecords ||
      focus.size() > kMaxInspectorFocusNodes ||
      providers.size() > kMaxInspectorProviderEntries ||
      bindings.size() > kMaxInspectorBindingEntries ||
      events.size() > kMaxInspectorEventEntries ||
      invalidations.size() > kMaxInspectorInvalidationEntries ||
      oversight_sessions.size() > kMaxInspectorSessions ||
      oversight_records.size() > kMaxInspectorOversightRecords) {
    throw InspectorError("inspector snapshot exceeds a view bound");
  }
  if (query.size() > kMaxInspectorQueryLength) {
    throw InspectorError("inspector query exceeds the query bound");
  }
  if (telemetry_labels.size() > kMaxInspectorTelemetryLabels) {
    throw InspectorError("inspector telemetry lane exceeds the label bound");
  }
  for (const std::string &label : telemetry_labels) {
    if (label.size() > kMaxInspectorTelemetryLabelBytes) {
      throw InspectorError("inspector telemetry label exceeds the text bound");
    }
  }
}

nlohmann::json InspectorSnapshot::to_json() const {
  validate();
  auto tree_json = nlohmann::json::array();
  for (const auto &entry : tree) {
    tree_json.push_back(entry.to_json());
  }
  auto tags_json = nlohmann::json::array();
  for (const auto &entry : tags) {
    tags_json.push_back(entry.to_json());
  }
  auto styles_json = nlohmann::json::array();
  for (const auto &entry : styles) {
    styles_json.push_back(entry.to_json());
  }
  auto layout_json = nlohmann::json::array();
  for (const auto &entry : layout) {
    layout_json.push_back(entry.to_json());
  }
  auto focus_json = nlohmann::json::array();
  for (const auto &entry : focus) {
    focus_json.push_back(entry.to_json());
  }
  auto providers_json = nlohmann::json::array();
  for (const auto &entry : providers) {
    providers_json.push_back(entry.to_json());
  }
  auto bindings_json = nlohmann::json::array();
  for (const auto &entry : bindings) {
    bindings_json.push_back(entry.to_json());
  }
  auto events_json = nlohmann::json::array();
  for (const auto &entry : events) {
    events_json.push_back(entry.to_json());
  }
  auto invalidations_json = nlohmann::json::array();
  for (const auto &entry : invalidations) {
    invalidations_json.push_back(entry.to_json());
  }
  auto sessions_json = nlohmann::json::array();
  for (const auto &entry : oversight_sessions) {
    sessions_json.push_back(entry.to_json());
  }
  auto records_json = nlohmann::json::array();
  for (const auto &entry : oversight_records) {
    records_json.push_back(entry.to_json());
  }
  nlohmann::json totals = nlohmann::json::object();
  for (const auto &[key, value] : oversight_totals) {
    totals[key] = value;
  }
  nlohmann::json counter_json = nlohmann::json::object();
  for (const auto &[key, value] : counters) {
    counter_json[key] = value;
  }
  return {{"schema", kInspectorSchema},
          {"selectedId", selected_id.empty() ? nlohmann::json(nullptr)
                                             : nlohmann::json(selected_id)},
          {"query", query},
          {"truncated", truncated},
          {"tree", std::move(tree_json)},
          {"tags", std::move(tags_json)},
          {"queryPlan", query_plan},
          {"styles", std::move(styles_json)},
          {"layout", std::move(layout_json)},
          {"focus", std::move(focus_json)},
          {"providers", std::move(providers_json)},
          {"bindings", std::move(bindings_json)},
          {"events", std::move(events_json)},
          {"invalidations", std::move(invalidations_json)},
          {"invalidationsEvicted", invalidations_evicted},
          {"telemetryLabels", telemetry_labels},
          {"telemetryLabelsOmitted", telemetry_labels_omitted},
          {"oversight",
           {{"sessions", std::move(sessions_json)},
            {"recentAudit", std::move(records_json)},
            {"totals", std::move(totals)}}},
          {"counters", std::move(counter_json)}};
}

// --- model ------------------------------------------------------------------

DevInspectorModel::DevInspectorModel(const Application &application,
                                     const WidgetTree &tree,
                                     DevInspectorSources sources)
    : application_(&application), tree_(&tree), sources_(std::move(sources)) {}

std::vector<const Widget *> DevInspectorModel::roots() const {
  std::vector<const Widget *> combined;
  for (const Widget *root : tree_->base_roots()) {
    combined.push_back(root);
  }
  for (const Widget *root : tree_->overlay_roots()) {
    combined.push_back(root);
  }
  return combined;
}

std::tuple<std::vector<DevInspectorModel::TreeRow>, bool>
DevInspectorModel::walk(std::size_t maximum) const {
  std::vector<TreeRow> rows;
  std::vector<TreeRow> stack;
  auto base_roots = tree_->base_roots();
  auto overlay_roots = tree_->overlay_roots();
  for (auto it = overlay_roots.rbegin(); it != overlay_roots.rend(); ++it) {
    stack.push_back(TreeRow{*it, 0});
  }
  for (auto it = base_roots.rbegin(); it != base_roots.rend(); ++it) {
    stack.push_back(TreeRow{*it, 0});
  }
  while (!stack.empty()) {
    if (rows.size() >= maximum) {
      return {std::move(rows), true};
    }
    TreeRow row = stack.back();
    stack.pop_back();
    rows.push_back(row);
    for (std::size_t index = row.widget->child_count(); index > 0; --index) {
      stack.push_back(
          TreeRow{row.widget->child_widget(index - 1), row.depth + 1});
    }
  }
  return {std::move(rows), false};
}

bool DevInspectorModel::matches(const tags::Matcher *matcher,
                                const Widget &widget) const {
  if (matcher == nullptr) {
    return true;
  }
  try {
    return matcher->matches(widget);
  } catch (...) {
    return false;
  }
}

StyleViewEntry
DevInspectorModel::style_entry(const Widget &widget,
                               const nlohmann::json &state) const {
  StyleWhy why;
  why.widget_id = widget.id();
  const style::StyleEngine *engine = tree_->style_engine();
  std::string winner = "defaults";
  why.precedence.push_back(
      StyleWhyStep{"defaults", "*", true, "theme defaults apply first"});
  if (engine != nullptr) {
    const style::CompiledTheme &theme = engine->theme();
    why.theme = theme.name + " " + theme.version;
    for (const auto &[selector, style] : theme.class_rules) {
      (void)style;
      const bool applied = selector.matches(widget);
      why.precedence.push_back(
          StyleWhyStep{"theme.class", selector.normalized_text(), applied, ""});
      if (applied) {
        winner = "class " + selector.normalized_text();
      }
    }
    for (const auto &[selector, style] : theme.tag_rules) {
      (void)style;
      const bool applied = selector.matches(widget);
      why.precedence.push_back(
          StyleWhyStep{"theme.tag", selector.normalized_text(), applied, ""});
      if (applied) {
        winner = "tag " + selector.normalized_text();
      }
    }
    if (widget.instance_style() != nullptr) {
      why.precedence.push_back(
          StyleWhyStep{"inline", "", true, "widget instance style"});
      winner = "inline";
    }
  } else {
    why.theme = "none";
    why.precedence.push_back(
        StyleWhyStep{"note", "", false,
                     "no style engine wired; resolved values are defaults"});
  }
  why.winner = winner;
  if (why.precedence.size() > kMaxInspectorPrecedenceSteps) {
    why.precedence.erase(
        why.precedence.begin(),
        why.precedence.end() -
            static_cast<std::ptrdiff_t>(kMaxInspectorPrecedenceSteps));
  }
  return StyleViewEntry{std::string(widget.id()), widget.address(),
                        style_to_json(widget.resolved_style()), std::move(why)};
}

std::vector<LayoutViewEntry>
DevInspectorModel::layout_entries(std::string_view selected_id) const {
  const Widget *widget = tree_->find(selected_id);
  if (widget == nullptr) {
    return {};
  }
  const nlohmann::json state = widget->inspect();
  const nlohmann::json &frame = state.at("frame");
  const nlohmann::json &measured = state.at("measured");
  const int frame_width = state_int(frame, "width");
  const int frame_height = state_int(frame, "height");
  const int measured_width = state_int(measured, "width");
  const int measured_height = state_int(measured, "height");
  const bool too_small = state_bool(state, "too_small");
  LayoutWhy why;
  why.widget_id = std::string(selected_id);
  why.constraint_width = frame_width;
  why.constraint_height = frame_height;
  why.measured_width = measured_width;
  why.measured_height = measured_height;
  why.arranged_by = "widget-inspect";
  why.overflow = too_small ? "too-small" : "fit";
  why.source_location = "";
  why.pass_number = 0;
  why.explanation =
      "no settle-pass layout record is retained; the geometry below comes "
      "from the widget inspection state (frame " +
      std::to_string(frame_width) + "x" + std::to_string(frame_height) +
      ", measured " + std::to_string(measured_width) + "x" +
      std::to_string(measured_height) + ")";
  return {LayoutViewEntry{std::string(selected_id),
                          {{"node", selected_id},
                           {"frame", frame},
                           {"content", state.at("content")},
                           {"measured", measured},
                           {"tooSmall", too_small},
                           {"source", "widget-inspect"}},
                          std::move(why)}};
}

std::vector<ProviderViewEntry>
DevInspectorModel::provider_entries(bool &truncated) const {
  if (sources_.providers == nullptr) {
    return {};
  }
  const auto ids = sources_.providers->provider_ids();
  truncated = ids.size() > kMaxInspectorProviderEntries;
  std::vector<ProviderViewEntry> entries;
  const std::int64_t now =
      const_cast<Application *>(application_)->clock().now_ms();
  for (const auto &identifier : ids) {
    if (entries.size() >= kMaxInspectorProviderEntries) {
      break;
    }
    const data::Provider *provider = sources_.providers->lookup(identifier);
    if (provider == nullptr) {
      continue;
    }
    const data::ProviderCounters &counters = provider->counters();
    const bool stale = provider->has_good_sample() &&
                       (now - provider->last_good_timestamp_ms() > 30'000);
    entries.push_back(ProviderViewEntry{
        identifier, sources_.providers->address_of(identifier),
        data::to_string(provider->state()),
        provider->mode() == data::ProviderMode::Push ? "push" : "pull",
        counters.samples, counters.failures, counters.consecutive_failures,
        counters.restarts, stale});
  }
  return entries;
}

std::vector<BindingViewEntry>
DevInspectorModel::binding_entries(const tags::Matcher *matcher,
                                   bool &truncated) const {
  if (sources_.bindings == nullptr) {
    return {};
  }
  const auto ids = sources_.bindings->binding_ids();
  truncated = ids.size() > kMaxInspectorBindingEntries;
  std::vector<BindingViewEntry> entries;
  for (const auto &identifier : ids) {
    if (entries.size() >= kMaxInspectorBindingEntries) {
      break;
    }
    const data::Binding *binding = sources_.bindings->lookup(identifier);
    if (binding == nullptr) {
      continue;
    }
    const nlohmann::json declaration = binding->declaration().to_json();
    const auto source_it = declaration.find("source");
    const auto target_it = declaration.find("target");
    const auto widget_it = declaration.find("widget");
    const auto sensitive_it = declaration.find("sensitive");
    if (matcher != nullptr && widget_it != declaration.end() &&
        widget_it->is_string()) {
      const Widget *widget = tree_->find(widget_it->get<std::string>());
      if (widget == nullptr || !matches(matcher, *widget)) {
        continue;
      }
    }
    const auto counters = binding->counters();
    entries.push_back(BindingViewEntry{
        identifier, sources_.bindings->address_of(identifier),
        binding->enabled(), binding->reevaluation_revision(),
        binding->last_reevaluation_outcome().has_value()
            ? outcome_name(*binding->last_reevaluation_outcome())
            : std::string(),
        source_it != declaration.end() && source_it->is_string()
            ? source_it->get<std::string>()
            : std::string(),
        target_it != declaration.end() && target_it->is_string()
            ? target_it->get<std::string>()
            : std::string(),
        sensitive_it != declaration.end() && sensitive_it->is_boolean()
            ? sensitive_it->get<bool>()
            : false,
        counters.updates, counters.errors});
  }
  return entries;
}

std::tuple<std::vector<EventViewEntry>, bool>
DevInspectorModel::event_entries() const {
  nlohmann::json snapshot = nlohmann::json::object();
  if (sources_.observability != nullptr) {
    try {
      snapshot = sources_.observability->trace_snapshot();
    } catch (...) {
      snapshot = nlohmann::json::object();
    }
  }
  const auto entries_it = snapshot.find("entries");
  if (entries_it == snapshot.end() || !entries_it->is_array()) {
    return {std::vector<EventViewEntry>{}, false};
  }
  const auto &all = *entries_it;
  const bool truncated = all.size() > kMaxInspectorEventEntries;
  const std::size_t start =
      truncated ? all.size() - kMaxInspectorEventEntries : 0;
  std::vector<EventViewEntry> entries;
  for (std::size_t index = all.size(); index > start; --index) {
    const auto &raw = all[index - 1];
    if (!raw.is_object()) {
      continue;
    }
    EventViewEntry entry;
    const auto sequence = raw.find("sequence");
    const auto timestamp = raw.find("timestampMs");
    const auto trace = raw.find("traceId");
    const auto stage = raw.find("stage");
    const auto fields = raw.find("fields");
    entry.sequence = sequence != raw.end() && sequence->is_number_unsigned()
                         ? sequence->get<std::uint64_t>()
                         : 0;
    entry.timestamp_ms =
        timestamp != raw.end() && timestamp->is_number_integer()
            ? timestamp->get<std::int64_t>()
            : 0;
    entry.trace_id = trace != raw.end() && trace->is_string()
                         ? trace->get<std::string>()
                         : std::string();
    entry.stage = stage != raw.end() && stage->is_string()
                      ? stage->get<std::string>()
                      : std::string();
    entry.fields = fields != raw.end() && fields->is_object()
                       ? *fields
                       : nlohmann::json::object();
    entries.push_back(std::move(entry));
  }
  return {std::move(entries), truncated};
}

std::tuple<std::vector<InvalidationViewEntry>, bool, std::uint64_t>
DevInspectorModel::invalidation_entries() const {
  if (sources_.diagnostics == nullptr) {
    return {std::vector<InvalidationViewEntry>{}, false, 0};
  }
  nlohmann::json snapshot;
  try {
    snapshot = sources_.diagnostics->snapshot();
  } catch (...) {
    return {std::vector<InvalidationViewEntry>{}, false, 0};
  }
  const auto invalidations = snapshot.find("invalidations");
  if (invalidations == snapshot.end() || !invalidations->is_object()) {
    return {std::vector<InvalidationViewEntry>{}, false, 0};
  }
  const auto history = invalidations->find("history");
  const auto evicted = invalidations->find("evicted");
  if (history == invalidations->end() || !history->is_array()) {
    return {std::vector<InvalidationViewEntry>{}, false, 0};
  }
  const bool truncated = history->size() > kMaxInspectorInvalidationEntries;
  const std::size_t start =
      truncated ? history->size() - kMaxInspectorInvalidationEntries : 0;
  std::vector<InvalidationViewEntry> entries;
  for (std::size_t index = history->size(); index > start; --index) {
    const auto &raw = (*history)[index - 1];
    if (!raw.is_object()) {
      continue;
    }
    InvalidationViewEntry entry;
    const auto sequence = raw.find("sequence");
    const auto klass = raw.find("class");
    const auto widget_id = raw.find("widgetId");
    const auto call_site = raw.find("callSite");
    entry.sequence = sequence != raw.end() && sequence->is_number_unsigned()
                         ? sequence->get<std::uint64_t>()
                         : 0;
    entry.invalidation_class = klass != raw.end() && klass->is_string()
                                   ? klass->get<std::string>()
                                   : std::string();
    entry.widget_id = widget_id != raw.end() && widget_id->is_string()
                          ? widget_id->get<std::string>()
                          : std::string();
    entry.call_site = call_site != raw.end() && call_site->is_string()
                          ? call_site->get<std::string>()
                          : std::string();
    entries.push_back(std::move(entry));
  }
  const std::uint64_t evicted_count =
      evicted != invalidations->end() && evicted->is_number_unsigned()
          ? evicted->get<std::uint64_t>()
          : 0;
  return {std::move(entries), truncated, evicted_count};
}

InspectorSnapshot DevInspectorModel::node_views(std::string_view selected_id,
                                                std::string_view query) const {
  if (selected_id.empty()) {
    throw InspectorError("inspector selected id must be non-empty");
  }
  if (selected_id.size() > 256) {
    throw InspectorError("inspector selected id exceeds the text bound");
  }
  if (query.size() > kMaxInspectorQueryLength) {
    throw InspectorError("inspector query exceeds the query bound");
  }
  const tags::Matcher *matcher = nullptr;
  tags::CompileResult compiled;
  nlohmann::json plan = nullptr;
  if (!query.empty() && sources_.tags != nullptr) {
    std::string text(query);
    compiled = tags::compile_query(text, &sources_.tags->types());
    if (!compiled.ok() && !text.empty() && text.front() == '@') {
      compiled = tags::compile_query(text.substr(1), &sources_.tags->types());
    }
    if (!compiled.ok()) {
      throw InspectorError(text::sanitize(
          "inspector tag query is invalid: " +
          (compiled.diagnostics.empty()
               ? std::string("invalid query")
               : compiled.diagnostics.front().message)));
    }
    matcher = &compiled.matcher.value();
    try {
      const tags::QueryResult result =
          sources_.tags->query(compiled.matcher.value());
      plan = result.plan.to_json();
    } catch (...) {
      plan = nullptr;
    }
  }
  const auto [rows, truncated_tree] = walk(kMaxInspectorTreeNodes);
  std::vector<TreeNodeEntry> tree_entries;
  std::vector<TagViewEntry> tag_entries;
  std::vector<StyleViewEntry> style_entries;
  std::vector<FocusViewEntry> focus_entries;
  std::size_t matched_count = 0;
  const focus::FocusManager *focus = tree_->focus_manager();
  const std::string focused_id = focus != nullptr && focus->focused() != nullptr
                                     ? std::string(focus->focused()->id())
                                     : std::string();
  const std::size_t scope_depth = focus != nullptr ? focus->scope_depth() : 0;
  for (const TreeRow &row : rows) {
    const Widget &widget = *row.widget;
    const bool matched = matches(matcher, widget);
    if (matched) {
      ++matched_count;
    }
    nlohmann::json state;
    try {
      state = widget.inspect();
    } catch (...) {
      state = nlohmann::json::object();
    }
    std::vector<std::string> tag_names;
    std::vector<std::pair<std::string, std::string>> tag_rows;
    const auto tags_it = state.find("tags");
    if (tags_it != state.end() && tags_it->is_array()) {
      for (const auto &item : *tags_it) {
        if (!item.is_object() || !item.contains("tag")) {
          continue;
        }
        const std::string tag = item.at("tag").is_string()
                                    ? item.at("tag").get<std::string>()
                                    : std::string();
        const std::string provenance =
            item.contains("provenance") && item.at("provenance").is_string()
                ? item.at("provenance").get<std::string>()
                : std::string();
        if (tag_names.size() < 32) {
          tag_names.push_back(tag);
          tag_rows.emplace_back(tag, provenance);
        }
      }
    }
    tree_entries.push_back(
        TreeNodeEntry{std::string(widget.id()), std::string(widget.type_name()),
                      row.depth, widget.address(),
                      state_text(state, "lifecycle").empty()
                          ? std::string(to_string(widget.lifecycle()))
                          : state_text(state, "lifecycle"),
                      state_text(state, "visibility").empty()
                          ? std::string(to_string(widget.visibility()))
                          : state_text(state, "visibility"),
                      std::move(tag_names), widget.id() == focused_id});
    tag_entries.push_back(TagViewEntry{std::string(widget.id()),
                                       widget.address(), std::move(tag_rows),
                                       matched});
    if (widget.id() == selected_id) {
      style_entries.push_back(style_entry(widget, state));
      focus_entries.push_back(
          FocusViewEntry{std::string(widget.id()), widget.address(),
                         state_bool(state, "focusable"),
                         static_cast<int>(state_int(state, "tab_index")),
                         widget.id() == focused_id, scope_depth});
    }
  }
  bool providers_truncated = false;
  auto provider_rows = provider_entries(providers_truncated);
  bool bindings_truncated = false;
  auto binding_rows = binding_entries(matcher, bindings_truncated);
  auto [event_rows, events_truncated] = event_entries();
  auto [invalidation_rows, invalidations_truncated, evicted] =
      invalidation_entries();

  // The tags view's telemetry lane (TAG-026): the bounded overlay labels of
  // the tag-telemetry projection. An absent engine or a failing/degenerate
  // read projects as the truthfully-empty lane, matching the degraded-source
  // posture of the other optional sections.
  std::vector<std::string> telemetry_labels;
  std::uint64_t telemetry_labels_omitted = 0;
  if (sources_.telemetry != nullptr) {
    try {
      const nlohmann::json summary =
          observability::projection_summary(sources_.telemetry->snapshot());
      const auto labels_it = summary.find("overlay_labels");
      const auto omitted_it = summary.find("overlay_labels_omitted");
      if (labels_it != summary.end() && labels_it->is_array() &&
          omitted_it != summary.end() && omitted_it->is_number_unsigned()) {
        telemetry_labels_omitted = omitted_it->get<std::uint64_t>();
        for (const auto &label : *labels_it) {
          if (!label.is_string()) {
            telemetry_labels.clear();
            telemetry_labels_omitted = 0;
            break;
          }
          telemetry_labels.push_back(label.get<std::string>());
        }
        if (telemetry_labels.size() > kMaxInspectorTelemetryLabels) {
          telemetry_labels.resize(kMaxInspectorTelemetryLabels);
        }
      }
    } catch (...) {
      telemetry_labels.clear();
      telemetry_labels_omitted = 0;
    }
  }

  InspectorSnapshot snapshot;
  snapshot.selected_id = std::string(selected_id);
  snapshot.query = std::string(query);
  snapshot.truncated = truncated_tree || providers_truncated ||
                       bindings_truncated || events_truncated ||
                       invalidations_truncated;
  snapshot.tree = std::move(tree_entries);
  snapshot.tags = std::move(tag_entries);
  snapshot.query_plan = std::move(plan);
  snapshot.styles = std::move(style_entries);
  snapshot.layout = layout_entries(selected_id);
  snapshot.focus = std::move(focus_entries);
  snapshot.providers = std::move(provider_rows);
  snapshot.bindings = std::move(binding_rows);
  snapshot.events = std::move(event_rows);
  snapshot.invalidations = std::move(invalidation_rows);
  snapshot.invalidations_evicted = evicted;
  snapshot.telemetry_labels = std::move(telemetry_labels);
  snapshot.telemetry_labels_omitted = telemetry_labels_omitted;
  snapshot.counters = {
      {"mountedWidgets", rows.size()},
      {"matchedNodes", matched_count},
      {"overlays", tree_->overlay_roots().size()},
  };
  return snapshot;
}

HitTestSelection DevInspectorModel::hit_test(const Point &point) const {
  std::vector<const events::Node *> combined;
  for (const Widget *root : tree_->base_roots()) {
    combined.push_back(root);
  }
  for (const Widget *root : tree_->overlay_roots()) {
    combined.push_back(root);
  }
  const events::HitResult result = events::hit_test(combined, point);
  if (result.target == nullptr) {
    return HitTestSelection{false, "miss", "", {}, {}};
  }
  const std::string target_id(result.target->id());
  bool overlay = false;
  for (const Widget *root : tree_->overlay_roots()) {
    if (root->id() == target_id) {
      overlay = true;
      break;
    }
  }
  HitTestSelection selection;
  selection.hit = true;
  selection.origin = overlay ? "overlay" : "base";
  selection.widget_id = target_id;
  selection.address = result.target->address();
  for (const events::Node *node : result.chain) {
    if (selection.chain.size() >= 64) {
      break;
    }
    selection.chain.emplace_back(node->id());
  }
  return selection;
}

std::vector<OversightRecord> DevInspectorModel::oversight_records() const {
  if (sources_.audit == nullptr) {
    return {};
  }
  std::vector<OversightRecord> entries;
  for (const AuditRecord &record :
       sources_.audit->tail(kMaxInspectorOversightRecords)) {
    entries.push_back(OversightRecord{
        record.record_id, record.timestamp, record.session_id, record.event,
        record.operation.value_or(""), record.target.value_or(""),
        record.status, record.error_code.value_or("")});
  }
  return entries;
}

std::vector<SessionOversightEntry> DevInspectorModel::oversight_sessions(
    const std::vector<OversightRecord> &records) const {
  if (sources_.sessions == nullptr) {
    return {};
  }
  std::vector<SessionOversightEntry> entries;
  const auto identifiers = sources_.sessions->identifiers();
  for (const auto &identifier : identifiers) {
    if (entries.size() >= kMaxInspectorSessions) {
      break;
    }
    const auto record = sources_.sessions->find(identifier);
    if (!record.has_value()) {
      continue;
    }
    std::size_t pending = 0;
    std::size_t request_count = 0;
    std::size_t failure_count = 0;
    if (sources_.approvals != nullptr) {
      for (const auto &approval_id : sources_.approvals->identifiers()) {
        const auto approval = sources_.approvals->find(approval_id);
        if (approval.has_value() &&
            approval->request.session_id == identifier &&
            !approval->verdict.has_value()) {
          ++pending;
        }
      }
    }
    for (const OversightRecord &entry : records) {
      if (entry.session_id != identifier) {
        continue;
      }
      ++request_count;
      if (!entry.error_code.empty()) {
        ++failure_count;
      }
    }
    std::vector<std::string> versions;
    std::vector<std::pair<std::string, std::string>> grants;
    for (const auto &version : record->negotiated_versions) {
      versions.push_back(version);
    }
    for (const auto &grant : record->grants) {
      grants.emplace_back(to_string(grant.identifier), grant.qualifier);
    }
    entries.push_back(SessionOversightEntry{
        identifier, record->address, to_string(record->adapter),
        to_string(record->state), record->identity.name, std::move(versions),
        std::move(grants), pending, request_count, failure_count});
  }
  return entries;
}

ControlDispatcherCounters DevInspectorModel::dispatcher_counters() const {
  if (sources_.counters_provider == nullptr) {
    return ControlDispatcherCounters{};
  }
  try {
    return sources_.counters_provider();
  } catch (...) {
    return ControlDispatcherCounters{};
  }
}

InspectorSnapshot DevInspectorModel::session_oversight() const {
  const auto records = oversight_records();
  auto sessions = oversight_sessions(records);
  const ControlDispatcherCounters counters = dispatcher_counters();

  InspectorSnapshot snapshot;
  snapshot.truncated = false;
  snapshot.oversight_sessions = std::move(sessions);
  snapshot.oversight_records = records;
  std::uint64_t pending = 0;
  if (sources_.approvals != nullptr) {
    for (const auto &approval_id : sources_.approvals->identifiers()) {
      const auto approval = sources_.approvals->find(approval_id);
      if (approval.has_value() && !approval->verdict.has_value()) {
        ++pending;
      }
    }
  }
  snapshot.oversight_totals = {
      {"sessions", sources_.sessions != nullptr
                       ? sources_.sessions->identifiers().size()
                       : 0},
      {"pendingApprovals", pending},
      {"activeSubscriptions", counters.active_subscriptions},
      {"watchEvents", counters.watch_events},
      {"consentRequired", counters.consent_required},
  };
  snapshot.counters = {
      {"accepted", counters.accepted},
      {"rejected", counters.rejected},
      {"completed", counters.completed},
      {"failed", counters.failed},
      {"activeSubscriptions", counters.active_subscriptions},
      {"watchEvents", counters.watch_events},
      {"watchEventsCoalesced", counters.watch_events_coalesced},
      {"consentRequired", counters.consent_required},
      {"consentDenied", counters.consent_denied},
      {"activeParked", counters.active_parked},
  };
  return snapshot;
}

std::string inspector_summary(const InspectorSnapshot &snapshot) {
  std::string summary = "dev-inspector ";
  summary += snapshot.selected_id.empty() ? "-" : snapshot.selected_id;
  summary += " [" + std::to_string(snapshot.tree.size()) + " tree; " +
             std::to_string(snapshot.bindings.size()) + " bindings; " +
             std::to_string(snapshot.oversight_sessions.size()) + " sessions]";
  if (summary.size() > 1024) {
    summary.resize(1024);
  }
  return summary;
}

} // namespace avui::control
