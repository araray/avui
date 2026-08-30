// Qualified-name custom-widget work delegation — file 05 §6.5,
// AVUI-WID-034. Calls cross the widget/runtime boundary as bounded exact JSON
// plus a stable qualified function name; executable callable objects never
// enter configuration, persistence, or task descriptors. Work runs on the
// bounded runtime executor and completion is delivered on queue lane 2.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/executor.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui {

constexpr std::size_t kWidgetWorkerMaxValueBytes = 1024 * 1024;
constexpr std::size_t kWidgetWorkerMaxNodes = 100'000;
constexpr std::size_t kWidgetWorkerMaxDepth = 64;
constexpr std::int64_t kWidgetWorkerDefaultCompletionTimeoutMs = 30000;

using WidgetWorkerFunction =
    nlohmann::json (*)(const nlohmann::json& input);

bool valid_widget_worker_qualified_name(std::string_view value) noexcept;

struct WidgetWorkerRegistrationResult {
    bool ok = false;
    std::string diagnostic;
};

class WidgetWorkerRegistration {
  public:
    const std::string& name() const noexcept { return name_; }
    const std::string& origin() const noexcept { return origin_; }
    WidgetWorkerFunction function() const noexcept { return function_; }
    bool override_existing() const noexcept { return override_existing_; }

  private:
    friend class WidgetWorkerRegistry;
    WidgetWorkerRegistration(std::string name, WidgetWorkerFunction function,
                             std::string origin, bool override_existing)
        : name_(std::move(name)), function_(function),
          origin_(std::move(origin)),
          override_existing_(override_existing) {}

    std::string name_;
    WidgetWorkerFunction function_ = nullptr;
    std::string origin_;
    bool override_existing_ = false;
};

class WidgetWorkerRegistry {
  public:
    // A C++17 non-type template argument admits an actual linked free/static
    // function, not a capturing or non-capturing lambda object. The runtime
    // descriptor still carries only `name` and JSON.
    template <WidgetWorkerFunction Function>
    WidgetWorkerRegistrationResult add(std::string name, std::string origin,
                                       bool override_existing = false) {
        static_assert(Function != nullptr,
                      "widget worker function must not be null");
        return add_impl(WidgetWorkerRegistration(
            std::move(name), Function, std::move(origin), override_existing));
    }
    template <typename Callable>
    WidgetWorkerRegistrationResult add(std::string, Callable&&, std::string,
                                       bool = false) {
        static_assert(
            sizeof(Callable) == 0,
            "widget worker closures/callable objects are rejected; register "
            "an importable free function with registry.add<&function>(name, "
            "origin)");
        return {};
    }
    const WidgetWorkerRegistration* lookup(std::string_view name) const;
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return functions_.size(); }

  private:
    WidgetWorkerRegistrationResult add_impl(WidgetWorkerRegistration value);
    std::map<std::string, WidgetWorkerRegistration> functions_;
};

enum class WidgetWorkerErrorCode : std::uint8_t {
    None,
    InvalidFunction,
    UnknownFunction,
    InvalidPayload,
    Saturated,
    Closed,
    FunctionFailure,
    InvalidResult,
    CompletionTimeout,
};

const char* to_string(WidgetWorkerErrorCode code) noexcept;

struct WidgetWorkerSubmission {
    bool accepted = false;
    std::uint64_t task_id = 0;
    WidgetWorkerErrorCode error = WidgetWorkerErrorCode::None;
    std::string diagnostic;
};

struct WidgetWorkerCompletion {
    std::uint64_t task_id = 0;
    std::string function_name;
    bool ok = false;
    nlohmann::json result = nullptr;
    WidgetWorkerErrorCode error = WidgetWorkerErrorCode::None;
};

struct WidgetWorkerCounters {
    std::uint64_t submitted = 0;
    std::uint64_t rejected = 0;
    std::uint64_t completed = 0;
    std::uint64_t delivered = 0;
    std::uint64_t function_failures = 0;
    std::uint64_t invalid_results = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t cancelled = 0;
    std::uint64_t callback_failures = 0;
    std::uint64_t timed_out = 0;
    std::uint64_t late_discarded = 0;
    std::uint64_t outstanding = 0;
};

// Application-owned and inert until the first accepted submission. A supplied
// executor is borrowed; the lazily created default executor is owned and joined
// by close(). Scope is optional, but passing the widget scope suppresses a late
// completion after cancellation/unmount.
class WidgetWorkerFacility {
  public:
    using CompletionCallback =
        std::function<void(const WidgetWorkerCompletion&)>;

    explicit WidgetWorkerFacility(
        Queue& queue, Scheduler& scheduler,
        std::shared_ptr<ThreadExecutor> executor = nullptr,
        std::size_t default_threads = 0,
        std::size_t default_queue_capacity =
            ThreadExecutor::kDefaultQueueCapacity,
        std::int64_t completion_timeout_ms =
            kWidgetWorkerDefaultCompletionTimeoutMs);
    ~WidgetWorkerFacility();

    WidgetWorkerFacility(const WidgetWorkerFacility&) = delete;
    WidgetWorkerFacility& operator=(const WidgetWorkerFacility&) = delete;

    WidgetWorkerRegistry& registry() { return registry_; }
    const WidgetWorkerRegistry& registry() const { return registry_; }

    WidgetWorkerSubmission submit(std::string function_name,
                                  nlohmann::json input,
                                  CompletionCallback callback,
                                  Scope* scope = nullptr);
    bool cancel(std::uint64_t task_id);
    void close();
    bool closed() const;
    WidgetWorkerCounters counters() const;
    nlohmann::json inspect() const;

  private:
    struct State;

    std::shared_ptr<ThreadExecutor> ensure_executor();
    static bool validate_value(const nlohmann::json& value);

    WidgetWorkerRegistry registry_;
    std::shared_ptr<State> state_;
    std::shared_ptr<ThreadExecutor> executor_;
    std::size_t default_threads_;
    std::size_t default_queue_capacity_;
    std::int64_t completion_timeout_ms_;
    bool owns_executor_ = false;
};

} // namespace avui
