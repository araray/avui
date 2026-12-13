#include <avui/runtime/diagnostics.hpp>

#include <algorithm>
#include <cctype>
#include <stdexcept>
#include <utility>

#include <avui/data/provider.hpp>
#include <avui/observability/session.hpp>

namespace avui::runtime {

namespace {

const char *scope_kind_name(ScopeKind kind) noexcept {
  // Lowercase schema spellings (identical to the Python ScopeKind values).
  switch (kind) {
  case ScopeKind::Application:
    return "application";
  case ScopeKind::View:
    return "view";
  case ScopeKind::Widget:
    return "widget";
  case ScopeKind::Provider:
    return "provider";
  case ScopeKind::Command:
    return "command";
  case ScopeKind::Binding:
    return "binding";
  }
  return "application";
}

std::string to_lower_ascii(std::string_view value) {
  std::string normalized(value);
  std::transform(
      normalized.begin(), normalized.end(), normalized.begin(),
      [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
  return normalized;
}

} // namespace

const std::vector<std::string> &invalidation_classes() {
  // The closed `class` dimension of the one metric registry
  // (AVUI-OBS-002) — identical to the Python realization.
  static const std::vector<std::string> kClasses = [] {
    const auto &closed = observability::closed_dimension_values();
    const auto found = closed.find("class");
    if (found == closed.end()) {
      throw std::logic_error(
          "observability metric catalog is missing the class taxonomy");
    }
    return found->second;
  }();
  return kClasses;
}

std::string bounded_diagnostics_text(std::string_view value,
                                     std::size_t maximum) {
  if (value.find('\0') != std::string_view::npos) {
    throw observability::ObservabilityError(
        "diagnostics text must not contain NUL");
  }
  return observability::sanitize_single_line(value, maximum, "text");
}

InvalidationDiagnostics::InvalidationDiagnostics(std::size_t capacity)
    : capacity_(capacity) {
  if (capacity == 0 || capacity > kMaxInvalidationHistory) {
    throw observability::ObservabilityError(
        "invalidation history capacity is outside the closed domain");
  }
  for (const std::string &name : invalidation_classes()) {
    counts_.emplace(name, 0);
  }
}

void InvalidationDiagnostics::record(std::string_view invalidation_class,
                                     std::optional<std::string> widget_id,
                                     std::optional<std::string> call_site) {
  const std::string normalized = to_lower_ascii(invalidation_class);
  const auto count = counts_.find(normalized);
  if (count == counts_.end()) {
    throw observability::ObservabilityError(
        "invalidation class is outside the closed taxonomy");
  }
  ++sequence_;
  ++count->second;
  nlohmann::json entry = {{"class", normalized},
                          {"sequence", sequence_},
                          {"widgetId", nullptr},
                          {"callSite", nullptr}};
  if (widget_id.has_value()) {
    entry["widgetId"] =
        bounded_diagnostics_text(*widget_id, kMaxDiagnosticsTextBytes);
  }
  if (call_site.has_value()) {
    entry["callSite"] = bounded_diagnostics_text(*call_site, kMaxCallSiteBytes);
  }
  history_.push_back(std::move(entry));
  if (history_.size() > capacity_) {
    history_.pop_front();
    ++evicted_;
  }
}

nlohmann::json InvalidationDiagnostics::snapshot() const {
  nlohmann::json counts = nlohmann::json::object();
  for (const auto &[name, total] : counts_) {
    counts[name] = total;
  }
  nlohmann::json history = nlohmann::json::array();
  for (const nlohmann::json &entry : history_) {
    history.push_back(entry);
  }
  return {{"capacity", capacity_},
          {"evicted", evicted_},
          {"countsByClass", std::move(counts)},
          {"history", std::move(history)}};
}

RuntimeDiagnostics::RuntimeDiagnostics(
    Application &application, ViewWorkerSupervisor *workers,
    data::ProviderManager *providers,
    observability::ObservabilitySession *observability,
    InvalidationDiagnostics *invalidations)
    : application_(application), worker_supervisor_(workers),
      provider_manager_(providers), observability_(observability),
      invalidations_(invalidations) {
  observer_id_ = application_.add_lifecycle_observer(
      [this](const LifecycleNotification &note) { note_lifecycle(note); });
}

RuntimeDiagnostics::~RuntimeDiagnostics() {
  application_.remove_lifecycle_observer(observer_id_);
}

void RuntimeDiagnostics::note_lifecycle(
    const LifecycleNotification &notification) {
  ++lifecycle_sequence_;
  nlohmann::json entry = {
      {"from", to_string(notification.from)},
      {"to", to_string(notification.to)},
      {"reason",
       bounded_diagnostics_text(notification.reason, kMaxDiagnosticsTextBytes)},
      {"sequence", notification.sequence},
      {"observedSequence", lifecycle_sequence_}};
  lifecycle_history_.push_back(std::move(entry));
  if (lifecycle_history_.size() > kMaxLifecycleHistory) {
    lifecycle_history_.pop_front();
    ++lifecycle_evicted_;
  }
}

void RuntimeDiagnostics::note_widget_invalidation(
    std::string_view invalidation_class, std::string_view widget_id) {
  if (invalidations_ == nullptr) {
    return;
  }
  invalidations_->record(invalidation_class, std::string(widget_id));
  if (observability_ == nullptr) {
    return;
  }
  try {
    observability_->record_counter(
        "avui.invalidation.count", 1,
        {{"class", to_lower_ascii(invalidation_class)}, {"source", "widget"}});
  } catch (const observability::ObservabilityClosedError &) {
    ++collection_failures_;
  }
}

void RuntimeDiagnostics::collect_frame_metrics(
    const render::FrameMetrics &metrics) {
  if (observability_ == nullptr) {
    throw observability::ObservabilityError(
        "frame metrics collection requires an observability session");
  }
  // The five closed observability stages fold the pipeline's
  // measure/arrange pair into the layout stage; the invalidation, compose,
  // cursor, and metrics bookkeeping stages are not part of Table 14.20.
  const std::map<std::string, std::int64_t> stages = {
      {"style", metrics.stages.style_ms},
      {"layout", metrics.stages.measure_ms + metrics.stages.arrange_ms},
      {"paint", metrics.stages.paint_ms},
      {"diff", metrics.stages.diff_ms},
      {"commit", metrics.stages.commit_ms}};
  nlohmann::json durations = nlohmann::json::object();
  std::int64_t total = 0;
  for (const auto &[stage, value] : stages) {
    durations[stage] = value;
    total += value;
  }
  try {
    observability_->record_frame(durations, metrics.cells_written,
                                 metrics.damage_rects);
    observability_->record_counter("avui.frames.count", 1);
    observability_->record_histogram("avui.frames.duration", total);
    for (const auto &[stage, value] : stages) {
      observability_->record_histogram("avui.frames.stage." + stage, value);
    }
    observability_->record_histogram("avui.frames.changed_cells",
                                     metrics.cells_written);
    observability_->record_histogram("avui.frames.damage_regions",
                                     metrics.damage_rects);
  } catch (const observability::ObservabilityClosedError &) {
    ++collection_failures_;
  }
}

void RuntimeDiagnostics::emit_runtime_metrics() {
  if (observability_ == nullptr) {
    throw observability::ObservabilityError(
        "runtime metric emission requires an observability session");
  }
  try {
    Queue &queue = application_.queue();
    const std::pair<const char *, Lane> lanes[] = {
        {"lifecycle", Lane::Lifecycle},
        {"input", Lane::Input},
        {"provider", Lane::Provider},
        {"timer", Lane::Timer},
        {"internal", Lane::Internal}};
    for (const auto &[name, lane] : lanes) {
      const QueueCounters counters = queue.counters(lane);
      const std::array<std::uint64_t, 5> current = {
          counters.accepted, counters.coalesced, counters.dropped,
          counters.missed, counters.overflow_collapsed};
      const auto previous = last_queue_counters_.find(lane);
      const bool has_previous = previous != last_queue_counters_.end();
      const auto delta = [&](std::size_t index) -> std::uint64_t {
        if (!has_previous) {
          return current[index];
        }
        return current[index] > previous->second[index]
                   ? current[index] - previous->second[index]
                   : 0;
      };
      observability_->record_gauge("avui.queue.depth",
                                   static_cast<std::int64_t>(queue.depth(lane)),
                                   {{"lane", name}});
      observability_->record_counter("avui.queue.accepted", delta(0),
                                     {{"lane", name}});
      observability_->record_counter("avui.queue.coalesced", delta(1),
                                     {{"lane", name}});
      observability_->record_counter("avui.queue.dropped", delta(2),
                                     {{"lane", name}});
      observability_->record_counter("avui.queue.missed", delta(3),
                                     {{"lane", name}});
      observability_->record_counter("avui.queue.overflow_collapsed", delta(4),
                                     {{"lane", name}});
      last_queue_counters_[lane] = current;
    }
    bool truncated = false;
    const auto census = scope_census(truncated);
    std::uint64_t active = 0;
    if (const auto found = census.second.find("active");
        found != census.second.end()) {
      active = found->second;
    }
    observability_->record_gauge("avui.tasks.count",
                                 static_cast<std::int64_t>(active));
  } catch (const observability::ObservabilityClosedError &) {
    ++collection_failures_;
  }
}

std::pair<std::map<std::string, std::uint64_t>,
          std::map<std::string, std::uint64_t>>
RuntimeDiagnostics::scope_census(bool &truncated) const {
  std::map<std::string, std::uint64_t> census = {
      {"application", 0}, {"binding", 0}, {"command", 0},
      {"provider", 0},    {"view", 0},    {"widget", 0}};
  std::map<std::string, std::uint64_t> tasks = {
      {"active", 0}, {"cancelled", 0}, {"completed", 0},
      {"failed", 0}, {"forced", 0},    {"timers", 0}};
  std::size_t nodes = 0;
  std::vector<std::pair<const Scope *, std::size_t>> stack;
  stack.emplace_back(&application_.root_scope(), 0);
  while (!stack.empty()) {
    const auto [scope, depth] = stack.back();
    stack.pop_back();
    if (depth > kScopeWalkMaxDepth || nodes >= kScopeWalkMaxNodes) {
      truncated = true;
      continue;
    }
    ++nodes;
    ++census[scope_kind_name(scope->kind())];
    // C++ has no scoped async task groups; the Python-only counters stay
    // zero here so the shared fixture stays byte-identical.
    for (const Scope *child : scope->children()) {
      stack.emplace_back(child, depth + 1);
    }
  }
  return {std::move(census), std::move(tasks)};
}

nlohmann::json RuntimeDiagnostics::view_entries() const {
  const ViewRegistry &registry = application_.views();
  nlohmann::json views = nlohmann::json::array();
  std::vector<std::string> ids = registry.ids();
  std::sort(ids.begin(), ids.end());
  for (const std::string &view_id : ids) {
    nlohmann::json history = nlohmann::json::array();
    for (const ViewTransition &transition :
         registry.transition_history(view_id)) {
      history.push_back(
          {{"from", to_string(transition.from)},
           {"to", to_string(transition.to)},
           {"reason", bounded_diagnostics_text(transition.reason,
                                               kMaxDiagnosticsTextBytes)},
           {"sequence", transition.sequence},
           {"tsMs", transition.ts_ms}});
    }
    views.push_back(
        {{"id", bounded_diagnostics_text(view_id, kMaxDiagnosticsTextBytes)},
         {"state", to_string(registry.state(view_id))},
         {"availability", to_string(registry.availability(view_id))},
         {"stale", registry.stale(view_id)},
         {"history", std::move(history)}});
  }
  return views;
}

nlohmann::json RuntimeDiagnostics::provider_section() const {
  if (provider_manager_ == nullptr) {
    return nullptr;
  }
  const std::int64_t now = application_.clock().now_ms();
  nlohmann::json providers = nlohmann::json::array();
  for (const std::string &provider_id : provider_manager_->provider_ids()) {
    const data::Provider *provider = provider_manager_->lookup(provider_id);
    if (provider == nullptr) {
      continue;
    }
    const data::ProviderCounters &counters = provider->counters();
    const std::int64_t stale_ms =
        provider->has_good_sample()
            ? std::max<std::int64_t>(0,
                                     now - provider->last_good_timestamp_ms())
            : -1;
    providers.push_back(
        {{"id",
          bounded_diagnostics_text(provider_id, kMaxDiagnosticsTextBytes)},
         {"state", data::json_spelling(provider->state())},
         {"latencyMs", provider->last_poll_duration_ms().has_value()
                           ? nlohmann::json(*provider->last_poll_duration_ms())
                           : nlohmann::json(nullptr)},
         {"staleMs", provider->has_good_sample() ? nlohmann::json(stale_ms)
                                                 : nlohmann::json(nullptr)},
         {"staleAfterMs",
          provider->config().stale_after_ms.has_value()
              ? nlohmann::json(*provider->config().stale_after_ms)
              : nlohmann::json(nullptr)},
         {"samples", counters.samples},
         {"dropped", counters.dropped},
         {"malformed", counters.malformed},
         {"failures", counters.failures},
         {"restarts", counters.restarts},
         {"consecutiveFailures", counters.consecutive_failures}});
  }
  const data::ProviderManagerCounters &raw = provider_manager_->counters();
  return {{"closed", provider_manager_->closed()},
          {"providers", std::move(providers)},
          {"counters",
           {{"sampleQueueRejected", raw.sample_queue_rejected},
            {"stateQueueRejected", raw.state_queue_rejected},
            {"sampleRecovered", raw.sample_recovered},
            {"stateRecovered", raw.state_recovered},
            {"orderedDropped", raw.ordered_dropped},
            {"stateDropped", raw.state_dropped},
            {"flowPauses", raw.flow_pauses},
            {"flowResumes", raw.flow_resumes},
            {"flowDeferred", raw.flow_deferred},
            {"sampleCallbackFailures", raw.sample_callback_failures},
            {"stateCallbackFailures", raw.state_callback_failures},
            {"stateObserverFailures", raw.state_observer_failures}}}};
}

nlohmann::json RuntimeDiagnostics::worker_section() const {
  if (worker_supervisor_ == nullptr) {
    return nullptr;
  }
  const nlohmann::json report = worker_supervisor_->inspect();
  std::vector<nlohmann::json> workers;
  for (const nlohmann::json &worker : report["workers"]) {
    workers.push_back(
        {{"viewId", bounded_diagnostics_text(worker["view"].get<std::string>(),
                                             kMaxDiagnosticsTextBytes)},
         {"status", worker["status"]},
         {"missedHeartbeats", worker["missed_heartbeats"]},
         {"restartAttempts", worker["restart_attempts"]},
         {"nextRestartMs", worker["next_restart_ms"]},
         {"heartbeatAgeMs", worker["heartbeat_age_ms"]},
         {"lastFailure",
          bounded_diagnostics_text(worker["last_failure"].get<std::string>(),
                                   kMaxDiagnosticsTextBytes)}});
  }
  std::sort(workers.begin(), workers.end(),
            [](const nlohmann::json &a, const nlohmann::json &b) {
              return a["viewId"].get<std::string>() <
                     b["viewId"].get<std::string>();
            });
  return {
      {"runId", bounded_diagnostics_text(report["run_id"].get<std::string>(),
                                         kMaxDiagnosticsTextBytes)},
      {"shuttingDown", report["shutting_down"]},
      {"workers", std::move(workers)}};
}

nlohmann::json RuntimeDiagnostics::worker_census_section() const {
  WidgetWorkerFacility &facility = application_.widget_workers();
  const nlohmann::json widget_section = facility.worker_census();
  const std::size_t widget_live = facility.live_worker_count();
  return {{"bound", kWorkerCensusBound},
          {"truncated", widget_live > kWorkerCensusBound},
          {"total", widget_live},
          {"applicationWorkers", nlohmann::json(nullptr)},
          {"widgetWorkers", widget_section}};
}

nlohmann::json RuntimeDiagnostics::snapshot() const {
  Queue &queue = application_.queue();
  nlohmann::json lanes = nlohmann::json::object();
  const std::pair<const char *, Lane> lane_list[] = {
      {"lifecycle", Lane::Lifecycle},
      {"input", Lane::Input},
      {"provider", Lane::Provider},
      {"timer", Lane::Timer},
      {"internal", Lane::Internal}};
  for (const auto &[name, lane] : lane_list) {
    const QueueCounters counters = queue.counters(lane);
    lanes[name] = {{"accepted", counters.accepted},
                   {"coalesced", counters.coalesced},
                   {"depth", queue.depth(lane)},
                   {"dropped", counters.dropped},
                   {"missed", counters.missed},
                   {"overflowCollapsed", counters.overflow_collapsed}};
  }
  bool truncated = false;
  const auto [census, tasks] = scope_census(truncated);
  nlohmann::json lifecycle = nlohmann::json::array();
  for (const nlohmann::json &entry : lifecycle_history_) {
    lifecycle.push_back(entry);
  }
  nlohmann::json document = {
      {"schema", kRuntimeDiagnosticsSchema},
      {"generatedMs", application_.clock().now_ms()},
      {"application",
       {{"appId", bounded_diagnostics_text(application_.app_id(),
                                           kMaxDiagnosticsTextBytes)},
        {"state", to_string(application_.state())},
        {"shutdownReason",
         bounded_diagnostics_text(application_.shutdown_reason(),
                                  kMaxDiagnosticsTextBytes)},
        {"lifecycleHistory", std::move(lifecycle)},
        {"lifecycleHistoryEvicted", lifecycle_evicted_}}},
      {"queue",
       {{"lanes", std::move(lanes)},
        {"totalDepth", queue.total_depth()},
        {"shutdownAdmission", queue.shutdown_admission()},
        {"runtimeSuspended", queue.runtime_suspended()}}},
      {"scheduler",
       {{"timers", application_.scheduler().pending_count()},
        {"nextDeadlineMs", application_.scheduler().next_deadline_ms()}}},
      {"scopes",
       {{"census", census}, {"tasks", tasks}, {"walkTruncated", truncated}}},
      {"views", view_entries()},
      {"providerManager", provider_section()},
      {"workers", worker_section()},
      {"workerCensus", worker_census_section()},
      {"invalidations", invalidations_ != nullptr ? invalidations_->snapshot()
                                                  : nlohmann::json(nullptr)},
      {"frameStats", observability_ != nullptr
                         ? observability_->frame_stats_snapshot()
                         : nlohmann::json(nullptr)},
      {"collectionFailures", collection_failures_}};
  return document;
}

std::string RuntimeDiagnostics::serialize() const { return snapshot().dump(); }

} // namespace avui::runtime
