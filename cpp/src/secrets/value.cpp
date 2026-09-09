// Mask-by-construction secret values and scoped reveal implementation
// (AVUI-SEC-018/019).
#include <avui/secrets/value.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <mutex>
#include <ostream>
#include <stdexcept>
#include <utility>

#include <avui/secrets/provider.hpp>

namespace avui::secrets {
namespace {

void wipe(std::string &value) noexcept {
  volatile char *bytes = value.empty() ? nullptr : &value[0];
  for (std::size_t index = 0; index < value.size(); ++index) {
    bytes[index] = 0;
  }
  value.clear();
}

std::uint64_t monotonic_now_ms() noexcept {
  const auto now = std::chrono::steady_clock::now().time_since_epoch();
  return static_cast<std::uint64_t>(
      std::chrono::duration_cast<std::chrono::milliseconds>(now).count());
}

const std::string kEmptyString;

bool has_nul(std::string_view value) noexcept {
  return value.find('\0') != std::string_view::npos;
}

} // namespace

const char *to_string(SecretRevealError error) noexcept {
  switch (error) {
  case SecretRevealError::None:
    return "none";
  case SecretRevealError::NotAuthorized:
    return "not-authorized";
  case SecretRevealError::ScopeClosed:
    return "scope-closed";
  case SecretRevealError::ScopeExpired:
    return "scope-expired";
  case SecretRevealError::ScopeExhausted:
    return "scope-exhausted";
  case SecretRevealError::InvalidPurpose:
    return "invalid-purpose";
  case SecretRevealError::TooLarge:
    return "too-large";
  case SecretRevealError::Internal:
    return "internal";
  }
  return "internal";
}

SecretValue SecretValue::take(std::string value) {
  SecretValue secret;
  secret.value_ = std::move(value);
  return secret;
}

SecretValue::SecretValue(SecretValue &&other) noexcept
    : value_(std::move(other.value_)) {
  wipe(other.value_);
}

SecretValue &SecretValue::operator=(SecretValue &&other) noexcept {
  if (this == &other) {
    return *this;
  }
  wipe(value_);
  value_ = std::move(other.value_);
  wipe(other.value_);
  return *this;
}

SecretValue::~SecretValue() { wipe(value_); }

bool SecretValue::empty() const noexcept { return value_.empty(); }

std::size_t SecretValue::byte_size() const noexcept { return value_.size(); }

void SecretValue::clear() noexcept { wipe(value_); }

std::string SecretValue::masked() const { return std::string(kSecretMask); }

std::ostream &operator<<(std::ostream &out, const SecretValue &) {
  return out << kSecretMask;
}

void to_json(nlohmann::json &payload, const SecretValue &) {
  // The JSON form of a secret is always the fixed mask (AVUI-SEC-018).
  payload = std::string(kSecretMask);
}

// from_json stays deleted (declared in the header): a masked wrapper never
// round-trips into a secret carrier.

namespace detail {

// Shared between the scope and its outstanding tokens. The closed flag is
// atomic so token validity checks never require the authority lock; the
// reveal budget is guarded by the authority mutex.
struct ScopeCore {
  std::string purpose;
  std::uint64_t deadline_ms = 0;
  SecretRevealAuthority::Clock clock;
  SecretRevealAuthority *authority = nullptr;
  std::atomic<bool> closed{false};
  std::size_t reveals_used = 0;
};

} // namespace detail

SecretRevealToken::SecretRevealToken(std::shared_ptr<detail::ScopeCore> core,
                                     const std::string *value) noexcept
    : core_(std::move(core)), value_(value) {}

bool SecretRevealToken::valid() const noexcept {
  if (!core_ || value_ == nullptr || core_->closed.load()) {
    return false;
  }
  const std::uint64_t now = core_->clock ? core_->clock() : monotonic_now_ms();
  return now < core_->deadline_ms;
}

const std::string &SecretRevealToken::value() const noexcept {
  if (!valid()) {
    return kEmptyString;
  }
  return *value_;
}

SecretRevealScope::SecretRevealScope(
    std::shared_ptr<detail::ScopeCore> core) noexcept
    : core_(std::move(core)) {}

SecretRevealScope::SecretRevealScope(SecretRevealScope &&other) noexcept
    : core_(std::move(other.core_)) {}

SecretRevealScope &
SecretRevealScope::operator=(SecretRevealScope &&other) noexcept {
  if (this == &other) {
    return *this;
  }
  close();
  core_ = std::move(other.core_);
  return *this;
}

SecretRevealScope::~SecretRevealScope() { close(); }

bool SecretRevealScope::live() const noexcept {
  return core_ != nullptr && !core_->closed.load();
}

const std::string &SecretRevealScope::purpose() const noexcept {
  return core_ != nullptr ? core_->purpose : kEmptyString;
}

SecretRevealError SecretRevealScope::reveal(const SecretValue &secret,
                                            std::string_view reference,
                                            SecretRevealToken &token) {
  if (!core_) {
    return SecretRevealError::ScopeClosed;
  }
  SecretRevealAuthority *authority = core_->authority;
  if (authority == nullptr) {
    return SecretRevealError::ScopeClosed;
  }
  return authority->acquire_reveal(core_, secret.raw(), reference, token);
}

void SecretRevealScope::close() {
  if (!core_) {
    return;
  }
  if (core_->closed.exchange(true)) {
    core_.reset();
    return;
  }
  if (core_->authority != nullptr) {
    core_->authority->release(*core_);
  }
  core_.reset();
}

struct SecretRevealAuthority::Impl {
  SecretRevealLimits limits;
  SecretRevealAuditSink *audit = nullptr;
  Clock clock;
  AuthorizationGate gate;
  std::mutex mutex;
  std::size_t active_scopes = 0;

  std::uint64_t now() const { return clock ? clock() : monotonic_now_ms(); }

  void record(const std::string &operation, const std::string &purpose,
              std::string_view reference, const char *outcome,
              SecretRevealError reason) {
    if (audit == nullptr) {
      return;
    }
    SecretRevealEvent event;
    event.operation = operation;
    event.purpose = purpose;
    event.reference.assign(reference.substr(
        0, std::min(reference.size(), limits.max_reference_bytes)));
    event.outcome = outcome;
    if (reason != SecretRevealError::None) {
      event.reason = to_string(reason);
    }
    event.at_ms = now();
    try {
      audit->record(event);
    } catch (...) {
      // Audit-sink failures are contained: they never surface secret
      // material and never break the reveal caller.
    }
  }
};

SecretRevealAuthority::SecretRevealAuthority(SecretRevealLimits limits,
                                             SecretRevealAuditSink *audit,
                                             Clock clock)
    : impl_(new Impl) {
  impl_->limits = limits;
  impl_->audit = audit;
  impl_->clock = std::move(clock);
}

SecretRevealAuthority::~SecretRevealAuthority() { delete impl_; }

void SecretRevealAuthority::set_authorization_gate(AuthorizationGate gate) {
  impl_->gate = std::move(gate);
}

SecretRevealError SecretRevealAuthority::open_scope(std::string_view purpose,
                                                    SecretRevealScope &scope) {
  if (purpose.empty() || has_nul(purpose)) {
    impl_->record("secrets.reveal.open-scope", std::string(purpose), "",
                  "denied", SecretRevealError::InvalidPurpose);
    return SecretRevealError::InvalidPurpose;
  }
  if (purpose.size() > impl_->limits.max_purpose_bytes) {
    impl_->record("secrets.reveal.open-scope", std::string(purpose), "",
                  "denied", SecretRevealError::TooLarge);
    return SecretRevealError::TooLarge;
  }
  if (!impl_->gate || !impl_->gate(purpose)) {
    // No installed gate means no trusted-stance authorization: default
    // deny (AVUI-SEC-019).
    impl_->record("secrets.reveal.open-scope", std::string(purpose), "",
                  "denied", SecretRevealError::NotAuthorized);
    return SecretRevealError::NotAuthorized;
  }
  std::lock_guard<std::mutex> lock(impl_->mutex);
  if (impl_->active_scopes >= impl_->limits.max_active_scopes) {
    impl_->record("secrets.reveal.open-scope", std::string(purpose), "",
                  "denied", SecretRevealError::ScopeExhausted);
    return SecretRevealError::ScopeExhausted;
  }
  auto core = std::make_shared<detail::ScopeCore>();
  core->purpose.assign(purpose.data(), purpose.size());
  core->deadline_ms = impl_->now() + impl_->limits.scope_ttl_ms;
  core->clock = impl_->clock;
  core->authority = this;
  ++impl_->active_scopes;
  scope = SecretRevealScope(std::move(core));
  impl_->record("secrets.reveal.open-scope", scope.purpose(), "", "granted",
                SecretRevealError::None);
  return SecretRevealError::None;
}

SecretRevealError SecretRevealAuthority::acquire_reveal(
    const std::shared_ptr<detail::ScopeCore> &core,
    const std::string &plaintext, std::string_view reference,
    SecretRevealToken &token) {
  std::lock_guard<std::mutex> lock(impl_->mutex);
  const auto deny = [&](SecretRevealError reason) {
    impl_->record("secrets.reveal", core->purpose, reference, "denied", reason);
    return reason;
  };
  if (!core || core->closed.load()) {
    return deny(SecretRevealError::ScopeClosed);
  }
  if (impl_->now() >= core->deadline_ms) {
    return deny(SecretRevealError::ScopeExpired);
  }
  if (core->reveals_used >= impl_->limits.max_reveals_per_scope) {
    return deny(SecretRevealError::ScopeExhausted);
  }
  ++core->reveals_used;
  token = SecretRevealToken(core, &plaintext);
  impl_->record("secrets.reveal", core->purpose, reference, "granted",
                SecretRevealError::None);
  return SecretRevealError::None;
}

void SecretRevealAuthority::release(detail::ScopeCore &core) noexcept {
  try {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    if (impl_->active_scopes > 0) {
      --impl_->active_scopes;
    }
    impl_->record("secrets.reveal.close-scope", core.purpose, "", "granted",
                  SecretRevealError::None);
  } catch (...) {
    // Scope teardown must never throw.
  }
}

bool resolve_masked_reference(SecretResolver &resolver,
                              std::string_view provider, std::string_view path,
                              SecretValue &value,
                              SecretResolutionError &error) {
  std::string plaintext;
  if (!resolver.resolve_reference(provider, path, plaintext, error)) {
    return false;
  }
  value = SecretValue::take(std::move(plaintext));
  wipe(plaintext);
  return true;
}

} // namespace avui::secrets
