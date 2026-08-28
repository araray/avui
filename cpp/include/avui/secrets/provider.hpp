// Injected secret-provider contract and bounded point-of-use resolver
// (AVUI-CFG-020).
//
// The declarative layer keeps ${secret:provider/path} as an opaque reference.
// Runtime consumers create a short-lived SecretResolver at the instant they
// need a string, then discard the resolved values after that operation. The
// provider-facing result deliberately carries only a closed error kind: an
// implementation's backend diagnostic can itself contain credentials and is
// therefore never accepted into AVUI diagnostics or logs.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace avui::secrets {

enum class SecretError : std::uint8_t {
    None,
    ProviderUnavailable,
    NotFound,
    AccessDenied,
    TooLarge,
    InvalidReference,
    InvalidValue,
    Internal,
};

const char* to_string(SecretError error) noexcept;

// Move-only so a successful provider result is not copied accidentally while
// crossing the integration boundary. Runtime resolution takes ownership of
// the value and wipes this storage when it is released.
class SecretResult {
  public:
    static SecretResult success(std::string value);
    static SecretResult failure(SecretError error);

    SecretResult(SecretResult&& other);
    SecretResult& operator=(SecretResult&& other);
    SecretResult(const SecretResult&) = delete;
    SecretResult& operator=(const SecretResult&) = delete;
    ~SecretResult();

    bool ok() const noexcept { return error_ == SecretError::None; }
    SecretError error() const noexcept { return error_; }
    std::string take_value();

  private:
    SecretResult(SecretError error, std::string value);

    SecretError error_ = SecretError::Internal;
    std::string value_;
};

struct SecretProbeResult {
    SecretError error = SecretError::Internal;

    bool reachable() const noexcept { return error == SecretError::None; }
    static SecretProbeResult reachable_result() {
        return {SecretError::None};
    }
    static SecretProbeResult failure(SecretError value) {
        return {value == SecretError::None ? SecretError::Internal : value};
    }
};

class SecretProvider {
  public:
    virtual ~SecretProvider() = default;

    // Resolves one provider/path reference. Implementations must put no
    // backend detail in the result; AVUI catches escaping exceptions and maps
    // them to `internal` without recording exception text. Calls can occur
    // concurrently when providers use parallel acquisition, so implementations
    // must be thread-safe.
    virtual SecretResult resolve(std::string_view provider,
                                 std::string_view path) = 0;

    // Introspection used by `doctor`. Names are identifiers, never values.
    // The caller sorts, deduplicates, validates, and bounds this list. probe()
    // is a read-only reachability/authentication check and must never fetch or
    // return a secret value.
    virtual std::vector<std::string> configured_providers() const = 0;
    virtual SecretProbeResult probe(std::string_view provider) = 0;
};

struct SecretResolutionLimits {
    std::size_t max_references = 32;
    std::size_t max_provider_bytes = 128;
    std::size_t max_path_bytes = 1024;
    std::size_t max_value_bytes = 64u * 1024u;
    std::size_t max_output_bytes = 1024u * 1024u;
};

struct SecretResolutionError {
    SecretError kind = SecretError::None;
    // Reference components are declarative identifiers, not resolved values.
    // They remain available to structured callers but are not included in the
    // default free-text diagnostic.
    std::string provider;
    std::string path;
};

// A per-operation resolver. It caches the same reference within one
// operation so a rotating backend cannot yield inconsistent values across
// argv/env/cwd fields, but it never caches across operations. Appended values
// are never scanned, preserving AVUI-CFG-019 non-recursive interpolation.
class SecretResolver {
  public:
    explicit SecretResolver(std::shared_ptr<SecretProvider> provider,
                            SecretResolutionLimits limits = {});
    ~SecretResolver();

    SecretResolver(const SecretResolver&) = delete;
    SecretResolver& operator=(const SecretResolver&) = delete;

    bool resolve_reference(std::string_view provider, std::string_view path,
                           std::string& value,
                           SecretResolutionError& error);

    // Resolve only ${secret:...} expressions present in `input`. Other text
    // and interpolation-looking text are copied verbatim. Values returned by
    // the provider are appended once and are not recursively inspected.
    bool resolve_text(std::string_view input, std::string& output,
                      SecretResolutionError& error);

    const std::vector<std::string>& resolved_values() const noexcept {
        return resolved_values_;
    }
    const SecretResolutionLimits& limits() const noexcept { return limits_; }

  private:
    using Reference = std::pair<std::string, std::string>;

    std::shared_ptr<SecretProvider> provider_;
    SecretResolutionLimits limits_;
    std::map<Reference, std::string> cache_;
    std::vector<std::string> resolved_values_;
    std::size_t reference_count_ = 0;
};

// Stable, value-free text for runtime errors and diagnostics.
std::string resolution_error_message(const SecretResolutionError& error);

} // namespace avui::secrets
