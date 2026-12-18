#include <avui/runtime/scope.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace avui {

ScopeCleanupError::ScopeCleanupError(std::vector<std::exception_ptr> errors)
    : Error(std::to_string(errors.size()) +
                         " scope cleanup callback(s) failed", [&] {
        Error::Options options;
        options.code = "runtime.lifecycle_error";
        options.remediation = "Perform the operation from a legal lifecycle state.";
        return options;
    }()),
      errors_(std::move(errors)) {}

Scope::Scope(ScopeKind kind, std::string name, Scope* parent)
    : kind_(kind), name_(std::move(name)), parent_(parent) {}

Scope& Scope::create_child(ScopeKind kind, std::string name) {
    if (tearing_down_ || torn_down_) {
        throw std::logic_error(
            "cannot create a child under a closing scope");
    }
    children_.push_back(
        std::make_unique<Scope>(kind, std::move(name), this));
    if (cancel_requested_) {
        children_.back()->cancel();
    }
    return *children_.back();
}

std::vector<Scope*> Scope::children() const {
    std::vector<Scope*> result;
    result.reserve(children_.size());
    for (const auto& child : children_) {
        result.push_back(child.get());
    }
    return result;
}

void Scope::cancel() {
    cancel_requested_ = true;
    // Cancellation propagates deterministically to everything the scope
    // owns — children first, per §4.4.2 — and never upward (AVUI-RUN-036).
    for (auto& child : children_) {
        child->cancel();
    }
}

Scope::CleanupId Scope::on_cleanup(std::function<void()> fn) {
    if (!fn) {
        throw std::invalid_argument("scope cleanup must be callable");
    }
    if (tearing_down_ || torn_down_) {
        throw std::logic_error(
            "cannot register cleanup on a closing scope");
    }
    const CleanupId id = next_cleanup_id_++;
    cleanups_.emplace_back(id, std::move(fn));
    return id;
}

bool Scope::remove_cleanup(CleanupId id) {
    if (tearing_down_) {
        throw std::logic_error(
            "cannot remove cleanup from a closing scope");
    }
    const auto found =
        std::find_if(cleanups_.begin(), cleanups_.end(),
                     [id](const auto& item) { return item.first == id; });
    if (found == cleanups_.end()) {
        return false;
    }
    cleanups_.erase(found);
    return true;
}

void Scope::teardown(std::int64_t grace_deadline_ms) {
    if (grace_deadline_ms < kNoDeadline) {
        throw std::invalid_argument(
            "scope grace deadline must be -1 or non-negative");
    }
    if (tearing_down_ || torn_down_) {
        return;
    }

    // First cancelling children, then this scope's cleanup (§4.4.2).
    tearing_down_ = true;
    cancel();
    std::vector<std::exception_ptr> errors;
    for (auto& child : children_) {
        try {
            child->teardown(grace_deadline_ms);
        } catch (const ScopeCleanupError& error) {
            errors.insert(errors.end(), error.errors().begin(),
                          error.errors().end());
        } catch (...) {
            errors.push_back(std::current_exception());
        }
    }
    children_.clear();

    // Run cleanups in reverse registration order (RAII-like unwinding).
    for (auto it = cleanups_.rbegin(); it != cleanups_.rend(); ++it) {
        try {
            it->second();
        } catch (...) {
            errors.push_back(std::current_exception());
        }
    }
    cleanups_.clear();
    torn_down_ = true;
    tearing_down_ = false;
    if (!errors.empty()) {
        throw ScopeCleanupError(std::move(errors));
    }
}

} // namespace avui
