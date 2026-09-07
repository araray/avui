// Scoped dependency-injection container (AVUI-PLG-017…021; spec file 13
// §14.3.5, Table 14.15). C++ counterpart of `python/avui/plugins/container.py`.
//
// The five normative scopes — `process`, `application`, `view`, `widget`,
// `command` — live in one parent-linked container tree. Two container
// invariants are normative and tested:
//
// - Disposal is deterministic: when a scope ends, its services are disposed
//   in exact reverse order of construction, so a service can rely on its
//   dependencies still being alive during its own teardown (AVUI-PLG-020).
//   Child scopes close before their parent.
// - Cycles are construction errors: the dependency graph is built at
//   resolution time and a cycle fails with a structured error naming the
//   full cycle path, never a deadlock or a partially constructed service
//   (AVUI-PLG-021).
//
// Ownership and lifetime discipline: instances are move-only shared owners
// (`std::shared_ptr<void>`), registrations are atomically inserted or
// refused, bounds are explicit and visible, and `close()` is exhaustive —
// a failing disposer never prevents the remaining teardown; every failure
// is collected into the returned structured close report. There is no
// ambient service-locator global: every container is constructed and owned
// explicitly by the host, and including this header has no side effects.
//
// Writer affinity: a container is a writer-affined object (single-writer
// invariant, AVUI-RUN-007); registration and resolution run on the owning
// application writer. No locking beyond that discipline.
#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <typeindex>
#include <utility>
#include <vector>

#include <avui/core/error.hpp>

namespace avui::plugins {

inline constexpr std::size_t kDefaultMaxServicesPerScope = 256;
inline constexpr std::size_t kMaxServicesPerScopeBound = 4096;
inline constexpr std::size_t kDefaultMaxResolutionDepth = 16;
inline constexpr std::size_t kMaxResolutionDepthBound = 64;
inline constexpr std::size_t kMaxServiceKeyBytes = 128;
inline constexpr std::size_t kMaxServiceSummaryBytes = 128;
inline constexpr std::size_t kMaxServiceContextKeys = 32;

// Stable dotted codes (Python parity: `avui.plugins.container`).
inline constexpr std::string_view kServiceErrorCode = "capability.service";
inline constexpr std::string_view kServiceDuplicateCode =
    "capability.service.duplicate";
inline constexpr std::string_view kServiceCycleCode =
    "capability.service.cycle";
inline constexpr std::string_view kServiceMissingCode =
    "capability.service.missing";
inline constexpr std::string_view kServiceLifetimeCode =
    "capability.service.lifetime";
inline constexpr std::string_view kServiceScopeMismatchCode =
    "capability.service.scope_mismatch";
inline constexpr std::string_view kServiceInvalidInstanceCode =
    "capability.service.invalid_instance";
inline constexpr std::string_view kServiceConstructionFailedCode =
    "capability.service.construction_failed";
inline constexpr std::string_view kServiceBoundCode =
    "capability.service.bound";
inline constexpr std::string_view kServiceDepthCode =
    "capability.service.depth";
inline constexpr std::string_view kServiceClosedCode =
    "capability.service.closed";
inline constexpr std::string_view kServiceDisposalCode =
    "capability.service.disposal";

enum class ServiceScope : std::uint8_t {
  Process,
  Application,
  View,
  Widget,
  Command,
};

const char *service_scope_name(ServiceScope scope) noexcept;
std::size_t service_scope_rank(ServiceScope scope) noexcept;

class ServiceContainer;

// The factory-facing view of one container hierarchy.
class ServiceResolver {
public:
  explicit ServiceResolver(ServiceContainer &container,
                           std::vector<std::string> chain = {});

  // Resolve a service by registration name; throws a structured
  // `avui::Error` on missing/cycle/lifetime failures.
  std::shared_ptr<void> resolve(const std::string &name) const;
  [[nodiscard]] ServiceScope scope() const noexcept;
  [[nodiscard]] const std::map<std::string, std::string> &
  context() const noexcept;

private:
  ServiceContainer *container_;
  std::vector<std::string> chain_;
};

// One registered service: stable key (name plus optional declared type),
// Table 14.15 scope, factory, and optional disposer. The factory receives
// the scope resolver; the disposer receives the constructed instance.
struct ServiceRegistration {
  std::string name;
  ServiceScope scope = ServiceScope::Application;
  std::optional<std::type_index> declared_type;
  std::function<std::shared_ptr<void>(const ServiceResolver &)> factory;
  std::function<void(void *)> disposer; // instance pointer, may be empty
  std::string summary;                  // bounded user-safe provenance text
};

// A never-silent override of an existing registration (Table 14.11).
struct ServiceOverrideDiagnostic {
  std::string service;
  std::string replaced_summary;
  std::string replacing_summary;
};

// Explicit structured close failures: teardown is exhaustive (every
// disposer runs, children close before parents), and each contained failure
// is one `avui::Error` with a stable code and bounded safe context.
struct ServiceCloseReport {
  bool ok() const noexcept { return failures.empty(); }
  std::size_t disposed = 0;
  std::vector<Error> failures;
};

// One structured service-container failure (stable dotted code, bounded
// safe context, remediation). Shared by the container and the typed
// registration helper.
[[noreturn]] void fail_service(const std::string &code,
                               const std::string &summary,
                               const nlohmann::json &context,
                               const std::string &remediation);

class ServiceContainer {
public:
  ServiceContainer(
      ServiceScope scope, std::string name, ServiceContainer *parent = nullptr,
      std::map<std::string, std::string> context = {},
      std::size_t max_services = kDefaultMaxServicesPerScope,
      std::size_t max_resolution_depth = kDefaultMaxResolutionDepth);

  friend class ServiceResolver;

  ServiceContainer(const ServiceContainer &) = delete;
  ServiceContainer &operator=(const ServiceContainer &) = delete;
  // Destruction does not run disposers: owners call close() explicitly
  // (exhaustive teardown is an explicit, structured operation). The
  // destructor is noexcept and only releases memory.
  ~ServiceContainer() = default;

  [[nodiscard]] ServiceScope scope() const noexcept { return scope_; }
  [[nodiscard]] const std::string &name() const noexcept { return name_; }
  [[nodiscard]] ServiceContainer *parent() const noexcept { return parent_; }
  [[nodiscard]] const std::map<std::string, std::string> &
  context() const noexcept {
    return context_;
  }
  [[nodiscard]] std::size_t instance_count() const noexcept {
    return constructed_.size();
  }
  [[nodiscard]] bool closed() const noexcept { return closed_; }

  // Create a child scope strictly narrower than this container; the child
  // is owned by the parent and closed before it on close().
  ServiceContainer *
  create_child(ServiceScope scope, std::string name,
               std::map<std::string, std::string> context = {});

  // Atomic registration. A duplicate name fails with both sides named
  // (AVUI-PLG-005 parity) unless `override` is set; an override is never
  // silent — it returns a diagnostic naming replaced and replacing.
  std::optional<ServiceOverrideDiagnostic>
  register_service(ServiceRegistration registration, bool override = false);

  // Deterministic resolution with cycle-path detection and lifetime
  // enforcement; returns the owning-scope cached instance.
  std::shared_ptr<void> resolve(const std::string &name);

  // Exact reverse construction-order disposal; children first. Idempotent.
  ServiceCloseReport close();

  // Construction-order key names (retained-owner/leak checks in tests).
  [[nodiscard]] std::vector<std::string> constructed_keys() const;

  // Registration search visible from this scope (self, then ancestors).
  [[nodiscard]] const ServiceRegistration *
  find_registration(const std::string &name) const;

private:
  ServiceContainer *owning_container(const ServiceRegistration &registration);
  std::shared_ptr<void> resolve_chain(const std::string &name,
                                      const std::vector<std::string> &chain);
  std::shared_ptr<void> construct(const ServiceRegistration &registration,
                                  const std::vector<std::string> &chain);
  void require_open() const;

  ServiceScope scope_;
  std::string name_;
  ServiceContainer *parent_;
  std::map<std::string, std::string> context_;
  std::size_t max_services_;
  std::size_t max_resolution_depth_;
  std::map<std::string, ServiceRegistration> registrations_;
  std::vector<std::pair<std::string, std::shared_ptr<void>>> constructed_;
  std::map<std::string, std::size_t> constructed_index_;
  std::vector<std::unique_ptr<ServiceContainer>> children_;
  bool closed_ = false;
};

// Typed registration helper: wraps a `std::shared_ptr<T>`-returning factory
// and declares the service type, so constructed instances are type-checked
// against the registered key (`capability.service.invalid_instance`).
template <typename T>
ServiceRegistration make_registration(
    std::string name, ServiceScope scope,
    std::function<std::shared_ptr<T>(const ServiceResolver &)> factory = {},
    std::function<void(T *)> disposer = {}, std::string summary = {}) {
  ServiceRegistration registration;
  registration.name = std::move(name);
  registration.scope = scope;
  registration.declared_type = std::type_index(typeid(T));
  registration.summary = std::move(summary);
  registration.factory = [factory = std::move(factory)](
                             const ServiceResolver &resolver) {
    std::shared_ptr<T> instance =
        factory ? factory(resolver) : std::make_shared<T>();
    if (!instance) {
      fail_service("capability.service.invalid_instance",
                   "service factory produced a null instance",
                   nlohmann::json::object(),
                   "Return a non-null instance of the declared service type.");
    }
    return std::static_pointer_cast<void>(instance);
  };
  if (disposer) {
    registration.disposer = [disposer = std::move(disposer)](void *raw) {
      disposer(static_cast<T *>(raw));
    };
  }
  return registration;
}

} // namespace avui::plugins
