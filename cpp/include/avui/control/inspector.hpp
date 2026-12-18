// Nine-view live developer inspector projections (AVUI-OBS-011..014) and
// session oversight (AVUI-CTL-024) — the C++ realization of [file 13
// §14.4.2] and [file 10 §11.8.1].
//
// One schema-versioned, bounded projection model over the live application:
// tree, tags (with live-index query plans), styles (with precedence-chain
// why-explanations), layout (with constraint why-explanations), focus
// (scopes/tab order), providers (health per AVUI-OBS-009), bindings (graph,
// quality, errors — value metadata without secrets), events (the bounded
// trace/correlation buffer), and invalidations (the bounded AVUI-OBS-010
// history). Every read is a pure writer-side projection over the same public
// registries the control-plane resolver serves, so the in-app inspector
// widget, the semantic tree, and headless `get` reads stay consistent by
// construction — there is no privileged introspection channel (AVUI-OBS-014,
// AVUI-CTL-011).
//
// Every view is bounded with a visible truncation flag; absent optional
// sources project as truthfully-empty sections, never as hidden failures.

#ifndef AVUI_CONTROL_INSPECTOR_HPP_INCLUDED
#define AVUI_CONTROL_INSPECTOR_HPP_INCLUDED

#include <avui/core/address.hpp>
#include <avui/core/error.hpp>
#include <avui/core/geometry.hpp>
#include <avui/core/persistence.hpp>

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui {
class Application;
class Widget;
class WidgetTree;

namespace data {
class BindingEngine;
class ModelRegistry;
class ProviderManager;
} // namespace data

namespace observability {
class ObservabilitySession;
class TagTelemetryEngine;
} // namespace observability

namespace runtime {
class RuntimeDiagnostics;
} // namespace runtime

namespace tags {
class Matcher;
class TagIndex;
} // namespace tags

namespace control {

class ApprovalRegistry;
class AuditLog;
struct AuditRecord;
struct ControlDispatcherCounters;
class SessionRegistry;

inline constexpr const char *kInspectorSchema = "avui.inspector/v1";

inline constexpr std::size_t kMaxInspectorTreeNodes = 2048;
inline constexpr std::size_t kMaxInspectorTagEntries = 512;
inline constexpr std::size_t kMaxInspectorLayoutRecords = 256;
inline constexpr std::size_t kMaxInspectorFocusNodes = 512;
inline constexpr std::size_t kMaxInspectorProviderEntries = 256;
inline constexpr std::size_t kMaxInspectorBindingEntries = 256;
inline constexpr std::size_t kMaxInspectorEventEntries = 240;
inline constexpr std::size_t kMaxInspectorInvalidationEntries = 1024;
inline constexpr std::size_t kMaxInspectorOversightRecords = 100;
inline constexpr std::size_t kMaxInspectorSessions = 64;
inline constexpr std::size_t kMaxInspectorQueryLength = 256;
inline constexpr std::size_t kMaxInspectorPrecedenceSteps = 32;
// The telemetry lane reuses the projection's closed bounds (TAG-026).
inline constexpr std::size_t kMaxInspectorTelemetryLabels = 16;
inline constexpr std::size_t kMaxInspectorTelemetryLabelBytes = 96;

class InspectorError : public Error {
public:
  explicit InspectorError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            return options;
        }()) {}
};

struct StyleWhyStep {
  std::string origin;
  std::string selector;
  bool applied = false;
  std::string note;

  nlohmann::json to_json() const;
};

struct StyleWhy {
  std::string widget_id;
  std::string theme;
  std::string winner;
  std::vector<StyleWhyStep> precedence;

  nlohmann::json to_json() const;
};

struct LayoutWhy {
  std::string widget_id;
  int constraint_width = 0;
  int constraint_height = 0;
  int measured_width = 0;
  int measured_height = 0;
  std::string arranged_by;
  std::string overflow;
  std::string source_location;
  int pass_number = 0;
  std::string explanation;

  nlohmann::json to_json() const;
};

struct TreeNodeEntry {
  std::string identifier;
  std::string widget_type;
  std::size_t depth = 0;
  std::string address;
  std::string lifecycle;
  std::string visibility;
  std::vector<std::string> tags;
  bool focused = false;

  nlohmann::json to_json() const;
};

struct TagViewEntry {
  std::string identifier;
  std::string address;
  std::vector<std::pair<std::string, std::string>> tags; // (tag, provenance)
  bool matched = false;

  nlohmann::json to_json() const;
};

struct StyleViewEntry {
  std::string identifier;
  std::string address;
  nlohmann::json resolved_style;
  StyleWhy why;

  nlohmann::json to_json() const;
};

struct LayoutViewEntry {
  std::string identifier;
  nlohmann::json record;
  std::optional<LayoutWhy> why;

  nlohmann::json to_json() const;
};

struct FocusViewEntry {
  std::string identifier;
  std::string address;
  bool focusable = false;
  int tab_index = 0;
  bool focused = false;
  std::size_t scope_depth = 0;

  nlohmann::json to_json() const;
};

struct ProviderViewEntry {
  std::string identifier;
  std::string address;
  std::string status;
  std::string mode;
  std::uint64_t samples = 0;
  std::uint64_t failures = 0;
  std::uint64_t consecutive_failures = 0;
  std::uint64_t restarts = 0;
  bool stale = false;

  nlohmann::json to_json() const;
};

struct BindingViewEntry {
  std::string identifier;
  std::string address;
  bool enabled = false;
  std::uint64_t revision = 0;
  std::string outcome;
  std::string source;
  std::string target;
  bool sensitive = false;
  std::uint64_t updates = 0;
  std::uint64_t errors = 0;

  nlohmann::json to_json() const;
};

struct EventViewEntry {
  std::uint64_t sequence = 0;
  std::int64_t timestamp_ms = 0;
  std::string trace_id;
  std::string stage;
  nlohmann::json fields;

  nlohmann::json to_json() const;
};

struct InvalidationViewEntry {
  std::uint64_t sequence = 0;
  std::string invalidation_class;
  std::string widget_id;
  std::string call_site;

  nlohmann::json to_json() const;
};

struct HitTestSelection {
  bool hit = false;
  std::string origin; // "miss" | "base" | "overlay"
  std::string widget_id;
  std::string address;
  std::vector<std::string> chain;

  nlohmann::json to_json() const;
};

struct OversightRecord {
  std::string record_id;
  std::string timestamp;
  std::string session_id;
  std::string event;
  std::string operation;
  std::string target;
  std::string status;
  std::string error_code;

  nlohmann::json to_json() const;
};

struct SessionOversightEntry {
  std::string identifier;
  std::string address;
  std::string adapter;
  std::string state;
  std::string identity_name;
  std::vector<std::string> negotiated_versions;
  std::vector<std::pair<std::string, std::string>> grants;
  std::size_t pending_approvals = 0;
  std::size_t recent_requests = 0;
  std::size_t recent_failures = 0;

  nlohmann::json to_json() const;
};

struct InspectorSnapshot {
  std::string selected_id;
  std::string query;
  bool truncated = false;
  std::vector<TreeNodeEntry> tree;
  std::vector<TagViewEntry> tags;
  nlohmann::json query_plan; // null when absent
  std::vector<StyleViewEntry> styles;
  std::vector<LayoutViewEntry> layout;
  std::vector<FocusViewEntry> focus;
  std::vector<ProviderViewEntry> providers;
  std::vector<BindingViewEntry> bindings;
  std::vector<EventViewEntry> events;
  std::vector<InvalidationViewEntry> invalidations;
  std::uint64_t invalidations_evicted = 0;
  // The tags view's telemetry lane: bounded overlay labels of the tag
  // telemetry projection (AVUI-TAG-026) with a visible omission counter.
  std::vector<std::string> telemetry_labels;
  std::uint64_t telemetry_labels_omitted = 0;
  std::vector<SessionOversightEntry> oversight_sessions;
  std::vector<OversightRecord> oversight_records;
  std::map<std::string, std::uint64_t> oversight_totals;
  std::map<std::string, std::uint64_t> counters;

  void validate() const;
  nlohmann::json to_json() const;
};

// Non-owning sources for the projection model; every pointer may be null and
// the corresponding section projects as truthfully empty.
struct DevInspectorSources {
  data::ProviderManager *providers = nullptr;
  data::ModelRegistry *models = nullptr;
  data::BindingEngine *bindings = nullptr;
  tags::TagIndex *tags = nullptr;
  runtime::RuntimeDiagnostics *diagnostics = nullptr;
  observability::ObservabilitySession *observability = nullptr;
  const observability::TagTelemetryEngine *telemetry = nullptr;
  AuditLog *audit = nullptr;
  SessionRegistry *sessions = nullptr;
  ApprovalRegistry *approvals = nullptr;
  std::function<ControlDispatcherCounters()> counters_provider;
};

// Pure nine-view + oversight projection over the live application. All
// methods run on the application writer (or with the runtime quiescent),
// exactly like the existing inspect surfaces, and never mutate state.
class DevInspectorModel {
public:
  DevInspectorModel(const Application &application, const WidgetTree &tree,
                    DevInspectorSources sources = {});

  InspectorSnapshot node_views(std::string_view selected_id,
                               std::string_view query = "") const;
  InspectorSnapshot session_oversight() const;
  HitTestSelection hit_test(const Point &point) const;

private:
  struct TreeRow {
    const Widget *widget;
    std::size_t depth;
  };

  std::vector<const Widget *> roots() const;
  std::tuple<std::vector<TreeRow>, bool> walk(std::size_t maximum) const;
  bool matches(const tags::Matcher *matcher, const Widget &widget) const;
  StyleViewEntry style_entry(const Widget &widget,
                             const nlohmann::json &state) const;
  std::vector<LayoutViewEntry>
  layout_entries(std::string_view selected_id) const;
  std::vector<ProviderViewEntry> provider_entries(bool &truncated) const;
  std::vector<BindingViewEntry> binding_entries(const tags::Matcher *matcher,
                                                bool &truncated) const;
  std::tuple<std::vector<EventViewEntry>, bool> event_entries() const;
  std::tuple<std::vector<InvalidationViewEntry>, bool, std::uint64_t>
  invalidation_entries() const;
  std::vector<OversightRecord> oversight_records() const;
  std::vector<SessionOversightEntry>
  oversight_sessions(const std::vector<OversightRecord> &records) const;
  ControlDispatcherCounters dispatcher_counters() const;

  const Application *application_;
  const WidgetTree *tree_;
  DevInspectorSources sources_;
};

std::string inspector_summary(const InspectorSnapshot &snapshot);

} // namespace control
} // namespace avui

#endif // AVUI_CONTROL_INSPECTOR_HPP_INCLUDED
