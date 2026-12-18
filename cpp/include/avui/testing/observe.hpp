// AVUI event observation tap (AVUI-TEST-044) — the C++ mirror of
// Python's avui.testing.events EventTap / observe_events: a bounded ring
// of every event dispatched through a RuntimeSession's event-handler
// seam, recorded as default-policy-redacted Schema 5.3 JSON while
// observation never changes runtime behavior — the tap records first and
// then forwards every event to the previously installed handler. Records
// are redacted with the same default avui::data::Redactor policy the
// application recorder applies before retention (AVUI-DAT-040); the ring
// evicts the oldest record on overflow and counts it, never silently.
//
// close() restores the previous handler unconditionally — RuntimeSession
// exposes no handler identity marker, the documented divergence from
// Python's marker-checked restore — and is idempotent. A default
// constructed tap observes events pushed to it directly, with no session
// attachment.
//
// Not part of avui_core: the testing component owns this.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/session.hpp>

namespace avui::testing {

// Bounded ring tap over the dispatched event stream.
class EventTap {
  public:
    static constexpr std::size_t kDefaultTapCapacity = 4096;

    explicit EventTap(std::size_t capacity = kDefaultTapCapacity);
    ~EventTap();

    EventTap(const EventTap&) = delete;
    EventTap& operator=(const EventTap&) = delete;
    EventTap(EventTap&& other) noexcept;
    EventTap& operator=(EventTap&&) = delete;

    // Ring bound; 4096 by default, always positive.
    std::size_t capacity() const;
    // True until close(); a closed tap captures nothing.
    bool open() const;
    // Records one event as a redacted Schema 5.3 JSON record; when the
    // ring is full the oldest record is evicted and the overflow is
    // counted.
    void observe(const avui::Event& event);
    const std::vector<nlohmann::json>& events() const;
    std::uint64_t observed_count() const;
    std::uint64_t overflow_count() const;
    // Census json: {capacity, captured, observed, overflow}.
    nlohmann::json to_json() const;
    // Detaches from the session (restoring the previously installed
    // handler, when attached) and stops capturing. Idempotent.
    void close();

  private:
    friend EventTap observe_events(avui::RuntimeSession& session,
                                   std::size_t capacity);

    // The tap's whole mutable state lives behind a shared_ptr: the
    // handler installed at the session seam captures this handle, so the
    // observing lambda stays valid across the tap being returned or moved.
    struct Impl;
    std::shared_ptr<Impl> impl_;

    explicit EventTap(avui::RuntimeSession& session, std::size_t capacity);
};

// Attaches a fresh tap at the session's event-handler seam: every
// dispatched event is recorded (redacted) and then forwarded to the
// previously installed handler, so observation never changes behavior.
EventTap observe_events(avui::RuntimeSession& session,
                        std::size_t capacity = EventTap::kDefaultTapCapacity);

} // namespace avui::testing
