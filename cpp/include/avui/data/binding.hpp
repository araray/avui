// Binding engine — file 06 §7.6.2 Schema 7.2 `avui.binding/v1`
// (AVUI-DAT-032/033/034/037) and §7.6.4 failure policies.
//
// A Binding connects a source path (`provider:`/`model:`/`widget:` plus a
// dotted path into the value) to a target property. Bindings are declared
// in configuration or created in code; either way they resolve against the
// same declaration schema, validate before instantiation (the file-07
// pipeline seam), and live under per-binding scopes so teardown is
// deterministic. Bindings are addressable as
// avui://app/{app}/binding/{id} (file 02 §3.5).
//
// Delivery pipeline per update (Table 7.16 stage 4, AVUI-DAT-028):
//   source sample/change → bounded per-binding BindingQueue (depth 64,
//   overflow coalesce-latest/drop-oldest/pause-upstream; update modes
//   latest-value/every-sample/sample-every-N/window) → lane-2 pump →
//   transform chain (§7.6.3 safe transforms only) → on_null handling →
//   type check → target-side validation → assignment.
//
// Widget property targets assign through the M3a Property machinery, so a
// bound write marks the property's declared invalidation class exactly like
// any other assignment (AVUI-STA-003). Provider-sourced bindings targeting
// a DataWidget additionally drive the Table 7.20 freshness presentation
// (the real binding path that replaces M3b's provisional
// FreshnessAttachment, AVUI-DAT-038/039).
//
// Failure policies (§7.6.4, AVUI-DAT-034): keep-last-good /
// assign-fallback / mark-target-error / disable-binding / fail-application.
// Silent dropping is forbidden — not a valid value, not a default — and
// every failed update increments the per-binding error counter and records
// a BindingErrorRecord (AVUI-DAT-037).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <atomic>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/backpressure.hpp>
#include <avui/data/models.hpp>
#include <avui/data/sample.hpp>
#include <avui/data/transforms.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/property.hpp>

namespace avui {

class Application;
class Queue;
class Scope;
class Widget;
class DataWidget;

namespace data {

class Provider;
class ProviderManager;

inline constexpr std::int64_t kBindingPumpRecoveryMs = 50;

class BindingError : public Error {
public:
  explicit BindingError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.binding_error";
            options.scope = ErrorScope::Provider;
            options.remediation = "Correct the binding declaration or endpoint.";
            return options;
        }()) {}
};

// --- Schema 7.2 `avui.binding/v1` (AVUI-DAT-032) ---

enum class BindingDirection : std::uint8_t {
    OneWay,         // default: source → target
    OneWayToSource, // target → source
    TwoWay,
};

enum class NullPolicy : std::uint8_t {
    Skip,     // skip the update (counted)
    Fallback, // assign the declared fallback
    Error,    // treat as an error (routes to on_error)
};

// §7.6.4 — note the deliberate absence of a "silent drop" value
// (AVUI-DAT-034).
enum class ErrorPolicy : std::uint8_t {
    KeepLastGood,    // retain the previous value, mark the target stale
    AssignFallback,  // assign the declared fallback value
    MarkTargetError, // target availability → ERROR (file 05 §6.1.2)
    DisableBinding,  // detach after `disable_after` consecutive failures
    FailApplication, // escalate to the application error boundary
};

bool binding_direction_from_string(std::string_view, BindingDirection&) noexcept;
bool null_policy_from_string(std::string_view, NullPolicy&) noexcept;
bool error_policy_from_string(std::string_view, ErrorPolicy&) noexcept;
const char* to_string(BindingDirection) noexcept;
const char* to_string(NullPolicy) noexcept;
const char* to_string(ErrorPolicy) noexcept;

// Config source location (file/line/column, the file-07 validation
// pipeline); carried into every error record (AVUI-DAT-037).
struct SourceLocation {
    std::string file;
    std::uint32_t line = 0;
    std::uint32_t column = 0;
};

struct BindingDeclaration {
    static constexpr const char* kSchema = "avui.binding/v1";
    static constexpr double kDefaultWindowSeconds = 0.05;

    std::string id;       // unique per application
    std::string source;   // provider:/model:/widget: reference + path
    std::string target;   // addressable target + property
    std::string type;     // expected value type (the json_type_matches set)
    BindingDirection direction = BindingDirection::OneWay;
    // Ordered transform chain: registered names or restricted-grammar
    // expressions (§7.6.3); empty by default.
    std::vector<std::string> transform;
    NullPolicy on_null = NullPolicy::Skip;
    std::optional<nlohmann::json> fallback;
    ErrorPolicy on_error = ErrorPolicy::KeepLastGood;
    // Consecutive-failure count for disable-binding (§7.6.4 names the count
    // "declared" without fixing a field name — interpretation, recorded in
    // AGENTS_CONTEXT.md).
    std::uint32_t disable_after = 1;
    // Record-batch bindings only (Table 7.13); the default follows the
    // provider kind. Inapplicable to scalar bindings.
    std::optional<MergePolicy> merge;
    // Optional binding-level freshness window (seconds, Schema 7.2);
    // overrides the provider's stale_after for this binding (AVUI-DAT-038).
    std::optional<double> stale_after;
    UpdateMode update_mode = UpdateMode::LatestValue;
    std::uint32_t sample_n = 1;      // sample-every-N cadence
    double update_window_seconds = kDefaultWindowSeconds;
    std::size_t queue_depth = 64;    // Table 7.16 stage 4
    BindingOverflow queue_overflow = BindingOverflow::CoalesceLatest;
    // Optional target-side validation applied after transforms; supported
    // keys: min, max (numbers), enum (array of allowed values).
    nlohmann::json validate;
    std::optional<SourceLocation> location;

    // Canonical JSON round-trip (deterministic, `$schema` included).
    nlohmann::json to_json() const;
    static BindingDeclaration from_json(const nlohmann::json& j); // throws BindingError
};

// A namespaced reference plus dotted or JSON Pointer path:
// `provider:cpu_load.value.percent` → {Provider, "cpu_load", "value.percent"}
// and `provider:feed./items/0` → {Provider, "feed", "/items/0"}.
struct BindingRef {
    enum class Kind : std::uint8_t { Provider, Model, Widget };
    Kind kind;
    std::string id;
    std::string path;

    // The dependency-graph node spelling ("provider:cpu.value").
    std::string node() const;
};

// Throws BindingError on anything outside ns:id[.path] with ns in
// {provider, model, widget}.
BindingRef parse_binding_ref(std::string_view text);

// --- binding error records (§7.6.4, AVUI-DAT-037) ---

struct BindingErrorRecord {
    std::string binding_id;
    std::optional<SourceLocation> location;
    std::string source;
    std::string target;
    std::string received_type;
    std::string expected_type;
    std::optional<std::string> transform_name;
    std::optional<std::size_t> transform_index;
    std::optional<std::uint64_t> sample_sequence;
    ErrorPolicy policy = ErrorPolicy::KeepLastGood;
    std::string message;

    nlohmann::json to_json() const;
};

// --- widget property targets (the M3a Property seam) ---

// Type-erased access to one bindable widget property. `assign` writes
// through Property<T>::set, so the property's declared invalidation class
// is marked exactly like any other assignment (AVUI-STA-003).
struct PropertyAdapter {
    std::string type; // declared property type (the json_type_matches set)
    // Returns false with `error` on conversion/validation rejection.
    std::function<bool(const nlohmann::json& value, std::string& error)> assign;
    std::function<nlohmann::json()> current;
    // Subscribes to property changes (the to-source direction); returns an
    // observer id for removal. Optional: absent = not observable.
    std::function<std::uint64_t(std::function<void()>)> observe;
    std::function<void(std::uint64_t)> unobserve;
};

// Builds an adapter from the declarative PropertyBase seam. Its effective
// binding type is derived from the property's JSON projection; assignment
// still runs through the property's typed normalization/validation.
PropertyAdapter make_property_adapter(PropertyBase& property);

// Builds an adapter over a reactive Property<T>: assignments run through
// Property<T>::set (validation + change detection + invalidation marking
// included).
template <typename T>
PropertyAdapter make_property_adapter(
    Property<T>& property, std::string declared_type,
    const std::function<bool(const nlohmann::json&, T&)>& from_json,
    const std::function<nlohmann::json(const T&)>& to_json) {
    PropertyAdapter adapter;
    adapter.type = std::move(declared_type);
    adapter.assign = [&property, from_json](const nlohmann::json& value,
                                            std::string& error) {
        T converted{};
        if (!from_json(value, converted)) {
            error = "property conversion rejected " +
                    json_type_name(value);
            return false;
        }
        try {
            property.set(std::move(converted));
        } catch (const PropertyError& e) {
            error = e.what();
            return false;
        }
        return true;
    };
    adapter.current = [&property, to_json] { return to_json(property.get()); };
    adapter.observe = [&property](std::function<void()> callback) {
        return property.add_observer(
            [callback = std::move(callback)](const T&, const T&) { callback(); });
    };
    adapter.unobserve = [&property](std::uint64_t id) {
        property.remove_observer(id);
    };
    return adapter;
}

// Common JSON converters for make_property_adapter.
bool json_to_string(const nlohmann::json& j, std::string& out);
bool json_to_double(const nlohmann::json& j, double& out);
bool json_to_int64(const nlohmann::json& j, std::int64_t& out);
bool json_to_bool(const nlohmann::json& j, bool& out);
nlohmann::json identity_to_json(const nlohmann::json& v);

// The registry of bindable widget targets: widgets register by id and
// expose named properties. The engine resolves `widget:{id}.{property}`
// targets against it.
class WidgetBindingRegistry {
  public:
    void register_widget(std::string id, Widget* widget);
    void unregister_widget(std::string_view id);
    void expose(std::string widget_id, std::string property,
                PropertyAdapter adapter);

    Widget* widget(std::string_view id) const;
    DataWidget* data_widget(std::string_view id) const;
    std::vector<std::string> widget_ids() const;
    const PropertyAdapter* property(std::string_view widget_id,
                                    std::string_view property) const;

  private:
    struct Entry {
        Widget* widget = nullptr;
        std::map<std::string, PropertyAdapter> properties; // sorted
    };
    std::map<std::string, Entry> widgets_;
};

// --- resolution context ---

// The resolution services bindings validate and run against. All optional:
// a binding whose source kind lacks a service fails validation.
struct BindingContext {
    ProviderManager* providers = nullptr;
    ModelRegistry* models = nullptr;
    WidgetBindingRegistry* widgets = nullptr;
};

// Runtime services the bindings need (the engine fills these from the
// Application).
struct BindingServices {
    static constexpr std::int64_t kDefaultTransformTimeoutMs = 30000;

    Queue* queue = nullptr;
    Scheduler* scheduler = nullptr;
    Clock* clock = nullptr;
    Scope* scope = nullptr;
    // Required by trusted transforms registered for managed-worker
    // placement. BindingEngine creates this executor lazily.
    ThreadExecutor* transform_executor = nullptr;
    // Diagnostics sink for BindingErrorRecords (inspector seam, §7.6.4).
    std::function<void(const BindingErrorRecord&)> error_sink;
    // The application error boundary for fail-application (file 14 seam).
    std::function<void(const BindingErrorRecord&)> error_boundary;
    // Writer-owned deadline for one managed transform invocation. This also
    // bounds recovery when its lane-2 completion is rejected or evicted.
    std::int64_t transform_timeout_ms = kDefaultTransformTimeoutMs;
};

// --- the runtime Binding ---

// One resolved transform chain entry (registered name or compiled
// restricted-grammar expression, §7.6.3).
struct CompiledTransform {
    std::string spelling; // registry name or expression text
    TransformFn fn; // registered function copied out of the registry
    std::shared_ptr<const TransformExpression> expression; // grammar
    TransformPlacement placement = TransformPlacement::Inline;

    TransformResult apply(const nlohmann::json& input) const {
        try {
            TransformResult result =
                expression != nullptr
                    ? expression->eval(input)
                    : fn(input, nlohmann::json::object());
            if (!result.ok && result.error.empty()) {
                return TransformResult::failure(
                    "transform.failure: '" + spelling +
                    "' returned no diagnostic");
            }
            return result;
        } catch (const std::exception& error) {
            return TransformResult::failure("transform.failure: '" + spelling +
                                            "' raised: " + error.what());
        } catch (...) {
            return TransformResult::failure("transform.failure: '" + spelling +
                                            "' raised an unknown exception");
        }
    }
};

// The fully resolved binding endpoints (validation output; the Binding
// constructor and the engine's validation-only pass share this so
// validation errors surface identically before instantiation, file 07).
struct ResolvedBinding {
    BindingRef source;
    BindingRef target;
    Provider* provider = nullptr;
    Model* source_model = nullptr;
    Model* target_model = nullptr;
    RecordModel* target_records = nullptr;
    const PropertyAdapter* target_adapter = nullptr;
    const PropertyAdapter* source_adapter = nullptr;
    DataWidget* target_data_widget = nullptr;
    std::vector<PathSegment> source_path;
    std::vector<CompiledTransform> chain;
    // The expected type after the target-property default (Table 7.19).
    std::string effective_type;
};

// Resolves and validates a declaration against the context
// (AVUI-DAT-032/033): references, type, merge rules, direction rules,
// transform chain. Throws BindingError on any failure. Side-effect free.
ResolvedBinding resolve_binding(const BindingDeclaration& declaration,
                                const BindingContext& context,
                                const TransformRegistry* transforms);


class Binding {
  public:
    enum class ReevaluationOutcome : std::uint8_t {
      Queued,
      Applied,
      NoSourceValue,
      Backpressured,
      Disabled,
      Failed,
    };

    struct Reevaluation {
      std::uint64_t revision = 0;
      ReevaluationOutcome outcome = ReevaluationOutcome::Failed;
    };

    // Resolves and validates the declaration against the context; throws
    // BindingError on any validation failure (source/target unresolvable,
    // type incompatibility, merge rules, direction rules, transform chain
    // uncompilable). Graph-level cycle detection is the engine's job
    // (AVUI-DAT-033).
    Binding(BindingDeclaration declaration, BindingContext context,
            BindingServices services,
            const TransformRegistry* transforms);
    ~Binding() noexcept;

    Binding(const Binding&) = delete;
    Binding& operator=(const Binding&) = delete;

    const BindingDeclaration& declaration() const { return decl_; }
    const std::string& id() const { return decl_.id; }
    const std::string& address() const { return address_; }
    bool enabled() const { return enabled_; }

    struct Counters {
        std::uint64_t updates = 0;      // successful target writes/merges
        std::uint64_t errors = 0;       // failed updates (AVUI-DAT-034)
        std::uint64_t null_skips = 0;   // on_null: skip
        std::uint64_t error_samples = 0; // non-good envelopes (Table 7.20)
        std::uint64_t consecutive_failures = 0;
        std::uint64_t worker_submitted = 0;
        std::uint64_t worker_rejected = 0;
        std::uint64_t worker_completed = 0;
        std::uint64_t pump_queue_rejected = 0;
        std::uint64_t pump_recovered = 0;
        std::uint64_t worker_queue_rejected = 0;
        std::uint64_t worker_timed_out = 0;
        std::uint64_t worker_late_discarded = 0;
    };
    Counters counters() const;
    const BindingQueue::Counters& queue_counters() const;
    // Bounded error log (newest 32) for the inspector (AVUI-DAT-037).
    const std::deque<BindingErrorRecord>& errors() const { return errors_; }

    // Detaches the binding (unsubscribes, cancels timers). Idempotent.
    void detach();
    // Re-evaluates the freshness presentation now (provider sources).
    void refresh_freshness();
    // Enqueue the source's current value once after a declarative graph has
    // been assembled. Constructors remain subscription-only so embeddings
    // can choose when initial propagation joins the runtime queue.
    void synchronize();
    // Force one direction-aware re-evaluation through the binding's ordinary
    // queue/transform/error path. The revision is local to control-triggered
    // re-evaluations and advances once for every completed attempt.
    Reevaluation reevaluate();
    std::uint64_t reevaluation_revision() const {
      return reevaluation_revision_;
    }
    std::optional<ReevaluationOutcome> last_reevaluation_outcome() const {
      return last_reevaluation_outcome_;
    }

  private:
    friend class BindingEngine;
    void set_address(std::string address) { address_ = std::move(address); }

    // --- source side ---
    void subscribe_source();
    // False asks a flow-aware provider subscription to retain the sample and
    // pause acquisition until the binding pump frees capacity.
    bool on_sample(const Sample& sample);
    void on_state_event(const Event& event);
    void on_model_change();
    void on_target_property_change();
    void push_value(nlohmann::json value, std::uint64_t sequence);

    // --- delivery ---
    void request_pump();
    void post_pump();
    void deliver_pump(bool recovered);
    void arm_pump_recovery();
    void maybe_cancel_pump_recovery();
    void recover_pump();
    void pump();
    // Returns true when the sample continues asynchronously on the managed
    // transform executor; the pump then preserves per-binding order by
    // waiting for that completion before popping another sample.
    bool deliver(const Sample& sample);
    struct TransformOutcome {
        bool ok = false;
        nlohmann::json value;
        std::string error;
        std::string received_type;
        std::optional<std::string> transform_name;
        std::optional<std::size_t> transform_index;
        std::uint64_t sequence = 0;
    };
    struct WorkerRun {
        std::uint64_t generation = 0;
        Scheduler::TimerId timeout_timer = 0;
        std::uint64_t sequence = 0;
        std::string input_type;
        std::string transform_name;
        std::size_t transform_index = 0;
    };
    bool continue_transforms(nlohmann::json value, std::uint64_t sequence,
                             std::size_t next_index);
    bool submit_transform(nlohmann::json value, std::uint64_t sequence,
                          std::size_t index);
    void finish_worker_transform(std::uint64_t generation,
                                 TransformOutcome outcome);
    void on_worker_timeout(std::uint64_t generation);
    void finish_delivery(nlohmann::json value, std::uint64_t sequence);
    void assign(nlohmann::json value, std::optional<std::uint64_t> seq);
    void apply_failure(std::string message, std::string received_type,
                       std::optional<std::uint64_t> seq,
                       std::optional<std::string> transform_name =
                           std::nullopt,
                       std::optional<std::size_t> transform_index =
                           std::nullopt);
    void write_back(const nlohmann::json& value);

    // --- freshness (Table 7.20, provider sources with a DataWidget target) ---
    void arm_stale_timer();

    BindingDeclaration decl_;
    BindingContext context_;
    BindingServices services_;
    ResolvedBinding resolved_;

    // Widget endpoint adapters are owned by each active binding. Registry
    // replacement or removal affects later resolution only and cannot
    // invalidate an established subscription or write-back path.
    PropertyAdapter source_adapter_;
    PropertyAdapter target_adapter_;

    BindingQueue queue_;
    bool pump_posted_ = false;
    bool worker_in_flight_ = false;
    std::optional<WorkerRun> worker_run_;
    std::uint64_t next_worker_generation_ = 1;
    std::uint64_t reevaluation_revision_ = 0;
    std::optional<ReevaluationOutcome> last_reevaluation_outcome_;
    std::shared_ptr<std::atomic<std::uint64_t>> worker_queue_rejected_ =
        std::make_shared<std::atomic<std::uint64_t>>(0);
    bool applying_ = false; // echo guard (two-way / to-source flows)
    bool enabled_ = true;

    // ProviderManager::SubscriptionId values (uint64), held without the
    // full manager type in this header.
    std::uint64_t sample_sub_ = 0;
    std::uint64_t state_sub_ = 0;
    std::uint64_t model_sub_ = 0;
    std::uint64_t target_observer_ = 0;      // widget target observer
    std::uint64_t target_model_sub_ = 0;     // model target subscription
    std::uint64_t source_widget_observer_ = 0;
    Scheduler::TimerId stale_timer_ = 0;
    Scheduler::TimerId window_timer_ = 0;
    Scheduler::TimerId pump_recovery_timer_ = 0;

    std::string last_error_; // display-safe summary for the error marker
    Counters counters_;
    std::deque<BindingErrorRecord> errors_;
    std::string address_;
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

// --- the per-Application binding engine ---

// Owns the application's bindings: schema validation, graph-build cycle
// detection (AVUI-DAT-033), address assignment, per-binding scopes for
// deterministic teardown (§7.6.2).
class BindingEngine {
  public:
    BindingEngine(Application& app, BindingContext context,
                  std::shared_ptr<const TransformRegistry> transforms =
                      TransformRegistry::with_builtins(),
                  std::shared_ptr<ThreadExecutor> transform_executor = nullptr);
    ~BindingEngine(); // detach all + tear down binding scopes

    BindingEngine(const BindingEngine&) = delete;
    BindingEngine& operator=(const BindingEngine&) = delete;

    // Validates and instantiates a binding: schema fields, resolution
    // against the context, merge/direction rules (AVUI-DAT-032/033), then
    // dependency-graph cycle detection with a dependency-path diagnostic.
    // Throws BindingError on any failure.
    Binding& add(BindingDeclaration declaration);
    bool remove(std::string_view id);
    Binding* lookup(std::string_view id) const;
    std::string address_of(std::string_view id) const;
    // Deterministic enumeration (sorted ids).
    std::vector<std::string> binding_ids() const;
    // Deterministic reverse dependency walk from a widget through active
    // model/widget bindings to every upstream provider. Shared providers are
    // returned once, sorted by provider ID (Table 9.8 refresh-providers row).
    std::vector<std::string>
    provider_ids_bound_to_widget(std::string_view widget_id) const;
    std::size_t size() const { return bindings_.size(); }

    // Validation-only pass (the pre-terminal pipeline seam, file 07):
    // everything add() checks except instantiation.
    void validate(const BindingDeclaration& declaration) const; // throws BindingError

    void set_error_sink(std::function<void(const BindingErrorRecord&)> sink);
    // fail-application escalation; default transitions the Application to
    // FAILED when the lifecycle permits (file-14 seam).
    void set_error_boundary(
        std::function<void(const BindingErrorRecord&)> boundary);

  private:
    // Detects dependency cycles through the (object, path) graph of all
    // bindings plus `candidate`; returns the cycle as a diagnostic path
    // ("binding.cycle: a -> b -> a") or nullopt.
    std::optional<std::string>
    detect_cycle(const BindingDeclaration& candidate) const;
    BindingServices services();
    void services_default();

    Application& app_;
    BindingContext context_;
    std::shared_ptr<const TransformRegistry> transforms_;
    std::shared_ptr<ThreadExecutor> transform_executor_;
    bool owns_transform_executor_ = false;
    std::map<std::string, std::unique_ptr<Binding>> bindings_; // sorted
    std::vector<std::pair<std::string, Scope*>> scopes_; // per-binding scopes
    std::function<void(const BindingErrorRecord&)> error_sink_;
    std::function<void(const BindingErrorRecord&)> error_boundary_;
};

} // namespace data
} // namespace avui
