// Structured-concurrency scope tree — AVUI-RUN-035/036, Table 4.8.
//
// Every task, timer, and subscription belongs to exactly one scope. Scopes
// nest; cancellation propagates deterministically to descendants, never
// upward. Teardown is child-first: children, then owned artifacts, then the
// scope's own cleanup callbacks.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <exception>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace avui {

enum class ScopeKind : std::uint8_t {
    Application,
    View,
    Widget,
    Provider,
    Command,
    Binding, // M3d: per-binding scopes (file 06 §7.6.2 teardown)
};

class ScopeCleanupError : public Error {
  public:
    explicit ScopeCleanupError(std::vector<std::exception_ptr> errors);

    const std::vector<std::exception_ptr>& errors() const { return errors_; }

  private:
    std::vector<std::exception_ptr> errors_;
};

class Scope {
public:
    using CleanupId = std::uint64_t;

    Scope(ScopeKind kind, std::string name, Scope* parent = nullptr);

    Scope(const Scope&) = delete;
    Scope& operator=(const Scope&) = delete;

    ScopeKind kind() const { return kind_; }
    const std::string& name() const { return name_; }
    Scope* parent() const { return parent_; }

    // Create and register a child scope; the child is owned by this scope
    // and never outlives it.
    Scope& create_child(ScopeKind kind, std::string name);

    // Read-only view of the live child scopes, in creation order. The
    // diagnostics census (AVUI-RUN-042) walks this tree with fixed bounds.
    std::vector<Scope*> children() const;

    // Cooperative cancellation request: marks this scope and, recursively,
    // every descendant. Never propagates upward (AVUI-RUN-036). Does not
    // run cleanup — that is teardown's job.
    void cancel();
    bool cancel_requested() const { return cancel_requested_; }

    // Cleanup callbacks run during teardown, in reverse registration order.
    CleanupId on_cleanup(std::function<void()> fn);
    bool remove_cleanup(CleanupId id);

    // Deterministic child-first teardown (§4.4.2): cancel and tear down all
    // child scopes, then run this scope's cleanup callbacks. Idempotent.
    //
    // `grace_deadline_ms` is forwarded through the scope tree so owned task
    // and process adapters can apply their bounded cooperative-cancel grace
    // before their registered cleanup unwinds. Scope itself owns only
    // synchronous child scopes and callbacks, which always unwind exactly
    // once after cancellation.
    void teardown(std::int64_t grace_deadline_ms = kNoDeadline);

    bool torn_down() const { return torn_down_; }

    // Lifetime witness for services that temporarily refer to a scope (for
    // example the staged interrupt controller). The witness expires when the
    // Scope object is destroyed, so a stale registration can be discarded
    // without dereferencing its non-owning Scope pointer.
    std::weak_ptr<const void> lifetime() const noexcept { return lifetime_; }

    static constexpr std::int64_t kNoDeadline = -1;

private:
    ScopeKind kind_;
    std::string name_;
    Scope* parent_; // non-owning; the parent owns this scope
    std::vector<std::unique_ptr<Scope>> children_;
    std::vector<std::pair<CleanupId, std::function<void()>>> cleanups_;
    CleanupId next_cleanup_id_ = 1;
    bool cancel_requested_ = false;
    bool tearing_down_ = false;
    bool torn_down_ = false;
    std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
};

} // namespace avui
