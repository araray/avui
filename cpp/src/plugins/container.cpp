#include <avui/plugins/container.hpp>
#include <avui/plugins/plugin_boundary.hpp>

#include <algorithm>
#include <sstream>
#include <stdexcept>
#include <utility>

namespace avui::plugins {

const char *service_scope_name(ServiceScope scope) noexcept {
  switch (scope) {
  case ServiceScope::Process:
    return "process";
  case ServiceScope::Application:
    return "application";
  case ServiceScope::View:
    return "view";
  case ServiceScope::Widget:
    return "widget";
  case ServiceScope::Command:
    return "command";
  }
  return "application";
}

std::size_t service_scope_rank(ServiceScope scope) noexcept {
  return static_cast<std::size_t>(scope);
}

namespace {

std::string checked_key_name(const std::string &value) {
  if (value.empty() || value.size() > kMaxServiceKeyBytes) {
    fail_service("capability.service.invalid_key",
                 "service key name must be non-empty bounded text",
                 nlohmann::json::object(),
                 "Register services under a stable non-empty bounded name.");
  }
  for (unsigned char c : value) {
    if (c < 0x20) {
      fail_service("capability.service.invalid_key",
                   "service key name must be control-free text",
                   nlohmann::json::object(),
                   "Register services under a stable non-empty bounded name.");
    }
  }
  return value;
}

} // namespace

void fail_service(const std::string &code, const std::string &summary,
                  const nlohmann::json &context,
                  const std::string &remediation) {
  Error::Options options;
  options.code = code;
  options.context = context;
  options.remediation = remediation;
  options.category = ErrorCategory::Capability;
  options.scope = ErrorScope::Widget;
  options.retry_safe = false;
  throw Error(summary, options);
}

ServiceResolver::ServiceResolver(ServiceContainer &container,
                                 std::vector<std::string> chain)
    : container_(&container), chain_(std::move(chain)) {}

std::shared_ptr<void> ServiceResolver::resolve(const std::string &name) const {
  return container_->resolve_chain(name, chain_);
}

ServiceScope ServiceResolver::scope() const noexcept {
  return container_->scope_;
}

const std::map<std::string, std::string> &
ServiceResolver::context() const noexcept {
  return container_->context_;
}

ServiceContainer::ServiceContainer(ServiceScope scope, std::string name,
                                   ServiceContainer *parent,
                                   std::map<std::string, std::string> context,
                                   std::size_t max_services,
                                   std::size_t max_resolution_depth)
    : scope_(scope), name_(checked_key_name(name)), parent_(parent),
      context_(std::move(context)), max_services_(max_services),
      max_resolution_depth_(max_resolution_depth) {
  if (parent_ != nullptr) {
    if (service_scope_rank(parent_->scope_) >= service_scope_rank(scope_)) {
      fail_service(
          "capability.service.invalid_container",
          "child container scope must be narrower than its parent",
          nlohmann::json{{"parent_scope", service_scope_name(parent_->scope_)},
                         {"child_scope", service_scope_name(scope_)}},
          "Nest DI scopes from widest (process) to narrowest "
          "(command).");
    }
    if (parent_->closed_) {
      fail_service(kServiceClosedCode.data(),
                   "cannot create a child under a closed container",
                   nlohmann::json::object(),
                   "Construct a new container for the next scope.");
    }
  }
  if (max_services_ == 0 || max_services_ > kMaxServicesPerScopeBound) {
    fail_service("capability.service.invalid_container",
                 "container service bound is invalid", nlohmann::json::object(),
                 "Keep the per-scope service bound within its closed range.");
  }
  if (max_resolution_depth_ == 0 ||
      max_resolution_depth_ > kMaxResolutionDepthBound) {
    fail_service("capability.service.invalid_container",
                 "container resolution depth bound is invalid",
                 nlohmann::json::object(),
                 "Keep the resolution depth bound within its closed range.");
  }
  if (context_.size() > kMaxServiceContextKeys) {
    fail_service("capability.service.invalid_container",
                 "container context must be a bounded mapping",
                 nlohmann::json::object(),
                 "Carry at most the bounded per-invocation context keys.");
  }
}

ServiceContainer *
ServiceContainer::create_child(ServiceScope scope, std::string name,
                               std::map<std::string, std::string> context) {
  require_open();
  children_.push_back(std::make_unique<ServiceContainer>(
      scope, std::move(name), this, std::move(context), max_services_,
      max_resolution_depth_));
  return children_.back().get();
}

const ServiceRegistration *
ServiceContainer::find_registration(const std::string &name) const {
  const auto found = registrations_.find(name);
  if (found != registrations_.end()) {
    return &found->second;
  }
  if (parent_ != nullptr) {
    return parent_->find_registration(name);
  }
  return nullptr;
}

std::optional<ServiceOverrideDiagnostic>
ServiceContainer::register_service(ServiceRegistration registration,
                                   bool override) {
  require_open();
  if (registration.name.empty() ||
      registration.name.size() > kMaxServiceKeyBytes) {
    fail_service("capability.service.invalid_registration",
                 "service registration key must be bounded text",
                 nlohmann::json::object(),
                 "Register services under a stable non-empty bounded name.");
  }
  if (registration.scope != scope_) {
    fail_service(
        kServiceScopeMismatchCode.data(),
        "registration scope must match the container scope",
        nlohmann::json{
            {"service", registration.name},
            {"registration_scope", service_scope_name(registration.scope)},
            {"container_scope", service_scope_name(scope_)}},
        "Register each service in the container whose scope owns its "
        "Table 14.15 lifetime.");
  }
  if (!static_cast<bool>(registration.factory)) {
    fail_service("capability.service.invalid_registration",
                 "service factory must be callable",
                 nlohmann::json{{"service", registration.name}},
                 "Provide a callable factory for the service.");
  }
  const auto existing = registrations_.find(registration.name);
  if (existing != registrations_.end()) {
    if (!override) {
      fail_service(
          kServiceDuplicateCode.data(),
          "service already registered in this scope",
          nlohmann::json{{"service", registration.name},
                         {"existing_summary", existing->second.summary},
                         {"incoming_summary", registration.summary}},
          "Pass override=true to replace the registration "
          "deliberately; the replacement is diagnosed, never "
          "silent.");
    }
    ServiceOverrideDiagnostic diagnostic;
    diagnostic.service = registration.name;
    diagnostic.replaced_summary = existing->second.summary;
    diagnostic.replacing_summary = registration.summary;
    existing->second = std::move(registration);
    return diagnostic;
  }
  if (registrations_.size() >= max_services_) {
    fail_service(kServiceBoundCode.data(),
                 "service registration bound reached for this scope",
                 nlohmann::json{{"scope", service_scope_name(scope_)},
                                {"bound", max_services_}},
                 "Raise the container bound or remove unused services.");
  }
  registrations_.emplace(registration.name, std::move(registration));
  return std::nullopt;
}

ServiceContainer *
ServiceContainer::owning_container(const ServiceRegistration &registration) {
  ServiceContainer *container = this;
  while (container != nullptr) {
    const auto found = container->registrations_.find(registration.name);
    if (found != container->registrations_.end() &&
        &found->second == &registration) {
      return container;
    }
    container = container->parent_;
  }
  fail_service(kServiceMissingCode.data(),
               "service registration lost from the container tree",
               nlohmann::json{{"service", registration.name}},
               "Register the service before resolving it.");
}

std::shared_ptr<void> ServiceContainer::resolve(const std::string &name) {
  require_open();
  return resolve_chain(checked_key_name(name), {});
}

std::shared_ptr<void>
ServiceContainer::resolve_chain(const std::string &name,
                                const std::vector<std::string> &chain) {
  require_open();
  if (std::find(chain.begin(), chain.end(), name) != chain.end()) {
    std::vector<std::string> cycle;
    auto start = std::find(chain.begin(), chain.end(), name);
    cycle.assign(start, chain.end());
    cycle.push_back(name);
    nlohmann::json cycle_json = nlohmann::json::array();
    for (const std::string &item : cycle) {
      cycle_json.push_back(item);
    }
    fail_service(kServiceCycleCode.data(),
                 "dependency cycle detected at resolution time",
                 nlohmann::json{{"cycle", cycle_json}},
                 "Break the cycle: every dependency edge must point from a "
                 "service to a strictly earlier-constructed service.");
  }
  if (chain.size() >= max_resolution_depth_) {
    nlohmann::json chain_json = nlohmann::json::array();
    for (const std::string &item : chain) {
      chain_json.push_back(item);
    }
    fail_service(
        kServiceDepthCode.data(), "service resolution depth bound reached",
        nlohmann::json{{"bound", max_resolution_depth_}, {"chain", chain_json}},
        "Break the dependency chain below the depth bound.");
  }
  const ServiceRegistration *registration = find_registration(name);
  if (registration == nullptr) {
    fail_service(kServiceMissingCode.data(), "service is not registered",
                 nlohmann::json{{"service", name}},
                 "Register the service before resolving it.");
  }
  if (service_scope_rank(registration->scope) > service_scope_rank(scope_)) {
    fail_service(kServiceLifetimeCode.data(),
                 "service lifetime is narrower than the requesting scope",
                 nlohmann::json{
                     {"service", name},
                     {"service_scope", service_scope_name(registration->scope)},
                     {"requesting_scope", service_scope_name(scope_)}},
                 "Resolve shorter-lived services only from scopes whose "
                 "lifetime is bounded by the service's scope.");
  }
  ServiceContainer *owner = owning_container(*registration);
  const auto cached = owner->constructed_index_.find(name);
  if (cached != owner->constructed_index_.end()) {
    return owner->constructed_[cached->second].second;
  }
  return owner->construct(*registration, chain);
}

std::shared_ptr<void>
ServiceContainer::construct(const ServiceRegistration &registration,
                            const std::vector<std::string> &chain) {
  if (constructed_.size() >= max_services_) {
    fail_service(kServiceBoundCode.data(),
                 "service instance bound reached for this scope",
                 nlohmann::json{{"scope", service_scope_name(scope_)},
                                {"bound", max_services_}},
                 "Raise the container bound or remove unused services.");
  }
  std::vector<std::string> inner_chain = chain;
  inner_chain.push_back(registration.name);
  ServiceResolver resolver(*this, std::move(inner_chain));
  std::shared_ptr<void> instance;
  try {
    instance = registration.factory(resolver);
  } catch (const Error &error) {
    const std::string_view code(error.code());
    if (code == kPluginErrorCode ||
        code.rfind("capability.service.", 0) == 0) {
      throw; // plugin-boundary and container-scoped errors keep identity
    }
    // Re-rooted service-factory errors were plain std::exception before
    // the avui::Error re-rooting and surfaced as the
    // service-construction failure; keep that contract.
    fail_service(
        kServiceConstructionFailedCode.data(), "service factory failed",
        nlohmann::json{{"service", registration.name},
                       {"original.classification", typeid(error).name()}},
        "Inspect the service factory failure cause.");
  } catch (const std::exception &error) {
    fail_service(
        kServiceConstructionFailedCode.data(), "service factory failed",
        nlohmann::json{{"service", registration.name},
                       {"original.classification", typeid(error).name()}},
        "Inspect the service factory failure cause.");
  } catch (...) {
    fail_service(
        kServiceConstructionFailedCode.data(), "service factory failed",
        nlohmann::json{{"service", registration.name},
                       {"original.classification", "unknown-throwable"}},
        "Inspect the service factory failure cause.");
  }
  if (!instance) {
    fail_service("capability.service.invalid_instance",
                 "service factory produced a null instance",
                 nlohmann::json{{"service", registration.name}},
                 "Return a non-null instance of the declared service type.");
  }
  constructed_index_.emplace(registration.name, constructed_.size());
  constructed_.emplace_back(registration.name, std::move(instance));
  return constructed_.back().second;
}

ServiceCloseReport ServiceContainer::close() {
  ServiceCloseReport report;
  if (closed_) {
    return report;
  }
  closed_ = true;
  for (std::unique_ptr<ServiceContainer> &child : children_) {
    ServiceCloseReport child_report = child->close();
    report.disposed += child_report.disposed;
    for (Error &failure : child_report.failures) {
      report.failures.push_back(std::move(failure));
    }
  }
  children_.clear();
  for (auto it = constructed_.rbegin(); it != constructed_.rend(); ++it) {
    const auto found = registrations_.find(it->first);
    if (found != registrations_.end() && found->second.disposer) {
      try {
        found->second.disposer(it->second.get());
      } catch (const std::exception &error) {
        Error::Options options;
        options.code = kServiceDisposalCode.data();
        options.context =
            nlohmann::json{{"service", it->first},
                           {"original.classification", typeid(error).name()}};
        options.remediation = "Inspect the failing service disposer.";
        report.failures.emplace_back(
            "service disposer failed; teardown continued", options);
      } catch (...) {
        Error::Options options;
        options.code = kServiceDisposalCode.data();
        options.context =
            nlohmann::json{{"service", it->first},
                           {"original.classification", "unknown-throwable"}};
        options.remediation = "Inspect the failing service disposer.";
        report.failures.emplace_back(
            "service disposer failed; teardown continued", options);
      }
    }
    ++report.disposed;
  }
  constructed_.clear();
  constructed_index_.clear();
  registrations_.clear();
  return report;
}

std::vector<std::string> ServiceContainer::constructed_keys() const {
  std::vector<std::string> keys;
  keys.reserve(constructed_.size());
  for (const auto &entry : constructed_) {
    keys.push_back(entry.first);
  }
  return keys;
}

void ServiceContainer::require_open() const {
  if (closed_) {
    fail_service(kServiceClosedCode.data(), "service container is closed",
                 nlohmann::json::object(),
                 "Construct a new container for the next scope.");
  }
}

} // namespace avui::plugins
