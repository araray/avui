// AVUI typed pub/sub channels (§5.6.9, AVUI-EVT-013) — typed channels
// complementing direct routing: subscriptions are lifecycle-scoped to an
// application/view/widget/provider/command scope and cancelled with that
// scope (file 03 §4.4.2), and channel selectors compile through the shared
// bounded predicate core (`event-pattern @ tag-query`, tags::compile_combined,
// AVUI-TAG-012).
//
// Broadcast is NEVER the path for focused keyboard input (D01:EVT-022):
// subscriptions whose event pattern can match the keyboard category
// (`input.key.*`) are rejected, and the hub refuses to publish keyboard
// events — keyboard routing is exactly the chain of §5.6.6 (avui::events::
// Router), so a misbehaving subscriber cannot steal keystrokes.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string_view>
#include <vector>

#include <avui/runtime/event.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/tags/predicate.hpp>

namespace avui::events {

class ChannelHub {
  public:
    // `emitter` is reserved for subscription diagnostics; the hub does not
    // itself emit Table 5.9 events in M2d.
    ChannelHub() = default;

    ChannelHub(const ChannelHub&) = delete;
    ChannelHub& operator=(const ChannelHub&) = delete;

    using Callback =
        std::function<void(const Event&, const tags::TaggableNode*)>;
    using SubscriptionId = std::uint64_t;

    struct SubscribeResult {
        std::optional<SubscriptionId> id;
        std::vector<tags::Diagnostic>
            diagnostics; // compile errors and lint warnings surface here
        bool ok() const noexcept { return id.has_value(); }
    };

    // Subscribe to events matching `selector_text` (`event-pattern @
    // tag-query`; the query filters the originating widget, §5.6.9). The
    // subscription is lifecycle-scoped: it is cancelled when `lifetime`
    // tears down (AVUI-EVT-013, file 03 §4.4.2). Keyboard-category patterns
    // are rejected (D01:EVT-022).
    SubscribeResult subscribe(Scope& lifetime, std::string_view selector_text,
                              const tags::TypeRegistry* types,
                              Callback callback);

    bool unsubscribe(SubscriptionId id);
    std::size_t subscriber_count() const { return subscriptions_.size(); }

    // Publish an event from an originating widget (may be null; a selector
    // with a tag-query half then cannot match). Keyboard-category events are
    // refused (D01:EVT-022) — they route through avui::events::Router only.
    // Returns the number of subscribers notified.
    std::size_t publish(const Event& event, const tags::TaggableNode* origin);

  private:
    struct Subscription {
        SubscriptionId id;
        tags::CombinedSelector selector;
        Callback callback;
    };

    std::vector<Subscription> subscriptions_;
    SubscriptionId next_id_ = 1;
};

} // namespace avui::events
