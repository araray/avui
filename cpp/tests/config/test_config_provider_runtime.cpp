// Declarative provider-graph construction tests (AVUI-CFG-027/028,
// AVUI-DAT-001…020).
#include <gtest/gtest.h>

#include <string_view>
#include <vector>

#include <avui/config/provider_runtime.hpp>
#include <avui/data/registry.hpp>
#include <avui/events/channels.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/builtins.hpp>

#include "../test_async.hpp"

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed =
        parse_app_source(source, "provider-runtime-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("test source did not parse");
    }
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        throw std::runtime_error("test source did not produce a clean plan");
    }
    return std::move(*built.plan);
}

TEST(ConfigProviderRuntime, ConstructsInertGraphThenStartsDependentsFirst) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  left: {type: static, value: 1}
  right: {type: static, value: 2}
  pair:
    type: combined
    sources: [provider:left, provider:right]
    sync: latest-all
  ticks: {type: timer, interval: 0.1, jitter: 0}
  scripted:
    type: test
    steps: [{kind: value, value: scripted}]
  bus: {type: channel, channel: user.metrics}
views: {}
)");
    VirtualClock clock;
    Application application("providers", clock);
    events::ChannelHub channels;
    RuntimeProviderServices services;
    services.channels = &channels;
    auto graph = instantiate_provider_graph(plan, application, services);

    ASSERT_EQ(graph->manager().size(), 6u);
    EXPECT_FALSE(graph->started());
    for (const std::string& id : graph->provider_order()) {
        ASSERT_NE(graph->find(id), nullptr);
        EXPECT_EQ(graph->find(id)->state(), data::ProviderState::CREATED);
        EXPECT_EQ(graph->find(id)->counters().polls, 0u);
    }

    std::vector<data::Sample> pair;
    std::vector<data::Sample> scripted;
    std::vector<data::Sample> bus;
    std::vector<data::Sample> ticks;
    graph->manager().subscribe("pair",
                               [&](const data::Sample& sample) {
                                   pair.push_back(sample);
                               });
    graph->manager().subscribe(
        "scripted", [&](const data::Sample& sample) {
            scripted.push_back(sample);
        });
    graph->manager().subscribe("bus",
                               [&](const data::Sample& sample) {
                                   bus.push_back(sample);
                               });
    graph->manager().subscribe("ticks",
                               [&](const data::Sample& sample) {
                                   ticks.push_back(sample);
                               });

    graph->start();
    EXPECT_TRUE(graph->started());
    application.drain(4096);
    ASSERT_EQ(pair.size(), 1u);
    EXPECT_EQ(pair[0].value, nlohmann::json({{"left", 1}, {"right", 2}}));
    ASSERT_EQ(scripted.size(), 1u);
    EXPECT_EQ(scripted[0].value, "scripted");

    EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                         "test:provider-runtime",
                         EventEmitterOrigin::Application};
    channels.publish(emitter.emit("user.metrics", {{"cpu", 12}}), nullptr);
    application.drain(4096);
    ASSERT_EQ(bus.size(), 1u);
    EXPECT_EQ(bus[0].value.at("payload"), nlohmann::json({{"cpu", 12}}));

    clock.set_ms(100);
    application.drain(4096);
    ASSERT_EQ(ticks.size(), 1u);
    EXPECT_EQ(ticks[0].value.at("tick"), 0);

    graph->stop();
    EXPECT_FALSE(graph->started());
    for (const std::string& id : graph->provider_order()) {
        EXPECT_EQ(graph->find(id)->state(), data::ProviderState::STOPPED);
    }
    EXPECT_EQ(channels.subscriber_count(), 0u);
}

TEST(ConfigProviderRuntime, ConvertsSecondsAndConstructsCommandWithoutRunning) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  job:
    type: command
    argv: [/bin/true]
    interval: 1.25
    interval_from: start
    initial_delay: 0.5
    run_on_start: false
    timeout: 2.5
    jitter: 0.25
    stale_after: 4
    retry: {max: 4, backoff: fixed, base: 0.2, cap: 2}
    overlap: parallel
    max_parallel: 2
    encoding: utf-8
    errors: strict
views: {}
)");
    VirtualClock clock;
    Application application("command-config", clock);
    auto graph = instantiate_provider_graph(plan, application);
    auto* command = dynamic_cast<data::CommandProvider*>(graph->find("job"));
    ASSERT_NE(command, nullptr);
    const data::ProviderConfig& config = command->config();
    EXPECT_EQ(config.interval_ms, 1250);
    EXPECT_TRUE(config.interval_from_start);
    EXPECT_EQ(config.initial_delay_ms, 500);
    EXPECT_FALSE(config.run_on_start);
    EXPECT_EQ(config.timeout_ms, 2500);
    EXPECT_DOUBLE_EQ(config.jitter, 0.25);
    EXPECT_EQ(config.stale_after_ms, 4000);
    EXPECT_EQ(config.retry.max, 4u);
    EXPECT_EQ(config.retry.backoff, data::BackoffKind::Fixed);
    EXPECT_EQ(config.retry.base_ms, 200);
    EXPECT_EQ(config.retry.cap_ms, 2000);
    EXPECT_EQ(config.overlap, data::OverlapPolicy::Parallel);
    EXPECT_EQ(command->command_spec().max_parallel, 2u);
    EXPECT_EQ(command->command_spec().encoding, "utf-8");
    EXPECT_EQ(command->command_spec().errors, "strict");
    EXPECT_EQ(command->counters().polls, 0u);
}

TEST(ConfigProviderRuntime, ConstructsExactCommandStreamCoalescingModes) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  default-batches: {type: command-stream, argv: [/bin/true]}
  declared-batches:
    type: command-stream
    argv: [/bin/true]
    coalesce: append-concat
  exact-envelopes:
    type: command-stream
    argv: [/bin/true]
    coalesce: none
views: {}
)");
    VirtualClock clock;
    Application application("stream-coalescing", clock);
    auto graph = instantiate_provider_graph(plan, application);
    EXPECT_EQ(graph->find("default-batches")->config().coalesce,
              data::CoalesceMode::AppendConcat);
    EXPECT_EQ(graph->find("declared-batches")->config().coalesce,
              data::CoalesceMode::AppendConcat);
    EXPECT_EQ(graph->find("exact-envelopes")->config().coalesce,
              data::CoalesceMode::None);
}

TEST(ConfigProviderRuntime, RejectsLatestValueForCommandStreamBatches) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  lossy:
    type: command-stream
    argv: [/bin/true]
    coalesce: latest-value
views: {}
)");
    VirtualClock clock;
    Application application("stream-lossy", clock);
    EXPECT_THROW(instantiate_provider_graph(plan, application),
                 ProviderConstructionError);
}

TEST(ConfigProviderRuntime, ConstructsParsedBoundedFileTail) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  log:
    type: file
    path: /tmp/avui-not-opened-during-construction.log
    mode: tail
    interval: 0.25
    encoding: utf-8
    errors: strict
    parser: {kind: lines, strip: true, skip_empty: true}
    buffer: {capacity: 7, eviction: block}
    coalesce: append-concat
views: {}
)");
    VirtualClock clock;
    Application application("file-config", clock);
    auto graph = instantiate_provider_graph(plan, application);
    auto* file = dynamic_cast<data::FileProvider*>(graph->find("log"));
    ASSERT_NE(file, nullptr);
    EXPECT_EQ(file->file_mode(), data::FileMode::Tail);
    EXPECT_EQ(file->file_spec().encoding, "utf-8");
    EXPECT_EQ(file->file_spec().errors, "strict");
    EXPECT_EQ(file->file_spec().parser.kind, "lines");
    EXPECT_EQ(file->file_spec().parser.options.at("strip"), true);
    EXPECT_EQ(file->buffer().capacity(), 7u);
    EXPECT_EQ(file->buffer().policy(), data::EvictionPolicy::Block);
    EXPECT_EQ(file->config().coalesce, data::CoalesceMode::AppendConcat);
}

TEST(ConfigProviderRuntime,
     FileRuntimeConsumesParallelBoundAndInjectedExecutor) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  snapshot:
    type: file
    path: /tmp/avui-file-executor-injection.log
    mode: read
    overlap: parallel
    max_parallel: 2
    jitter: 0
views: {}
)");
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    executor->shutdown();
    RuntimeProviderServices services;
    services.file_executor = executor;
    VirtualClock clock;
    Application application("file-executor-config", clock);
    auto graph = instantiate_provider_graph(plan, application, services);
    auto* file = dynamic_cast<data::FileProvider*>(graph->find("snapshot"));
    ASSERT_NE(file, nullptr);
    ASSERT_TRUE(file->file_spec().max_parallel.has_value());
    EXPECT_EQ(*file->file_spec().max_parallel, 2u);

    std::vector<data::Sample> samples;
    graph->manager().subscribe(
        "snapshot",
        [&](const data::Sample& sample) { samples.push_back(sample); });
    graph->start();
    ASSERT_TRUE(test_support::wait_until(
        application, [&] { return samples.size() == 1; }));
    ASSERT_EQ(samples.size(), 1u);
    EXPECT_EQ(samples.front().quality, data::SampleQuality::Error);
    EXPECT_EQ(file->file_counters().executor_rejected, 1u);
}

TEST(ConfigProviderRuntime, ResolvesTrustedCallableByDeclarationId) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {computed: {type: callable}}
views: {}
)");
    VirtualClock clock;
    Application application("callable", clock);
    RuntimeProviderServices services;
    class CallableSecrets final : public secrets::SecretProvider {
      public:
        secrets::SecretResult resolve(std::string_view,
                                      std::string_view) override {
            return secrets::SecretResult::failure(
                secrets::SecretError::NotFound);
        }
        std::vector<std::string> configured_providers() const override {
            return {"vault"};
        }
        secrets::SecretProbeResult probe(std::string_view) override {
            return secrets::SecretProbeResult::reachable_result();
        }
    };
    auto secret_provider = std::make_shared<CallableSecrets>();
    services.secrets = secret_provider;
    bool received_secret_service = false;
    services.callable = [&](std::string_view id, const nlohmann::json&,
                            std::shared_ptr<secrets::SecretProvider> injected) {
        received_secret_service = injected == secret_provider;
        return id == "computed"
                   ? data::CallableProvider::Fn(
                         [] { return data::PollResult::good(42); })
                   : data::CallableProvider::Fn{};
    };
    auto graph = instantiate_provider_graph(plan, application, services);
    EXPECT_TRUE(received_secret_service);
    std::vector<data::Sample> samples;
    graph->manager().subscribe(
        "computed", [&](const data::Sample& sample) {
            samples.push_back(sample);
        });
    graph->start();
    ASSERT_TRUE(test_support::wait_until(
        application, [&] { return samples.size() == 1; }));
    ASSERT_EQ(samples.size(), 1u);
    EXPECT_EQ(samples[0].value, 42);
}

TEST(ConfigProviderRuntime, ResolvesAsyncCallableAndConsumesParallelBound) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  computed:
    type: callable
    overlap: parallel
    max_parallel: 2
views: {}
)");
    VirtualClock clock;
    Application application("async-callable", clock);
    RuntimeProviderServices services;
    services.async_callable =
        [](std::string_view id, const nlohmann::json&,
           std::shared_ptr<secrets::SecretProvider>) {
            return id == "computed"
                       ? data::CallableProvider::AsyncFn([] {
                             return std::async(std::launch::deferred, [] {
                                 return data::PollResult::good("async");
                             });
                         })
                       : data::CallableProvider::AsyncFn{};
        };
    auto graph = instantiate_provider_graph(plan, application, services);
    auto* callable =
        dynamic_cast<data::CallableProvider*>(graph->find("computed"));
    ASSERT_NE(callable, nullptr);
    ASSERT_TRUE(callable->max_parallel().has_value());
    EXPECT_EQ(*callable->max_parallel(), 2u);

    std::vector<data::Sample> samples;
    graph->manager().subscribe(
        "computed",
        [&](const data::Sample& sample) { samples.push_back(sample); });
    graph->start();
    ASSERT_TRUE(test_support::wait_until(
        application, [&] { return samples.size() == 1; }));
    EXPECT_EQ(samples.front().value, "async");
}

TEST(ConfigProviderRuntime, PluginFactoriesReceiveTheInjectedSecretService) {
    ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {fixed: {type: static, value: "${secret:vault/key}"}}
views: {}
)");
    plan.value["declarations"]["providers"]["fixed"]["type"] =
        "secret-aware";

    class PluginSecrets final : public secrets::SecretProvider {
      public:
        secrets::SecretResult resolve(std::string_view,
                                      std::string_view) override {
            return secrets::SecretResult::failure(
                secrets::SecretError::NotFound);
        }
        std::vector<std::string> configured_providers() const override {
            return {"vault"};
        }
        secrets::SecretProbeResult probe(std::string_view) override {
            return secrets::SecretProbeResult::reachable_result();
        }
    };
    auto secret_provider = std::make_shared<PluginSecrets>();
    std::shared_ptr<secrets::SecretProvider> observed;
    std::string observed_reference;
    data::ProviderRegistration registration;
    registration.name = "secret-aware";
    registration.origin = "plugin:test";
    registration.factory =
        [&](data::ProviderConfig config, const nlohmann::json& declaration,
            data::ProviderFactoryServices services) {
            observed = std::move(services.secrets);
            observed_reference = declaration.at("value").get<std::string>();
            return std::make_unique<data::StaticProvider>(
                std::move(config), declaration.at("value"));
        };
    data::ProviderRegistry registry;
    ASSERT_TRUE(registry.add(std::move(registration)).ok);
    RuntimeProviderServices services;
    services.registry = &registry;
    services.secrets = secret_provider;
    VirtualClock clock;
    Application application("plugin-secrets", clock);
    auto graph = instantiate_provider_graph(plan, application, services);
    EXPECT_EQ(observed, secret_provider);
    EXPECT_EQ(observed_reference, "${secret:vault/key}");
    ASSERT_NE(graph->find("fixed"), nullptr);
}

TEST(ConfigProviderRuntime,
     OptionalProviderUsesOneExactRegistryFromValidationThroughAcquisition) {
    WidgetRegistry widgets;
    ASSERT_TRUE(widgets::register_builtin_widgets(widgets).ok);
    data::ProviderRegistry providers = data::make_core_provider_registry();
    std::size_t factory_calls = 0;
    data::ProviderRegistration http;
    http.name = "http";
    http.mode = data::ProviderMode::Pull;
    http.default_merge = "replace";
    http.optional_capability = true;
    http.origin = "extension:test-http";
    http.factory = [&](data::ProviderConfig config,
                       const nlohmann::json& declaration,
                       data::ProviderFactoryServices) {
        ++factory_calls;
        return std::make_unique<data::StaticProvider>(
            std::move(config), declaration.at("url"));
    };
    ASSERT_TRUE(providers.add(std::move(http)).ok);

    const DeclarativeCatalog catalog =
        declarative_catalog(widgets, providers);
    SourceResult stage = parse_app_source(R"(
schema: avui.app/v1
application: {name: Network Extension, id: com.example.network, profile: trusted}
settings: {capabilities: [network.http]}
providers:
  endpoint: {type: http, url: "https://example.invalid/status"}
views: {}
)",                                      "provider-extension-test.yaml");
    ASSERT_TRUE(stage.document.has_value());

    RegistryValidationOptions registry_options;
    registry_options.catalog = catalog;
    stage = validate_app_registry(std::move(*stage.document),
                                  registry_options);
    ASSERT_TRUE(stage.ok());
    stage = validate_app_references(std::move(*stage.document),
                                    registry_options);
    ASSERT_TRUE(stage.ok());

    SemanticValidationOptions semantic_options;
    semantic_options.catalog = catalog;
    stage = validate_app_semantics(std::move(*stage.document),
                                   semantic_options);
    ASSERT_TRUE(stage.ok());

    SecurityValidationOptions security_options;
    security_options.trust = TrustStance::Trusted;
    security_options.granted_capabilities.insert("network.http");
    security_options.check_file_permissions = false;
    stage = validate_app_security(std::move(*stage.document),
                                  security_options);
    ASSERT_TRUE(stage.ok());

    ConstructionPlanOptions construction_options;
    construction_options.catalog = catalog;
    ConstructionResult constructed = build_app_construction_plan(
        std::move(*stage.document), construction_options);
    ASSERT_TRUE(constructed.ok());
    EXPECT_EQ(factory_calls, 0u);

    RuntimeProviderServices services;
    services.registry = &providers;
    VirtualClock clock;
    Application application("network-extension", clock);
    auto graph = instantiate_provider_graph(*constructed.plan, application,
                                            services);
    EXPECT_EQ(factory_calls, 1u);

    std::vector<data::Sample> samples;
    graph->manager().subscribe(
        "endpoint", [&](const data::Sample& sample) {
            samples.push_back(sample);
        });
    graph->start();
    application.drain(4096);
    ASSERT_EQ(samples.size(), 1u);
    EXPECT_EQ(samples.front().value, "https://example.invalid/status");
}

TEST(ConfigProviderRuntime, PullCombinedPollsLatestMemberSnapshot) {
    const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  left: {type: static, value: 1}
  right: {type: static, value: 2}
  pair:
    type: combined
    mode: pull
    interval: 0.1
    jitter: 0
    sources: [provider:left, provider:right]
    sync: latest-all
views: {}
)");
    VirtualClock clock;
    Application application("pull-combined", clock);
    auto graph = instantiate_provider_graph(plan, application);
    std::vector<data::Sample> samples;
    graph->manager().subscribe(
        "pair", [&](const data::Sample& sample) { samples.push_back(sample); });
    graph->start();
    application.drain(4096);
    EXPECT_TRUE(samples.empty());
    clock.set_ms(100);
    application.drain(4096);
    ASSERT_EQ(samples.size(), 1u);
    EXPECT_EQ(samples[0].value,
              nlohmann::json({{"left", 1}, {"right", 2}}));
}

TEST(ConfigProviderRuntime, RejectsCorruptOrderAndUnrepresentableFields) {
    ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {fixed: {type: static, value: 1}}
views: {}
)");
    plan.value["provider_order"] = nlohmann::json::array();
    VirtualClock clock;
    Application application("provider-errors", clock);
    try {
        (void)instantiate_provider_graph(plan, application);
        FAIL() << "expected a provider construction failure";
    } catch (const ProviderConstructionError& error) {
        EXPECT_EQ(error.provider_id(), "fixed");
        EXPECT_EQ(error.object_path(), "/declarations/providers/fixed");
    }

    const ConstructionPlan unsupported = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  file: {type: file, path: /tmp/input, encoding: latin-1}
views: {}
)");
    EXPECT_THROW(instantiate_provider_graph(unsupported, application),
                 ProviderConstructionError);

    const ConstructionPlan unsupported_command = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  command: {type: command, argv: [/bin/true], encoding: latin-1}
views: {}
)");
    EXPECT_THROW(
        instantiate_provider_graph(unsupported_command, application),
        ProviderConstructionError);

    const ConstructionPlan no_callable = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {computed: {type: callable}}
views: {}
)");
    EXPECT_THROW(instantiate_provider_graph(no_callable, application),
                 ProviderConstructionError);

    const ConstructionPlan ignored_policy = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {fixed: {type: static, value: 1, merge: append}}
views: {}
)");
    EXPECT_THROW(instantiate_provider_graph(ignored_policy, application),
                 ProviderConstructionError);
}

} // namespace
} // namespace avui::config::test
