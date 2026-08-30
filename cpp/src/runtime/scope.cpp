#include <avui/runtime/scope.hpp>

#include <stdexcept>
#include <utility>

namespace avui {

Scope::Scope(ScopeKind kind, std::string name, Scope* parent)
    : kind_(kind), name_(std::move(name)), parent_(parent) {}

Scope& Scope::create_child(ScopeKind kind, std::string name) {
    children_.push_back(
        std::make_unique<Scope>(kind, std::move(name), this));
    return *children_.back();
}

void Scope::cancel() {
    cancel_requested_ = true;
    // Cancellation propagates deterministically to everything the scope
    // owns — children first, per §4.4.2 — and never upward (AVUI-RUN-036).
    for (auto& child : children_) {
        child->cancel();
    }
}

void Scope::on_cleanup(std::function<void()> fn) {
    cleanups_.push_back(std::move(fn));
}

void Scope::teardown(std::int64_t grace_deadline_ms) {
    if (grace_deadline_ms < kNoDeadline) {
        throw std::invalid_argument(
            "scope grace deadline must be -1 or non-negative");
    }
    if (torn_down_) {
        return;
    }

    // First cancelling children, then this scope's cleanup (§4.4.2).
    cancel();
    for (auto& child : children_) {
        child->teardown(grace_deadline_ms);
    }
    children_.clear();

    // Run cleanups in reverse registration order (RAII-like unwinding).
    for (auto it = cleanups_.rbegin(); it != cleanups_.rend(); ++it) {
        if (*it) {
            (*it)();
        }
    }
    cleanups_.clear();
    torn_down_ = true;
}

} // namespace avui
