// Provider manager implementation — AVUI-DAT-001/003/004/007.
#include <avui/data/manager.hpp>

#include <algorithm>
#include <limits>

#include <avui/core/address.hpp>
#include <avui/data/buffers.hpp>

namespace avui::data {
namespace {

constexpr std::size_t kAppendConcatMaxRecords =
    RecordBuffer::kDefaultCapacity;

int quality_rank(SampleQuality quality) {
    switch (quality) {
    case SampleQuality::Good: return 0;
    case SampleQuality::Stale: return 1;
    case SampleQuality::Degraded: return 2;
    case SampleQuality::Error: return 3;
    }
    return 0;
}

std::uint64_t metadata_count(const nlohmann::json& metadata,
                             std::string_view key,
                             std::uint64_t fallback = 0) {
    const auto value = metadata.find(std::string(key));
    if (value == metadata.end()) {
        return fallback;
    }
    if (value->is_number_unsigned()) {
        return value->get<std::uint64_t>();
    }
    if (value->is_number_integer()) {
        const std::int64_t number = value->get<std::int64_t>();
        return number >= 0 ? static_cast<std::uint64_t>(number) : fallback;
    }
    return fallback;
}

std::uint64_t saturated_add(std::uint64_t left, std::uint64_t right,
                            bool& saturated) {
    if (right > std::numeric_limits<std::uint64_t>::max() - left) {
        saturated = true;
        return std::numeric_limits<std::uint64_t>::max();
    }
    return left + right;
}

Sample append_concat(const Sample& first, const Sample& latest) {
    Sample combined = latest;
    combined.value = first.value;
    combined.value.insert(combined.value.end(), latest.value.begin(),
                          latest.value.end());
    if (quality_rank(first.quality) > quality_rank(combined.quality)) {
        combined.quality = first.quality;
    }

    nlohmann::json metadata = latest.metadata;
    bool saturated = false;
    metadata["coalesced_batches"] = saturated_add(
        metadata_count(first.metadata, "coalesced_batches", 1),
        metadata_count(latest.metadata, "coalesced_batches", 1), saturated);
    metadata["sequence_first"] =
        metadata_count(first.metadata, "sequence_first", first.sequence);
    metadata["sequence_last"] = latest.sequence;
    metadata["records"] = combined.value.size();
    for (const std::string_view key : {"malformed", "skipped", "short_rows"}) {
        const std::uint64_t count = saturated_add(
            metadata_count(first.metadata, key),
            metadata_count(latest.metadata, key), saturated);
        if (count > 0) {
            metadata[std::string(key)] = count;
        }
    }
    if (saturated) {
        metadata["counter_saturated"] = true;
    }
    combined.metadata = std::move(metadata);
    return combined;
}

} // namespace

ProviderManager::ProviderManager(Application& app)
    : app_(app),
      emitter_([this] { return app_.next_sequence(); }, app.clock(),
               "runtime:provider-manager") {}

ProviderManager::~ProviderManager() {
    *alive_ = false;
    shutdown();
}

void ProviderManager::add(std::unique_ptr<Provider> provider) {
    const std::string id = provider->id();
    if (providers_.count(id) != 0) {
        // Duplicate acquisition requires an explicitly declared second
        // provider instance with its own identity (D01:DAT-022).
        throw ProviderError("CREATED", "register (duplicate id)", id);
    }
    // Assign the avui:// address (file 02 §3.5); validate the round-trip so
    // an id that cannot survive segment encoding fails at registration.
    const std::string address = "avui://app/" + encode_segment(app_.app_id()) +
                                "/provider/" + encode_segment(id);
    if (!::avui::validate(address)) {
        throw ProviderError("CREATED", "register (id not address-safe)", id);
    }
    provider->set_address(address);
    Entry entry;
    entry.provider = std::move(provider);
    entry.scope =
        &app_.root_scope().create_child(ScopeKind::Provider, "provider:" + id);
    providers_.emplace(id, std::move(entry));
}

Provider* ProviderManager::lookup(std::string_view id) const {
    const auto it = providers_.find(std::string(id));
    return it == providers_.end() ? nullptr : it->second.provider.get();
}

std::string ProviderManager::address_of(std::string_view id) const {
    const Provider* p = lookup(id);
    if (p == nullptr) {
        throw ProviderError("-", "address lookup (unknown provider)",
                            std::string(id));
    }
    return p->address();
}

std::vector<std::string> ProviderManager::provider_ids() const {
    std::vector<std::string> ids;
    ids.reserve(providers_.size());
    for (const auto& [id, entry] : providers_) {
        ids.push_back(id);
    }
    return ids;
}

ProviderManager::Entry& ProviderManager::entry_of(std::string_view id) {
    auto it = providers_.find(std::string(id));
    if (it == providers_.end()) {
        throw ProviderError("-", "access (unknown provider)", std::string(id));
    }
    return it->second;
}

ProviderManager::Entry& ProviderManager::entry_of(const Provider& provider) {
    return entry_of(provider.id());
}

ProviderContext ProviderManager::make_context(Entry& entry) {
    ProviderContext ctx;
    ctx.scheduler = &app_.scheduler();
    ctx.queue = &app_.queue();
    ctx.scope = entry.scope;
    ctx.uniform = [this] {
        return std::uniform_real_distribution<double>(0.0, 1.0)(
            jitter_engine_);
    };
    ctx.on_state_change = [this](Provider& p, const ProviderStateChange& c) {
        publish_state_change(p, c);
    };
    ctx.on_deliver = [this](Provider& p, PollResult result) {
        publish_sample(p, std::move(result));
    };
    return ctx;
}

void ProviderManager::start(std::string_view id) {
    Entry& entry = entry_of(id);
    Provider& p = *entry.provider;
    if (p.state() == ProviderState::STOPPED) {
        // Explicit re-start (Table 7.3): fresh acquisition cycle — a fresh
        // provider scope replaces the cancelled one (the torn-down scope
        // stays as an inert child of the root scope; the M0 Scope has no
        // remove-child, same caveat as M3a widget scopes).
        entry.scope = &app_.root_scope().create_child(ScopeKind::Provider,
                                                      "provider:" + p.id());
    }
    p.start(make_context(entry));
}

void ProviderManager::stop(std::string_view id, std::string reason) {
    Entry& entry = entry_of(id);
    entry.provider->stop(std::move(reason));
    if (entry.pending.has_value()) {
        entry.provider->note_dropped_post();
    }
    entry.pending.reset();
    entry.append_concat_sealed = false;
    // The application root owns provider scopes. A normal application
    // shutdown tears down and destroys those children before an embedding
    // necessarily destroys its ProviderManager. The provider's registered
    // scope cleanup has already stopped it in that state, so consult the
    // still-live root marker before touching the non-owning child pointer
    // (AVUI-RUN-035/036, AVUI-DAT-003).
    if (!app_.root_scope().torn_down() && entry.scope != nullptr &&
        !entry.scope->torn_down()) {
        entry.scope->teardown();
    }
    if (app_.root_scope().torn_down()) {
        entry.scope = nullptr;
    }
}

ProviderRefreshResult
ProviderManager::request_refresh(std::string_view id) {
    Entry& entry = entry_of(id);
    Provider& provider = *entry.provider;
    if (shutdown_) {
        return ProviderRefreshResult::failed(
            "provider manager is shut down");
    }
    if (!provider.supports_manual_refresh()) {
        return ProviderRefreshResult::failed(
            "provider '" + provider.id() + "' is not manually refreshable");
    }
    if (provider.state() == ProviderState::CREATED ||
        provider.state() == ProviderState::STOPPED) {
        start(id);
    }
    return provider.request_refresh();
}

void ProviderManager::start_all() {
    for (const auto& id : provider_ids()) {
        start(id);
    }
}

void ProviderManager::stop_all() {
    for (const auto& id : provider_ids()) {
        stop(id);
    }
}

void ProviderManager::shutdown() {
    if (shutdown_) {
        return;
    }
    shutdown_ = true;
    stop_all();
}

ProviderManager::SubscriptionId
ProviderManager::subscribe(std::string_view provider_id,
                           std::function<void(const Sample&)> callback) {
    Entry& entry = entry_of(provider_id);
    const SubscriptionId id = next_sub_id_++;
    entry.sample_subs.emplace_back(id, std::move(callback));
    return id;
}

ProviderManager::SubscriptionId
ProviderManager::subscribe_state(std::string_view provider_id,
                                 std::function<void(const Event&)> callback) {
    Entry& entry = entry_of(provider_id);
    const SubscriptionId id = next_sub_id_++;
    entry.state_subs.emplace_back(id, std::move(callback));
    return id;
}

bool ProviderManager::unsubscribe(SubscriptionId id) {
    for (auto& [pid, entry] : providers_) {
        const auto erase_from = [id](auto& subs) {
            const auto it =
                std::find_if(subs.begin(), subs.end(),
                             [id](const auto& s) { return s.first == id; });
            if (it == subs.end()) {
                return false;
            }
            subs.erase(it);
            return true;
        };
        if (erase_from(entry.sample_subs) || erase_from(entry.state_subs)) {
            return true;
        }
    }
    return false;
}

void ProviderManager::publish_state_change(
    Provider& provider, const ProviderStateChange& change) {
    // AVUI-DAT-007: every transition publishes provider.state.changed with
    // the provider address, previous/current state, reason code, and error
    // digest where applicable.
    const nlohmann::json payload = {
        {"provider", provider.address()},
        {"provider_id", provider.id()},
        {"from", json_spelling(change.from)},
        {"to", json_spelling(change.to)},
        {"reason", change.reason},
        {"error",
         change.error_digest.empty()
             ? nlohmann::json(nullptr)
             : nlohmann::json(change.error_digest)},
        {"restarts", change.restart_count}};
    const Event event = emitter_.emit("provider.state.changed", payload,
                                      provider.address());
    if (state_observer_) {
        state_observer_(event);
    }
    // The bindable fan-out rides lane 2 like every provider-originated
    // delivery (AVUI-DAT-001).
    Entry& entry = entry_of(provider);
    if (entry.state_subs.empty()) {
        return;
    }
    std::weak_ptr<bool> alive(alive_);
    Message msg;
    msg.lane = Lane::Provider;
    const std::string id = provider.id();
    msg.fn = [this, alive, id, event] {
        auto keep = alive.lock();
        if (!keep || !*keep) {
            return;
        }
        auto it = providers_.find(id);
        if (it == providers_.end()) {
            return;
        }
        const auto subs = it->second.state_subs; // snapshot: callbacks may
                                                 // unsubscribe reentrantly
        for (const auto& [sub_id, cb] : subs) {
            cb(event);
        }
    };
    if (app_.queue().post(std::move(msg)) == PostResult::Rejected) {
        entry.provider->note_dropped_post();
    }
}

void ProviderManager::publish_sample(Provider& provider, PollResult result) {
    Entry& entry = entry_of(provider);
    // Table 7.3 STOPPING cleanup: queue posts from the provider's context
    // are rejected after stop (counted, never delivered).
    if (provider.state() == ProviderState::STOPPING ||
        provider.state() == ProviderState::STOPPED) {
        provider.note_dropped_post();
        return;
    }

    // The manager normalizes envelope wrapping + error classification
    // (§7.1.1): quality is assigned from lifecycle state and the result
    // (Table 7.5).
    Sample sample;
    sample.value = result.value;
    sample.timestamp_ms = app_.clock().now_ms(); // monotonic (AVUI-DAT-009)
    sample.sequence = provider.next_sequence();
    sample.source_id = provider.address();
    sample.quality = !result.ok          ? SampleQuality::Error
                     : result.degraded   ? SampleQuality::Degraded
                                         : SampleQuality::Good;
    sample.metadata = result.metadata.is_object() ? result.metadata
                                                  : nlohmann::json::object();
    if (result.exit_code.has_value()) {
        sample.metadata["exit_code"] = *result.exit_code;
    }
    if (result.duration_ms.has_value()) {
        sample.metadata["duration_ms"] = *result.duration_ms;
    }
    if (result.malformed > 0) {
        sample.metadata["malformed"] = result.malformed;
    }
    if (!result.ok) {
        sample.metadata["error"] = result.error;
    }

    if (entry.sample_subs.empty()) {
        return; // no consumers: the acquisition still ran (AVUI-DAT-004)
    }

    std::weak_ptr<bool> alive(alive_);
    Message msg;
    msg.lane = Lane::Provider;
    const std::string id = provider.id();
    if (provider.config().coalesce == CoalesceMode::LatestValue) {
        // Latest-value coalescing (Table 7.9 `coalesce`): the pending slot
        // always carries the NEWEST envelope, so a coalesced post upgrades
        // the queued delivery instead of resurrecting a stale one.
        entry.pending = sample;
        msg.coalesce_key = "provider-sample:" + id;
        msg.fn = [this, alive, id] {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            auto it = providers_.find(id);
            if (it == providers_.end() || !it->second.pending.has_value()) {
                return;
            }
            const Sample s = *it->second.pending;
            it->second.pending.reset();
            it->second.provider->note_sample_posted();
            const auto subs = it->second.sample_subs; // snapshot
            for (const auto& [sub_id, cb] : subs) {
                cb(s);
            }
        };
    } else if (provider.config().coalesce == CoalesceMode::AppendConcat &&
               sample.value.is_array()) {
        bool use_pending = false;
        if (!entry.pending.has_value()) {
            entry.pending = sample;
            entry.append_concat_sealed =
                sample.value.size() >= kAppendConcatMaxRecords;
            use_pending = true;
        } else if (!entry.append_concat_sealed) {
            const std::size_t pending_size = entry.pending->value.size();
            const std::size_t incoming_size = sample.value.size();
            if (pending_size <= kAppendConcatMaxRecords &&
                incoming_size <= kAppendConcatMaxRecords - pending_size) {
                entry.pending = append_concat(*entry.pending, sample);
                entry.append_concat_sealed =
                    entry.pending->value.size() >= kAppendConcatMaxRecords;
                use_pending = true;
            } else {
                // Keep the already queued aggregate bounded. This envelope
                // uses ordinary lane admission, and later arrivals do the
                // same until the aggregate drains, preserving record order.
                entry.append_concat_sealed = true;
            }
        }
        if (use_pending) {
            msg.coalesce_key = "provider-batch:" + id;
            msg.fn = [this, alive, id] {
                auto keep = alive.lock();
                if (!keep || !*keep) {
                    return;
                }
                auto it = providers_.find(id);
                if (it == providers_.end() ||
                    !it->second.pending.has_value()) {
                    return;
                }
                const Sample selected = *it->second.pending;
                it->second.pending.reset();
                it->second.append_concat_sealed = false;
                it->second.provider->note_sample_posted();
                const auto subs = it->second.sample_subs;
                for (const auto& [sub_id, cb] : subs) {
                    cb(selected);
                }
            };
        } else {
            msg.fn = [this, alive, id, sample = std::move(sample)] {
                auto keep = alive.lock();
                if (!keep || !*keep) {
                    return;
                }
                auto it = providers_.find(id);
                if (it == providers_.end()) {
                    return;
                }
                if (it->second.provider->state() == ProviderState::STOPPING ||
                    it->second.provider->state() == ProviderState::STOPPED) {
                    it->second.provider->note_dropped_post();
                    return;
                }
                it->second.provider->note_sample_posted();
                const auto subs = it->second.sample_subs;
                for (const auto& [sub_id, cb] : subs) {
                    cb(sample);
                }
            };
        }
    } else {
        // Explicit none, plus non-batch values under append-concat: every
        // envelope is delivered through ordinary bounded lane admission.
        msg.fn = [this, alive, id, sample = std::move(sample)] {
            auto keep = alive.lock();
            if (!keep || !*keep) {
                return;
            }
            auto it = providers_.find(id);
            if (it == providers_.end()) {
                return;
            }
            if (it->second.provider->state() == ProviderState::STOPPING ||
                it->second.provider->state() == ProviderState::STOPPED) {
                it->second.provider->note_dropped_post();
                return;
            }
            it->second.provider->note_sample_posted();
            const auto subs = it->second.sample_subs; // snapshot
            for (const auto& [sub_id, cb] : subs) {
                cb(sample);
            }
        };
    }
    const PostResult posted = app_.queue().post(std::move(msg));
    if (posted == PostResult::Rejected) {
        entry.provider->note_dropped_post();
        entry.pending.reset();
        entry.append_concat_sealed = false;
    }
}

} // namespace avui::data
