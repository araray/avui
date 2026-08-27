// Structured-concurrency scope tree — AVUI-RUN-035/036, Table 4.8.
//
// Every task, timer, and subscription belongs to exactly one scope. Scopes
// nest; cancellation propagates deterministically to descendants, never
// upward. Teardown is child-first: children, then owned artifacts, then the
// scope's own cleanup callbacks.
#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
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

class Scope {
public:
    Scope(ScopeKind kind, std::string name, Scope* parent = nullptr);

    Scope(const Scope&) = delete;
    Scope& operator=(const Scope&) = delete;

    ScopeKind kind() const { return kind_; }
    const std::string& name() const { return name_; }
    Scope* parent() const { return parent_; }

    // Create and register a child scope; the child is owned by this scope
    // and never outlives it.
    Scope& create_child(ScopeKind kind, std::string name);

    // Cooperative cancellation request: marks this scope and, recursively,
    // every descendant. Never propagates upward (AVUI-RUN-036). Does not
    // run cleanup — that is teardown's job.
    void cancel();
    bool cancel_requested() const { return cancel_requested_; }

    // Cleanup callbacks run during teardown, in reverse registration order.
    void on_cleanup(std::function<void()> fn);

    // Deterministic child-first teardown (§4.4.2): cancel and tear down all
    // child scopes, then run this scope's cleanup callbacks. Idempotent.
    //
    // `grace_deadline_ms` is the bounded-cancel-grace hook point
    // (AVUI-RUN-036): the deadline after which cooperative cancellation
    // gives way to forced teardown. M0 owns no threads or processes, so the
    // parameter is accepted and plumbed but no forced teardown is required.
    // TODO(AVUI-RUN-036): enforce the grace deadline once tasks/workers land.
    void teardown(std::int64_t grace_deadline_ms = kNoDeadline);

    bool torn_down() const { return torn_down_; }

    static constexpr std::int64_t kNoDeadline = -1;

private:
    ScopeKind kind_;
    std::string name_;
    Scope* parent_; // non-owning; the parent owns this scope
    std::vector<std::unique_ptr<Scope>> children_;
    std::vector<std::function<void()>> cleanups_;
    bool cancel_requested_ = false;
    bool torn_down_ = false;
};

} // namespace avui
