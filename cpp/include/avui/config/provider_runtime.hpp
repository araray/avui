// Declarative provider-graph construction — validated stage-10 declarations
// to an inert ProviderManager graph (AVUI-CFG-027/028, AVUI-DAT-001…020).
#pragma once

#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/data/command.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/data/registry.hpp>
#include <avui/secrets/provider.hpp>

namespace avui::events {
class ChannelHub;
}

namespace avui::tags {
class TypeRegistry;
}

namespace avui::config {

class ProviderConstructionError : public Error {
  public:
    ProviderConstructionError(std::string provider_id,
                              std::string object_path, std::string detail);

    const std::string& provider_id() const noexcept { return provider_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string provider_id_;
    std::string object_path_;
};

struct RuntimeProviderServices {
    // Optional registry override. The core registry is used when null.
    const data::ProviderRegistry* registry = nullptr;
    events::ChannelHub* channels = nullptr;
    const tags::TypeRegistry* tag_types = nullptr;
    data::SandboxHookRegistry* sandbox_hooks = nullptr;
    std::shared_ptr<ThreadExecutor> command_executor;
    std::shared_ptr<ThreadExecutor> file_executor;
    std::shared_ptr<ThreadExecutor> callable_executor;
    data::ExecFn command_exec;
    data::ShellWarningSink shell_warning;
    // Shared ownership keeps the injected integration alive for asynchronous
    // provider work. Null is allowed until a declaration reaches a secret
    // reference, where it becomes a value-free runtime failure.
    std::shared_ptr<secrets::SecretProvider> secrets;
    // Declarative callable providers resolve by provider declaration ID.
    // An empty function result means no trusted callable was registered.
    std::function<data::CallableProvider::Fn(
        std::string_view, const nlohmann::json&,
        std::shared_ptr<secrets::SecretProvider>)>
        callable;
    std::function<data::CallableProvider::ScopedFn(
        std::string_view, const nlohmann::json&,
        std::shared_ptr<secrets::SecretProvider>)>
        scoped_callable;
    std::function<data::CallableProvider::AsyncFn(
        std::string_view, const nlohmann::json&,
        std::shared_ptr<secrets::SecretProvider>)>
        async_callable;
    std::function<data::CallableProvider::ScopedAsyncFn(
        std::string_view, const nlohmann::json&,
        std::shared_ptr<secrets::SecretProvider>)>
        scoped_async_callable;
};

class RuntimeProviderGraph {
  public:
    ~RuntimeProviderGraph();
    RuntimeProviderGraph(const RuntimeProviderGraph&) = delete;
    RuntimeProviderGraph& operator=(const RuntimeProviderGraph&) = delete;

    data::ProviderManager& manager() noexcept { return manager_; }
    const data::ProviderManager& manager() const noexcept { return manager_; }
    data::Provider* find(std::string_view id) const {
        return manager_.lookup(id);
    }
    const std::vector<std::string>& provider_order() const noexcept {
        return provider_order_;
    }
    bool started() const noexcept { return started_; }

    // Starts dependents before their sources so combined/channel/binding
    // subscribers are attached before one-shot providers can emit.
    void start();
    void stop();

  private:
    friend std::unique_ptr<RuntimeProviderGraph> instantiate_provider_graph(
        const ConstructionPlan&, Application&, RuntimeProviderServices);

    explicit RuntimeProviderGraph(Application& application)
        : manager_(application) {}

    data::ProviderManager manager_;
    std::vector<std::string> provider_order_; // dependencies first
    std::vector<std::string> started_order_;  // dependents first
    bool started_ = false;
};

// Constructs every provider without starting acquisition, spawning a process,
// subscribing a channel, or touching a terminal. The caller constructs
// bindings against manager() and calls start() only after the full graph is
// ready.
std::unique_ptr<RuntimeProviderGraph> instantiate_provider_graph(
    const ConstructionPlan& plan, Application& application,
    RuntimeProviderServices services = {});

} // namespace avui::config
