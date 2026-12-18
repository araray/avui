// AVUI event observation tap (AVUI-TEST-044) — implementation of the
// avui::testing/observe.hpp contract.
#include <avui/testing/observe.hpp>

#include <stdexcept>
#include <utility>

namespace avui::testing {

// The tap's whole mutable state. `session`/`previous` are non-null only
// while the tap is attached at a session's event-handler seam.
struct EventTap::Impl {
    void record(const avui::Event& event) {
        nlohmann::json entry = event.to_json();
        redactor.redact(entry);
        ++observed;
        if (events.size() == capacity) {
            ++overflow;
            events.erase(events.begin());
        }
        events.push_back(std::move(entry));
    }

    std::size_t capacity = EventTap::kDefaultTapCapacity;
    std::vector<nlohmann::json> events;
    std::uint64_t observed = 0;
    std::uint64_t overflow = 0;
    bool open = true;
    avui::RuntimeSession* session = nullptr;
    avui::RuntimeSession::EventHandler previous;
    data::Redactor redactor;
};

namespace {

std::size_t checked_capacity(std::size_t capacity) {
    if (capacity == 0) {
        throw std::invalid_argument("event tap capacity must be positive");
    }
    return capacity;
}

} // namespace

EventTap::EventTap(std::size_t capacity)
    : impl_(std::make_shared<Impl>()) {
    impl_->capacity = checked_capacity(capacity);
}

EventTap::EventTap(avui::RuntimeSession& session, std::size_t capacity)
    : impl_(std::make_shared<Impl>()) {
    impl_->capacity = checked_capacity(capacity);
    impl_->session = &session;
    std::shared_ptr<Impl> state = impl_;
    // Record first, then forward: observation never changes behavior.
    impl_->previous = session.set_event_handler(
        [state](avui::Event& event) {
            state->record(event);
            if (state->previous) {
                state->previous(event);
            }
        });
}

EventTap::~EventTap() {
    if (impl_ && impl_->open) {
        close();
    }
}

EventTap::EventTap(EventTap&& other) noexcept
    : impl_(std::move(other.impl_)) {}

std::size_t EventTap::capacity() const { return impl_->capacity; }

bool EventTap::open() const { return impl_->open; }

void EventTap::observe(const avui::Event& event) { impl_->record(event); }

const std::vector<nlohmann::json>& EventTap::events() const {
    return impl_->events;
}

std::uint64_t EventTap::observed_count() const { return impl_->observed; }

std::uint64_t EventTap::overflow_count() const { return impl_->overflow; }

nlohmann::json EventTap::to_json() const {
    nlohmann::json census = nlohmann::json::object();
    census["capacity"] = impl_->capacity;
    census["captured"] = static_cast<std::uint64_t>(impl_->events.size());
    census["observed"] = impl_->observed;
    census["overflow"] = impl_->overflow;
    return census;
}

void EventTap::close() {
    // Unconditional restore: RuntimeSession carries no handler identity
    // marker (the documented divergence from Python's checked restore),
    // so a still-attached tap always reinstalls the handler it replaced.
    if (impl_->session != nullptr) {
        avui::RuntimeSession::EventHandler restore =
            std::move(impl_->previous);
        impl_->session->set_event_handler(std::move(restore));
        impl_->session = nullptr;
        impl_->previous = nullptr;
    }
    impl_->open = false;
}

EventTap observe_events(avui::RuntimeSession& session,
                        std::size_t capacity) {
    return EventTap{session, capacity};
}

} // namespace avui::testing
