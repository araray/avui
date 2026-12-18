// Reactive property system — file 02 §3.4.2/§3.4.3 (AVUI-STA-003/005/006).
//
// A reactive property is a typed widget value whose changes are observed by
// the runtime (AVUI-STA-003). The declaration specifies value type and
// default, optional validation/normalization, an equality/change-detection
// policy, an invalidation class, serialization/config eligibility, and
// observer hooks. Assignment NEVER performs terminal output: it marks the
// declared invalidation class on the host and lets the runtime schedule the
// affected work (AVUI-STA-003, P-1).
//
// Invalidation classes (SEMANTICS/PAINT/STYLE/ARRANGE/MEASURE/TREE/FULL) are
// credited by file 02 §3.4.2 to "file 04", but file 04 does not actually
// define them (draft gap) — this header is their C++ owner (interpretation
// decision, recorded in AGENTS_CONTEXT.md).
//
// Rules implemented here (AVUI-STA-006):
//   - an equal normalized assignment does not invalidate by default;
//   - observer reentrancy is bounded (kMaxObserverChainDepth) and cycles are
//     detected and diagnosed with the property chain, never recursed into;
//   - transactions (§3.4.2) batch related changes so observers and rendering
//     see the committed result, not intermediate states.
//
// Backend-neutral, header-only: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <algorithm>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui {

// --- Invalidation classes (AVUI-STA-003; see header note on ownership) ---
enum class InvalidationClass : std::uint8_t {
    Semantics, // semantic-tree/inspection projection changed
    Paint,     // repaint only; geometry and style unaffected
    Style,     // style resolution inputs changed (tags, pseudo-states)
    Arrange,   // arrangement changed; measure results still valid
    Measure,   // intrinsic size changed; re-measure and re-arrange
    Tree,      // structural change (mount/unmount/reparent)
    Full,      // full-frame invalidation
};

inline const char* to_string(InvalidationClass c) noexcept {
    switch (c) {
    case InvalidationClass::Semantics: return "SEMANTICS";
    case InvalidationClass::Paint:     return "PAINT";
    case InvalidationClass::Style:     return "STYLE";
    case InvalidationClass::Arrange:   return "ARRANGE";
    case InvalidationClass::Measure:   return "MEASURE";
    case InvalidationClass::Tree:      return "TREE";
    case InvalidationClass::Full:      return "FULL";
    }
    return "?";
}

// Property validation/normalization failure (AVUI-STA-003): the offending
// value is rejected; the property keeps its previous value.
class PropertyError : public Error {
public:
  explicit PropertyError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.widget_error";
            options.scope = ErrorScope::Widget;
            options.remediation = "Correct the widget identity, state, or tree operation.";
            return options;
        }()) {}
};

// Observer reentrancy bound (AVUI-STA-006; the §5.6.6 feedback-loop depth
// analogue, events.max_depth = 16).
inline constexpr std::size_t kMaxObserverChainDepth = 16;

class PropertyBase;

// Rich type-erased assignment result. `set()` keeps its historical bool
// surface, while group operations need to distinguish an equal normalized
// value from a cycle/depth rejection (AVUI-TAG-020).
enum class PropertyAssignStatus : std::uint8_t {
    Changed,
    Unchanged,
    Rejected,
};

// The host a property reports to — one per Widget (the Widget embeds a
// PropertyCoordinator); standalone in unit tests. Owns invalidation
// routing, diagnostics, and the transaction deferral list (§3.4.2).
class PropertyCoordinator {
  public:
    // Invalidation routing: the Widget wires this to the tree/pipeline;
    // marking never performs terminal output (AVUI-STA-003).
    void set_invalidation_sink(
        std::function<void(InvalidationClass, const PropertyBase&)> sink) {
        invalidation_sink_ = std::move(sink);
    }
    // Diagnostic sink for cycle/depth rejections (AVUI-STA-006: actionable
    // diagnostics, counted).
    void set_diagnostic_sink(std::function<void(std::string)> sink) {
        diagnostic_sink_ = std::move(sink);
    }

    void mark_invalidated(InvalidationClass ic, const PropertyBase& p) {
        ++invalidations_;
        const auto sink = invalidation_sink_;
        if (sink) {
            sink(ic, p);
        }
    }

    // --- transactions (§3.4.2) ---
    bool transaction_active() const noexcept { return tx_depth_ > 0; }
    void begin_transaction() { ++tx_depth_; }
    // Outermost commit flushes deferred properties in first-change order.
    void commit_transaction();
    // Record a property changed inside a transaction (dedup by identity).
    void defer(PropertyBase& p);

    std::uint64_t invalidation_count() const noexcept { return invalidations_; }
    std::uint64_t cycle_rejections() const noexcept { return cycle_rejections_; }
    std::uint64_t depth_rejections() const noexcept { return depth_rejections_; }
    std::uint64_t transactions_committed() const noexcept { return tx_committed_; }

    // Diagnostic recording used by the notification machinery.
    void note_cycle(const std::string& message) {
        ++cycle_rejections_;
        const auto sink = diagnostic_sink_;
        if (sink) {
            sink(message);
        }
    }
    void note_depth(const std::string& message) {
        ++depth_rejections_;
        const auto sink = diagnostic_sink_;
        if (sink) {
            sink(message);
        }
    }

    // Type-erased declarative construction seam. Properties register for the
    // duration of their lifetime; only config_eligible declarations accept
    // JSON assignment (AVUI-CFG-028 stage-10 plan -> live construction).
    PropertyBase* find(std::string_view name) const;
    bool assign_config(std::string_view name, const nlohmann::json& value);
    nlohmann::json config_values() const;
    std::vector<std::string> property_names() const;

  private:
    friend class PropertyBase;
    void register_property(PropertyBase& property);
    void unregister_property(PropertyBase& property) noexcept;

    std::function<void(InvalidationClass, const PropertyBase&)> invalidation_sink_;
    std::function<void(std::string)> diagnostic_sink_;
    std::size_t tx_depth_ = 0;
    std::vector<PropertyBase*> deferred_; // first-change order, deduped
    std::uint64_t invalidations_ = 0;
    std::uint64_t cycle_rejections_ = 0;
    std::uint64_t depth_rejections_ = 0;
    std::uint64_t tx_committed_ = 0;
    std::map<std::string, PropertyBase*> properties_;
};

// Type-erased base: identity, name, invalidation class, and the transaction
// snapshot/flush hooks the coordinator drives.
class PropertyBase {
  public:
    PropertyBase(const PropertyBase&) = delete;
    PropertyBase& operator=(const PropertyBase&) = delete;
    virtual ~PropertyBase();

    const std::string& name() const noexcept { return name_; }
    InvalidationClass invalidation() const noexcept { return invalidation_; }
    bool serializable() const noexcept { return serializable_; }
    bool config_eligible() const noexcept { return config_eligible_; }
    // Runtime assignment through the property's declared JSON conversion,
    // normalizer, equality policy, observers, and invalidation class. Unlike
    // assign_config(), this is not gated by declarative config eligibility.
    virtual PropertyAssignStatus
    assign_json(const nlohmann::json& value) = 0;
    virtual bool assign_config(const nlohmann::json& value) = 0;
    virtual nlohmann::json value_json() const = 0;
    // Type-erased observation for declarative two-way bindings. The callback
    // re-reads value_json(), so it cannot retain a reference to a temporary
    // typed value.
    virtual std::uint64_t
    add_erased_observer(std::function<void()> observer) = 0;
    virtual bool remove_erased_observer(std::uint64_t id) = 0;

  protected:
    PropertyBase(PropertyCoordinator* host, std::string name,
                 InvalidationClass invalidation, bool serializable,
                 bool config_eligible)
        : host_(host), name_(std::move(name)), invalidation_(invalidation),
          serializable_(serializable), config_eligible_(config_eligible) {
        if (host_ != nullptr) {
            host_->register_property(*this);
        }
    }

    // Transaction plumbing (PropertyCoordinator is the only caller).
    virtual void capture_pre_tx() = 0;   // snapshot the pre-transaction value
    virtual bool tx_changed() const = 0; // value differs from the snapshot
    virtual void flush_tx() = 0;         // notify + invalidate once, if changed

    PropertyCoordinator* host() const noexcept { return host_; }

    // The notification stack (cycle detection + depth bound, AVUI-STA-006).
    // Function-local static: one chain per program; the runtime is
    // single-writer (P-1) so notifications never race.
    static std::vector<const PropertyBase*>& notify_stack() {
        static std::vector<const PropertyBase*> stack;
        return stack;
    }

  private:
    friend class PropertyCoordinator;
    PropertyCoordinator* host_;
    std::string name_;
    InvalidationClass invalidation_;
    bool serializable_;
    bool config_eligible_;
};

inline PropertyBase::~PropertyBase() {
    if (host_ != nullptr) {
        host_->unregister_property(*this);
    }
}

inline void PropertyCoordinator::register_property(PropertyBase& property) {
    const auto inserted =
        properties_.emplace(property.name(), &property).second;
    if (!inserted) {
        throw PropertyError("property.duplicate: property '" +
                            property.name() + "' is already registered");
    }
}

inline void
PropertyCoordinator::unregister_property(PropertyBase& property) noexcept {
    const auto found = properties_.find(property.name());
    if (found != properties_.end() && found->second == &property) {
        properties_.erase(found);
    }
}

inline PropertyBase* PropertyCoordinator::find(std::string_view name) const {
    const auto found = properties_.find(std::string(name));
    return found == properties_.end() ? nullptr : found->second;
}

inline bool PropertyCoordinator::assign_config(
    std::string_view name, const nlohmann::json& value) {
    PropertyBase* property = find(name);
    if (property == nullptr) {
        throw PropertyError("property.config: unknown property '" +
                            std::string(name) + "'");
    }
    if (!property->config_eligible()) {
        throw PropertyError("property.config: property '" +
                            std::string(name) +
                            "' is not declaratively configurable");
    }
    return property->assign_config(value);
}

inline nlohmann::json PropertyCoordinator::config_values() const {
    nlohmann::json values = nlohmann::json::object();
    for (const auto& [name, property] : properties_) {
        if (property->config_eligible()) {
            values[name] = property->value_json();
        }
    }
    return values;
}

inline std::vector<std::string> PropertyCoordinator::property_names() const {
    std::vector<std::string> names;
    names.reserve(properties_.size());
    for (const auto& [name, property] : properties_) {
        (void)property;
        names.push_back(name);
    }
    return names;
}

inline void PropertyCoordinator::commit_transaction() {
    if (tx_depth_ == 0) {
        return; // unbalanced commit: tolerate, there is nothing to flush
    }
    --tx_depth_;
    if (tx_depth_ > 0) {
        return; // nested: only the outermost commit flushes
    }
    ++tx_committed_;
    std::vector<PropertyBase*> batch;
    batch.swap(deferred_);
    for (PropertyBase* p : batch) {
        p->flush_tx();
    }
}

inline void PropertyCoordinator::defer(PropertyBase& p) {
    if (std::find(deferred_.begin(), deferred_.end(), &p) == deferred_.end()) {
        p.capture_pre_tx();
        deferred_.push_back(&p);
    }
}

// RAII transaction scope (§3.4.2): assignments inside apply their values
// immediately but defer observer notification and invalidation marking to
// the outermost commit, so observers and rendering see the committed result
// — including the set-then-revert case, which nets to zero notifications.
// No rollback: transactions batch notification, they do not snapshot state
// for undo (spec silent; documented interpretation).
class PropertyTransaction {
  public:
    explicit PropertyTransaction(PropertyCoordinator& host) : host_(&host) {
        host_->begin_transaction();
    }
    ~PropertyTransaction() { commit(); }
    PropertyTransaction(const PropertyTransaction&) = delete;
    PropertyTransaction& operator=(const PropertyTransaction&) = delete;

    void commit() {
        if (host_ != nullptr) {
            host_->commit_transaction();
            host_ = nullptr;
        }
    }

  private:
    PropertyCoordinator* host_;
};

// --- the typed reactive property (AVUI-STA-003) ---

template <typename T>
struct PropertyDeclaration {
    T initial{};
    // Validation + normalization combined: returns the normalized value to
    // store or throws PropertyError to reject (previous value retained).
    std::function<T(const T&)> normalize;
    // Change-detection policy; default operator== (AVUI-STA-003/006).
    std::function<bool(const T&, const T&)> equals;
    InvalidationClass invalidation = InvalidationClass::Paint;
    // Serialization eligibility for avui.snapshot/v1 (mechanics: spec file
    // 13; only the declaration lives here, AVUI-WID-006).
    bool serializable = false;
    // Declarative-construction eligibility (M4 loader).
    bool config_eligible = false;
};

template <typename T>
class Property final : public PropertyBase {
  public:
    using Observer = std::function<void(const T& old_value, const T& new_value)>;

    Property(PropertyCoordinator* host, std::string name,
             PropertyDeclaration<T> decl = {})
        : PropertyBase(host, std::move(name), decl.invalidation,
                       decl.serializable, decl.config_eligible),
          normalize_(std::move(decl.normalize)),
          equals_(std::move(decl.equals)),
          value_(std::move(decl.initial)) {}

    const T& get() const noexcept { return value_; }

    PropertyAssignStatus
    assign_json(const nlohmann::json& value) override {
        try {
            return assign(value.template get<T>());
        } catch (const nlohmann::json::exception& error) {
            throw PropertyError("property.assign: invalid value for '" +
                                name() + "': " + error.what());
        }
    }

    bool assign_config(const nlohmann::json& value) override {
        if (!config_eligible()) {
            throw PropertyError("property.config: property '" + name() +
                                "' is not declaratively configurable");
        }
        try {
            return assign(value.template get<T>()) ==
                   PropertyAssignStatus::Changed;
        } catch (const nlohmann::json::exception& error) {
            throw PropertyError("property.config: invalid value for '" +
                                name() + "': " + error.what());
        }
    }

    nlohmann::json value_json() const override { return value_; }

    std::uint64_t
    add_erased_observer(std::function<void()> observer) override {
        return add_observer(
            [observer = std::move(observer)](const T&, const T&) {
                observer();
            });
    }

    bool remove_erased_observer(std::uint64_t id) override {
        return remove_observer(id);
    }

    // Assign through validation/normalization and change detection. Returns
    // false when the normalized value equals the current one (no observer
    // runs, no invalidation is marked — AVUI-STA-006) or when the
    // assignment was rejected as a notification cycle/depth overflow (the
    // diagnostic names the property and the active chain). Throws
    // PropertyError when validation rejects the value.
    bool set(T value) {
        return assign(std::move(value)) == PropertyAssignStatus::Changed;
    }
    Property& operator=(T value) {
        set(std::move(value));
        return *this;
    }

    std::uint64_t add_observer(Observer observer) {
        observers_.emplace_back(next_observer_id_, std::move(observer));
        return next_observer_id_++;
    }
    bool remove_observer(std::uint64_t id) {
        const auto it =
            std::find_if(observers_.begin(), observers_.end(),
                         [id](const auto& e) { return e.first == id; });
        if (it == observers_.end()) {
            return false;
        }
        observers_.erase(it);
        return true;
    }
    std::size_t observer_count() const noexcept { return observers_.size(); }

  protected:
    void capture_pre_tx() override { pre_tx_ = value_; }
    bool tx_changed() const override {
        if (!pre_tx_.has_value()) {
            return false;
        }
        return equals_ ? !equals_(*pre_tx_, value_) : !(*pre_tx_ == value_);
    }
    void flush_tx() override {
        if (!tx_changed()) {
            pre_tx_.reset(); // net-zero change: observers never run (§3.4.2)
            return;
        }
        T old = std::move(*pre_tx_);
        pre_tx_.reset();
        // The committed value is already stored; a cycle/depth rejection
        // here cannot roll back sibling commits, so the notification is
        // skipped with a diagnostic but the value stands (documented).
        try {
            (void)notify(old, value_);
        } catch (...) {
            // Transactions do not roll back committed values. Even when an
            // observer faults, route the committed invalidation before the
            // exception escapes so rendering and derived dependencies cannot
            // retain the pre-transaction projection.
            if (host() != nullptr) {
                host()->mark_invalidated(invalidation(), *this);
            }
            throw;
        }
        if (host() != nullptr) {
            host()->mark_invalidated(invalidation(), *this);
        }
    }

  private:
    PropertyAssignStatus assign(T value) {
        T next = normalize_ ? normalize_(value) : std::move(value);
        const bool equal =
            equals_ ? equals_(value_, next) : (value_ == next);
        if (equal) {
            return PropertyAssignStatus::Unchanged;
        }
        if (host() != nullptr && host()->transaction_active()) {
            host()->defer(*this);
            value_ = std::move(next);
            return PropertyAssignStatus::Changed;
        }
        T old = value_;
        value_ = std::move(next);
        try {
            if (!notify(old, value_)) {
                value_ = std::move(old);
                return PropertyAssignStatus::Rejected;
            }
        } catch (...) {
            value_ = std::move(old); // target-local atomicity on observer fault
            throw;
        }
        if (host() != nullptr) {
            host()->mark_invalidated(invalidation(), *this);
        }
        return PropertyAssignStatus::Changed;
    }
    // Bounded, cycle-detected observer notification (AVUI-STA-006). Returns
    // false when the notification was rejected (cycle or depth overflow).
    bool notify(const T& old_value, const T& new_value) {
        if (observers_.empty()) {
            return true;
        }
        auto& stack = notify_stack();
        const auto on_stack =
            std::find(stack.begin(), stack.end(), this) != stack.end();
        if (on_stack || stack.size() >= kMaxObserverChainDepth) {
            if (host() == nullptr) {
                return false;
            }
            std::string chain;
            for (const PropertyBase* p : stack) {
                if (!chain.empty()) {
                    chain += " -> ";
                }
                chain += p->name();
            }
            const std::string message =
                (on_stack ? "property.cycle: observer cycle rejected at '"
                          : "property.reentrancy-depth: observer chain over "
                            "depth bound rejected at '") +
                name() + "' (chain: " + (chain.empty() ? "<root>" : chain) +
                " -> " + name() + ") (AVUI-STA-006)";
            if (on_stack) {
                host()->note_cycle(message);
            } else {
                host()->note_depth(message);
            }
            return false;
        }
        stack.push_back(this);
        struct StackPop {
            std::vector<const PropertyBase*>& stack;
            ~StackPop() { stack.pop_back(); }
        } pop{stack};
        // Snapshot the observer list: observers added mid-notification run
        // on the next change, removals cannot invalidate the iteration.
        const auto snapshot = observers_;
        for (const auto& entry : snapshot) {
            entry.second(old_value, new_value);
        }
        return true;
    }

    std::function<T(const T&)> normalize_;
    std::function<bool(const T&, const T&)> equals_;
    T value_;
    std::optional<T> pre_tx_;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
    std::uint64_t next_observer_id_ = 1;
};

} // namespace avui
