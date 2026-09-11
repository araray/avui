// Mask-by-construction secret values and scoped reveal (AVUI-SEC-018/019;
// file 14 §15.2.4).
//
// A SecretValue is the runtime carrier for a resolved secret. Its display
// form is the fixed mask BY CONSTRUCTION: streaming, JSON serialization, and
// repr/debug paths, plus exception text built from the type, can only ever
// produce the mask — there is no conversion operator, no comparison, no
// hashing, and no copy that could move the plaintext onto an unprotected
// path. The plaintext is released only through a SecretRevealScope opened
// from a SecretRevealAuthority: a short-lived, single-purpose, audited
// `secrets.reveal` operation. Every grant and denial is audited with
// reference identity only, never a value. Scopes expire, exhaust, and close;
// tokens handed out by a scope stop yielding the value the moment the scope
// is closed or expired. Revealed values are never persisted by this module,
// and nothing here records, snapshots, or caches beyond the operation
// lifetime.
//
// Lifecycle bounds: a SecretRevealScope must not outlive its authority, and
// a SecretRevealToken must not outlive the SecretValue it was issued for.
// The scope and the token remain safe across threads; the authority
// serializes scope bookkeeping and per-scope reveal budgets.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <iosfwd>
#include <memory>
#include <string>
#include <string_view>
#include <utility>

#include <nlohmann/json.hpp>

namespace avui::secrets {

struct SecretResolutionError;
class SecretResolver;

// Fixed secret display mask. Same canonical spelling as the data redaction
// mask default (AVUI-DAT-040), so a masked secret is indistinguishable from
// any other redacted value in shared sinks.
inline constexpr std::string_view kSecretMask = "***REDACTED***";

// Closed reveal-failure kinds. The spelling is the cross-runtime contract:
// the Python surface raises failures carrying the same strings.
enum class SecretRevealError : std::uint8_t {
  None,
  NotAuthorized,
  ScopeClosed,
  ScopeExpired,
  ScopeExhausted,
  InvalidPurpose,
  TooLarge,
  Internal,
};

const char *to_string(SecretRevealError error) noexcept;

// A secret value whose only observable forms are the mask and an authorized,
// short-lived reveal. Move-only; the moved-from and destroyed values are
// zeroed best-effort (AVUI-SEC-018 zero/clear clause).
class SecretValue {
public:
  SecretValue() noexcept = default;

  // Adopts plaintext storage. The argument's bytes are consumed; callers
  // holding their own copy are responsible for wiping it (the resolver
  // helpers below do this for their callers).
  static SecretValue take(std::string value);

  SecretValue(SecretValue &&other) noexcept;
  SecretValue &operator=(SecretValue &&other) noexcept;
  SecretValue(const SecretValue &) = delete;
  SecretValue &operator=(const SecretValue &) = delete;
  ~SecretValue();

  bool empty() const noexcept;
  // Length disclosure only; never the bytes.
  std::size_t byte_size() const noexcept;

  // Best-effort zeroization; the value is empty afterwards.
  void clear() noexcept;

  // The fixed mask as an owned string. This is the only string the type
  // ever yields without an authorized reveal.
  std::string masked() const;

private:
  friend class SecretRevealScope;
  const std::string &raw() const noexcept { return value_; }

  std::string value_;
};

// Streaming is masked by construction: logs, debug prints, error summaries,
// and process-fatal handlers that render a SecretValue emit the mask.
std::ostream &operator<<(std::ostream &out, const SecretValue &value);

// JSON serialization is masked by construction (AVUI-SEC-018); the
// deserialization hook is deleted, so a masked wrapper never round-trips
// into a secret carrier.
void to_json(nlohmann::json &payload, const SecretValue &value);
void from_json(const nlohmann::json &payload, SecretValue &value) = delete;

bool operator==(const SecretValue &, const SecretValue &) = delete;
bool operator!=(const SecretValue &, const SecretValue &) = delete;

struct SecretRevealLimits {
  // Single-purpose by default (AVUI-SEC-019): one reveal per scope.
  std::size_t max_reveals_per_scope = 1;
  std::uint64_t scope_ttl_ms = 30'000;
  std::size_t max_active_scopes = 4;
  std::size_t max_purpose_bytes = 128;
  std::size_t max_reference_bytes = 1024;
};

// One audit record. Carries operation/purpose/reference/outcome identity
// only — never a secret value (AVUI-SEC-006).
struct SecretRevealEvent {
  std::string operation; // "secrets.reveal.open-scope" | "secrets.reveal" |
                         // "secrets.reveal.close-scope"
  std::string purpose;   // caller-declared single-purpose token
  std::string reference; // "provider/path" identity when known
  std::string outcome;   // "granted" | "denied"
  std::string reason;    // closed SecretRevealError spelling when denied
  std::uint64_t at_ms = 0;
};

// Audit destination. Implementations must not persist values — the event
// type cannot carry one. Sink failures are contained: they never surface
// secret material and never break the reveal caller.
class SecretRevealAuditSink {
public:
  virtual ~SecretRevealAuditSink() = default;
  virtual void record(const SecretRevealEvent &event) = 0;
};

namespace detail {
struct ScopeCore;
}

// A live point-of-use view issued by an authorized scope. The token stops
// yielding the value as soon as its scope is closed or expired; an
// invalidated token yields the empty string, never stale bytes.
class SecretRevealToken {
public:
  SecretRevealToken() noexcept = default;

  bool valid() const noexcept;
  // Trusted point-of-use access. Returns an empty string once the scope
  // closed or expired.
  const std::string &value() const noexcept;

private:
  friend class SecretRevealScope;
  friend class SecretRevealAuthority;
  SecretRevealToken(std::shared_ptr<detail::ScopeCore> core,
                    const std::string *value) noexcept;

  std::shared_ptr<detail::ScopeCore> core_;
  const std::string *value_ = nullptr;
};

// One short-lived, single-purpose reveal scope. Open it only through
// SecretRevealAuthority. Reveal budgets, expiry, and close are enforced per
// scope; every attempt — granted or denied — is audited without a value.
class SecretRevealScope {
public:
  SecretRevealScope() noexcept = default;
  SecretRevealScope(SecretRevealScope &&other) noexcept;
  SecretRevealScope &operator=(SecretRevealScope &&other) noexcept;
  SecretRevealScope(const SecretRevealScope &) = delete;
  SecretRevealScope &operator=(const SecretRevealScope &) = delete;
  ~SecretRevealScope();

  bool live() const noexcept;
  const std::string &purpose() const noexcept;

  // Issues one point-of-use view. Fails with ScopeExhausted once the
  // scope's reveal budget is spent, ScopeExpired past the TTL, and
  // ScopeClosed after close or move-away.
  SecretRevealError reveal(const SecretValue &secret,
                           std::string_view reference,
                           SecretRevealToken &token);

  // Closes the scope and invalidates all outstanding tokens.
  void close();

private:
  friend class SecretRevealAuthority;
  SecretRevealScope(std::shared_ptr<detail::ScopeCore> core) noexcept;

  std::shared_ptr<detail::ScopeCore> core_;
};

// The reveal authority: the single point where `secrets.reveal` scopes are
// opened (AVUI-SEC-019). Host integration installs an authorization gate
// enforcing the trusted-stance rule; without a gate every open is denied as
// NotAuthorized, so reveal can never be reached by accident.
class SecretRevealAuthority {
public:
  // Milliseconds since an arbitrary epoch; defaults to a monotonic clock.
  using Clock = std::function<std::uint64_t()>;
  // Trusted-stance decision for one purpose. Returning false denies the
  // scope (audited as NotAuthorized).
  using AuthorizationGate = std::function<bool(std::string_view purpose)>;

  explicit SecretRevealAuthority(SecretRevealLimits limits = {},
                                 SecretRevealAuditSink *audit = nullptr,
                                 Clock clock = {});

  SecretRevealAuthority(const SecretRevealAuthority &) = delete;
  SecretRevealAuthority &operator=(const SecretRevealAuthority &) = delete;
  ~SecretRevealAuthority();

  void set_authorization_gate(AuthorizationGate gate);

  // Opens one single-purpose scope. Fails with InvalidPurpose (empty or
  // NUL-bearing purpose), TooLarge (oversized purpose), NotAuthorized (no
  // installed gate, or the gate denied), or ScopeExhausted (active-scope
  // capacity). Every outcome is audited.
  SecretRevealError open_scope(std::string_view purpose,
                               SecretRevealScope &scope);

  // Releases a scope slot and audits the close. Called by the scope.
  void release(detail::ScopeCore &core) noexcept;

private:
  friend class SecretRevealScope;
  struct Impl;
  Impl *impl_;

  // Issues one budgeted token under the authority lock; audited. The
  // plaintext reference is provided by the scope (the value's friend).
  SecretRevealError
  acquire_reveal(const std::shared_ptr<detail::ScopeCore> &core,
                 const std::string &plaintext, std::string_view reference,
                 SecretRevealToken &token);
};

// Resolver integration (AVUI-CFG-020 + AVUI-SEC-018): resolve one reference
// into a mask-by-construction carrier instead of a plaintext string. Same
// bool/error contract as SecretResolver::resolve_reference; the per-operation
// cache is unchanged.
bool resolve_masked_reference(SecretResolver &resolver,
                              std::string_view provider, std::string_view path,
                              SecretValue &value, SecretResolutionError &error);

} // namespace avui::secrets
