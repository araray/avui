// Declarative provider-graph construction (AVUI-CFG-027/028,
// AVUI-DAT-001…020).
#include <avui/config/provider_runtime.hpp>

#include <algorithm>
#include <cmath>
#include <limits>
#include <map>
#include <set>
#include <utility>

#include <avui/events/channels.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

std::string error_message(std::string_view provider_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.provider-construction";
    if (!provider_id.empty()) {
        message += ": provider '" + std::string(provider_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view provider_id,
                       std::string_view object_path, std::string detail) {
    throw ProviderConstructionError(std::string(provider_id),
                                    std::string(object_path),
                                    std::move(detail));
}

std::string field_path(std::string_view base, std::string_view field) {
    return std::string(base) + "/" + std::string(field);
}

std::int64_t milliseconds(const json& value, std::string_view provider_id,
                          std::string_view path, bool positive) {
    if (!value.is_number()) {
        fail(provider_id, path, "expected seconds as a number");
    }
    const double seconds = value.get<double>();
    if (!std::isfinite(seconds) || seconds < 0.0 ||
        (positive && seconds == 0.0)) {
        fail(provider_id, path,
             positive ? "expected a positive finite duration"
                      : "expected a non-negative finite duration");
    }
    const long double scaled = static_cast<long double>(seconds) * 1000.0L;
    if (scaled >
        static_cast<long double>(std::numeric_limits<std::int64_t>::max())) {
        fail(provider_id, path, "duration exceeds the runtime bound");
    }
    const std::int64_t result = static_cast<std::int64_t>(std::llround(scaled));
    if (positive && result <= 0) {
        fail(provider_id, path,
             "duration is below the runtime's one-millisecond resolution");
    }
    return result;
}

std::uint32_t uint32_field(const json& value, std::string_view provider_id,
                           std::string_view path, bool positive) {
    if (!value.is_number_integer() && !value.is_number_unsigned()) {
        fail(provider_id, path, "expected a non-negative integer");
    }
    if (!value.is_number_unsigned() && value.get<std::int64_t>() < 0) {
        fail(provider_id, path, "expected a non-negative integer");
    }
    const std::uint64_t number = value.get<std::uint64_t>();
    if ((positive && number == 0) ||
        number > std::numeric_limits<std::uint32_t>::max()) {
        fail(provider_id, path,
             positive ? "expected an integer in [1,4294967295]"
                      : "integer exceeds the runtime bound");
    }
    return static_cast<std::uint32_t>(number);
}

data::ProviderConfig provider_config(
    const std::string& id, const json& declaration,
    const data::ProviderRegistration& registration,
    std::string_view object_path) {
    data::ProviderConfig config;
    config.id = id;
    config.mode = registration.mode;
    config.default_merge = registration.default_merge == "declared"
                               ? "replace"
                               : registration.default_merge;
    config.coalesce = config.default_merge == "append"
                          ? data::CoalesceMode::AppendConcat
                          : data::CoalesceMode::LatestValue;
    const std::string type = declaration.at("type").get<std::string>();
    if (declaration.contains("mode") &&
        (type == "combined" || type == "test")) {
        config.mode = declaration.at("mode") == "pull"
                          ? data::ProviderMode::Pull
                          : data::ProviderMode::Push;
    }

    if (declaration.contains("interval")) {
        config.interval_ms = milliseconds(declaration.at("interval"), id,
                                          field_path(object_path, "interval"),
                                          true);
    }
    if (declaration.contains("interval_from")) {
        config.interval_from_start =
            declaration.at("interval_from") == "start";
    }
    if (declaration.contains("initial_delay")) {
        config.initial_delay_ms = milliseconds(
            declaration.at("initial_delay"), id,
            field_path(object_path, "initial_delay"), false);
    }
    if (declaration.contains("run_on_start")) {
        config.run_on_start = declaration.at("run_on_start").get<bool>();
    }
    if (declaration.contains("timeout")) {
        config.timeout_ms = milliseconds(declaration.at("timeout"), id,
                                         field_path(object_path, "timeout"),
                                         false);
    }
    if (declaration.contains("jitter")) {
        config.jitter = declaration.at("jitter").get<double>();
    }
    if (declaration.contains("stale_after")) {
        config.stale_after_ms = milliseconds(
            declaration.at("stale_after"), id,
            field_path(object_path, "stale_after"), true);
    }
    if (const auto retry = declaration.find("retry");
        retry != declaration.end()) {
        if (retry->contains("max")) {
            config.retry.max = uint32_field(
                retry->at("max"), id,
                field_path(field_path(object_path, "retry"), "max"), true);
        }
        if (retry->contains("backoff")) {
            config.retry.backoff = retry->at("backoff") == "fixed"
                                       ? data::BackoffKind::Fixed
                                       : data::BackoffKind::Exponential;
        }
        if (retry->contains("base")) {
            config.retry.base_ms = milliseconds(
                retry->at("base"), id,
                field_path(field_path(object_path, "retry"), "base"), true);
        }
        if (retry->contains("cap")) {
            config.retry.cap_ms = milliseconds(
                retry->at("cap"), id,
                field_path(field_path(object_path, "retry"), "cap"), true);
        }
        if (config.retry.cap_ms < config.retry.base_ms) {
            fail(id, field_path(object_path, "retry"),
                 "retry.cap must not be below retry.base");
        }
    }
    if (declaration.contains("overlap")) {
        const std::string overlap = declaration.at("overlap");
        config.overlap = overlap == "queue" ? data::OverlapPolicy::Queue
                         : overlap == "parallel"
                             ? data::OverlapPolicy::Parallel
                         : overlap == "kill" ? data::OverlapPolicy::Kill
                                              : data::OverlapPolicy::Skip;
    }
    if (declaration.contains("merge")) {
        config.default_merge = declaration.at("merge").get<std::string>();
    }
    if (declaration.contains("coalesce")) {
        const std::string coalesce = declaration.at("coalesce");
        config.coalesce = coalesce == "latest-value"
                              ? data::CoalesceMode::LatestValue
                          : coalesce == "append-concat"
                              ? data::CoalesceMode::AppendConcat
                              : data::CoalesceMode::None;
    }
    return config;
}

const std::set<std::string>& common_members() {
    static const std::set<std::string> members = {
        "coalesce",      "initial_delay", "interval", "interval_from",
        "jitter",        "merge",         "overlap",  "retry",
        "run_on_start",  "stale_after",   "timeout",  "type"};
    return members;
}

std::set<std::string> type_members(std::string_view type) {
    if (type == "static") {
        return {"value"};
    }
    if (type == "callable") {
        return {"max_parallel"};
    }
    if (type == "file") {
        return {"buffer", "encoding", "errors", "max_bytes", "mode",
                "max_parallel", "parser", "path"};
    }
    if (type == "command" || type == "command-stream") {
        std::set<std::string> members = {
            "argv",          "buffer",       "cmd",          "command",
            "cwd",           "encoding",     "env",          "env_clear",
            "errors",        "kill_grace_ms", "max_output",   "max_parallel",
            "ok_exit_codes", "parser",       "sandbox_hook", "shell",
            "stderr"};
        if (type == "command") {
            members.erase("buffer");
        }
        return members;
    }
    if (type == "system") {
        return {"metric"};
    }
    if (type == "channel") {
        return {"channel"};
    }
    if (type == "combined") {
        return {"mode", "sources", "sync"};
    }
    if (type == "test") {
        return {"mode", "repeat", "steps"};
    }
    if (type == "http") {
        return {"parser", "url"};
    }
    if (type == "stream-socket") {
        return {"buffer", "parser", "socket"};
    }
    return {};
}

void reject_unconsumed(const json& declaration, std::string_view type,
                       std::string_view id, std::string_view object_path) {
    std::set<std::string> allowed = common_members();
    const std::set<std::string> specific = type_members(type);
    allowed.insert(specific.begin(), specific.end());
    for (auto member = declaration.begin(); member != declaration.end();
         ++member) {
        if (member.key().rfind("x-", 0) == 0) {
            continue;
        }
        if (allowed.count(member.key()) == 0) {
            fail(id, field_path(object_path, member.key()),
                 "provider type '" + std::string(type) +
                     "' has no live adapter for this field");
        }
    }
}

std::pair<std::size_t, data::EvictionPolicy>
stream_buffer(const json& declaration, std::string_view id,
              std::string_view object_path) {
    std::size_t capacity = data::RecordBuffer::kDefaultCapacity;
    data::EvictionPolicy eviction = data::EvictionPolicy::DropOldest;
    const auto buffer = declaration.find("buffer");
    if (buffer == declaration.end()) {
        return {capacity, eviction};
    }
    if (buffer->contains("capacity")) {
        capacity = uint32_field(
            buffer->at("capacity"), id,
            field_path(field_path(object_path, "buffer"), "capacity"), true);
    }
    if (buffer->contains("eviction") &&
        !data::eviction_policy_from_string(
            buffer->at("eviction").get<std::string>(), eviction)) {
        fail(id, field_path(field_path(object_path, "buffer"), "eviction"),
             "unknown eviction policy");
    }
    return {capacity, eviction};
}

std::unique_ptr<data::Provider> construct_provider(
    const std::string& id, const json& declaration,
    std::string_view object_path, data::ProviderConfig config,
    const data::ProviderRegistration& registration,
    const data::ProviderRegistry& registry, RuntimeProviderGraph& graph,
    const RuntimeProviderServices& services) {
    const std::string type = declaration.at("type").get<std::string>();

    // Plugin registrations retain control of their own validated construction
    // contract; core's closed field adapter applies only to core types.
    if (registration.origin != "core" && registration.factory) {
        return registry.create(type, std::move(config), declaration,
                               {services.secrets, services.file_executor});
    }
    reject_unconsumed(declaration, type, id, object_path);
    if (type == "callable") {
        const unsigned resolver_count =
            static_cast<unsigned>(static_cast<bool>(services.callable)) +
            static_cast<unsigned>(static_cast<bool>(services.scoped_callable)) +
            static_cast<unsigned>(static_cast<bool>(services.async_callable)) +
            static_cast<unsigned>(
                static_cast<bool>(services.scoped_async_callable));
        if (resolver_count > 1) {
            fail(id, object_path,
                 "multiple trusted callable resolvers were configured");
        }
        std::optional<std::uint32_t> max_parallel;
        if (declaration.contains("max_parallel")) {
            max_parallel = uint32_field(
                declaration.at("max_parallel"), id,
                field_path(object_path, "max_parallel"), true);
        }
        if (services.callable) {
            data::CallableProvider::Fn fn =
                services.callable(id, declaration, services.secrets);
            if (fn) {
                return std::make_unique<data::CallableProvider>(
                    std::move(config), std::move(fn), max_parallel,
                    services.callable_executor);
            }
        } else if (services.scoped_callable) {
            data::CallableProvider::ScopedFn fn =
                services.scoped_callable(id, declaration, services.secrets);
            if (fn) {
                return std::make_unique<data::CallableProvider>(
                    std::move(config), std::move(fn), max_parallel,
                    services.callable_executor);
            }
        } else if (services.async_callable) {
            data::CallableProvider::AsyncFn fn =
                services.async_callable(id, declaration, services.secrets);
            if (fn) {
                return std::make_unique<data::CallableProvider>(
                    std::move(config), std::move(fn), max_parallel,
                    services.callable_executor);
            }
        } else if (services.scoped_async_callable) {
            data::CallableProvider::ScopedAsyncFn fn =
                services.scoped_async_callable(
                    id, declaration, services.secrets);
            if (fn) {
                return std::make_unique<data::CallableProvider>(
                    std::move(config), std::move(fn), max_parallel,
                    services.callable_executor);
            }
        }
        fail(id, object_path,
             "no trusted callable is registered for this provider ID");
    }
    if (type == "channel") {
        if (services.channels == nullptr) {
            fail(id, field_path(object_path, "channel"),
                 "channel provider requires an application ChannelHub");
        }
        return std::make_unique<data::ChannelProvider>(
            std::move(config), *services.channels,
            declaration.at("channel").get<std::string>(), services.tag_types);
    }
    if (type == "combined") {
        const std::string sync = declaration.value("sync", "latest-all");
        if (sync == "sequence-window") {
            fail(id, field_path(object_path, "sync"),
                 "the draft declares no sequence-window bound; refusing to "
                 "invent an unbounded join policy");
        }
        std::vector<std::string> members;
        for (std::size_t index = 0; index < declaration.at("sources").size();
             ++index) {
            const json& source = declaration.at("sources")[index];
            const std::string path = field_path(object_path, "sources") + "/" +
                                     std::to_string(index);
            if (!source.is_string() ||
                source.get_ref<const std::string&>().rfind("provider:", 0) != 0) {
                fail(id, path, "expected a whole provider: reference");
            }
            const std::string member = source.get<std::string>().substr(9);
            if (graph.manager().lookup(member) == nullptr) {
                fail(id, path,
                     "source does not name an already constructed provider");
            }
            members.push_back(member);
        }
        data::ProviderMode mode = data::ProviderMode::Push;
        if (declaration.contains("mode")) {
            mode = declaration.at("mode") == "pull" ? data::ProviderMode::Pull
                                                     : data::ProviderMode::Push;
        }
        return std::make_unique<data::CombinedProvider>(
            std::move(config), graph.manager(), std::move(members),
            sync == "latest-any"
                ? data::CombinedProvider::SyncPolicy::LatestAny
                : data::CombinedProvider::SyncPolicy::LatestAll,
            mode);
    }
    if (type == "command" || type == "command-stream") {
        data::CommandSpec command = data::command_spec_from_provider_config(
            declaration, config, type.c_str());
        if (type == "command") {
            return std::make_unique<data::CommandProvider>(
                std::move(config), std::move(command),
                services.command_executor, services.command_exec,
                services.sandbox_hooks, services.shell_warning,
                services.secrets);
        }
        const auto [capacity, eviction] =
            stream_buffer(declaration, id, object_path);
        return std::make_unique<data::CommandStreamProvider>(
            std::move(config), std::move(command), services.command_executor,
            services.command_exec, capacity, eviction,
            services.sandbox_hooks, services.shell_warning,
            services.secrets);
    }
    return registry.create(type, std::move(config), declaration,
                           {services.secrets, services.file_executor});
}

} // namespace

ProviderConstructionError::ProviderConstructionError(
    std::string provider_id, std::string object_path, std::string detail)
    : Error(
          error_message(provider_id, object_path, std::move(detail)), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      provider_id_(std::move(provider_id)),
      object_path_(std::move(object_path)) {}

RuntimeProviderGraph::~RuntimeProviderGraph() { stop(); }

void RuntimeProviderGraph::start() {
    if (started_) {
        throw data::ProviderError("READY", "start graph twice", "*");
    }
    started_ = true;
    try {
        for (auto provider = provider_order_.rbegin();
             provider != provider_order_.rend(); ++provider) {
            // Record before start so a callback exception after a partial
            // lifecycle transition still includes this provider in rollback.
            started_order_.push_back(*provider);
            manager_.start(*provider);
        }
    } catch (...) {
        stop();
        throw;
    }
}

void RuntimeProviderGraph::stop() {
    for (const std::string& id : started_order_) {
        data::Provider* provider = manager_.lookup(id);
        if (provider != nullptr &&
            provider->state() != data::ProviderState::STOPPED) {
            manager_.stop(id);
        }
    }
    started_order_.clear();
    started_ = false;
}

std::unique_ptr<RuntimeProviderGraph> instantiate_provider_graph(
    const ConstructionPlan& plan, Application& application,
    RuntimeProviderServices services) {
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto declarations = plan.value.find("declarations");
    if (declarations == plan.value.end() || !declarations->is_object()) {
        fail({}, "/declarations", "plan declarations must be an object");
    }
    const auto providers = declarations->find("providers");
    if (providers == declarations->end() || !providers->is_object()) {
        fail({}, "/declarations/providers",
             "plan provider declarations must be an object");
    }
    const auto order = plan.value.find("provider_order");
    if (order == plan.value.end() || !order->is_array()) {
        fail({}, "/provider_order", "plan provider order must be an array");
    }

    data::ProviderRegistry core_registry;
    const data::ProviderRegistry* registry = services.registry;
    if (registry == nullptr) {
        core_registry = data::make_core_provider_registry();
        registry = &core_registry;
    }
    auto graph = std::unique_ptr<RuntimeProviderGraph>(
        new RuntimeProviderGraph(application));
    std::set<std::string> constructed;
    for (std::size_t index = 0; index < order->size(); ++index) {
        const std::string order_path =
            "/provider_order/" + std::to_string(index);
        if (!(*order)[index].is_string()) {
            fail({}, order_path, "provider order entry must be a string");
        }
        const std::string id = (*order)[index].get<std::string>();
        const auto declaration = providers->find(id);
        if (declaration == providers->end()) {
            fail(id, order_path, "provider order names no declaration");
        }
        if (!constructed.insert(id).second) {
            fail(id, order_path, "duplicate provider order entry");
        }
        const std::string object_path = "/declarations/providers/" + id;
        if (!declaration->is_object() || !declaration->contains("type") ||
            !declaration->at("type").is_string()) {
            fail(id, object_path, "provider declaration requires a type");
        }
        const std::string type = declaration->at("type");
        const data::ProviderRegistration* registration = registry->lookup(type);
        if (registration == nullptr) {
            fail(id, field_path(object_path, "type"),
                 "provider type '" + type + "' is not registered");
        }
        try {
            data::ProviderConfig config = provider_config(
                id, *declaration, *registration, object_path);
            std::unique_ptr<data::Provider> provider = construct_provider(
                id, *declaration, object_path, std::move(config),
                *registration, *registry, *graph, services);
            if (declaration->contains("merge") &&
                provider->config().default_merge !=
                    declaration->at("merge").get<std::string>()) {
                fail(id, field_path(object_path, "merge"),
                     "provider type '" + type +
                         "' does not support the declared merge policy");
            }
            if (declaration->contains("coalesce")) {
                const std::string coalesce = declaration->at("coalesce");
                const data::CoalesceMode expected =
                    coalesce == "latest-value"
                        ? data::CoalesceMode::LatestValue
                    : coalesce == "append-concat"
                        ? data::CoalesceMode::AppendConcat
                        : data::CoalesceMode::None;
                if (provider->config().coalesce != expected) {
                    fail(id, field_path(object_path, "coalesce"),
                         "provider type '" + type +
                             "' cannot honor the declared coalescing policy");
                }
            }
            if (declaration->contains("mode")) {
                std::optional<data::ProviderMode> expected;
                const std::string mode = declaration->at("mode");
                if (mode == "pull" || mode == "read") {
                    expected = data::ProviderMode::Pull;
                } else if (mode == "push" || mode == "tail") {
                    expected = data::ProviderMode::Push;
                }
                if (expected.has_value() && provider->config().mode != *expected) {
                    fail(id, field_path(object_path, "mode"),
                         "provider type '" + type +
                             "' cannot honor the declared acquisition mode");
                }
            }
            graph->manager().add(std::move(provider));
        } catch (const ProviderConstructionError&) {
            throw;
        } catch (const std::exception& error) {
            fail(id, object_path, error.what());
        }
        graph->provider_order_.push_back(id);
    }
    if (constructed.size() != providers->size()) {
        for (auto provider = providers->begin(); provider != providers->end();
             ++provider) {
            if (constructed.count(provider.key()) == 0) {
                fail(provider.key(),
                     "/declarations/providers/" + provider.key(),
                     "provider declaration is absent from provider_order");
            }
        }
    }
    return graph;
}

} // namespace avui::config
