// Secret redaction — AVUI-DAT-040 (file 06 §7.6.4 diagnostics rule; N-38).
// Provider and binding diagnostics MUST redact configured sensitive values
// (secrets, credentials, declared-sensitive fields) BEFORE recording in
// error records, envelope metadata, logs, inspector output, or crash
// reports. The pass is pattern-based (common key names plus explicit
// markers) and deterministic: the same input always produces the same
// redacted output.
//
// The broad sensitive-key heuristic runs only at recording boundaries so
// ordinary live records keep their data shape. Exact values obtained from an
// injected secret provider are stricter: runtime consumers scrub those bytes
// before parsing and again before a record can cross into a model/snapshot
// boundary (AVUI-CFG-020).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::data {

struct RedactionPolicy {
    // Additional case-insensitive key-name substrings treated as sensitive
    // (merged over the built-in set: password, passwd, secret, token,
    // api_key/apikey, authorization, auth, credential, private_key,
    // access_key, session, cookie).
    std::vector<std::string> extra_keys;
    // Explicit secret VALUES: every occurrence in any string is masked
    // (the "explicit markers" half of the rule).
    std::vector<std::string> secret_values;
    std::string mask = "***REDACTED***";
};

class Redactor {
  public:
    explicit Redactor(RedactionPolicy policy = {});

    // Recursive in-place redaction of a diagnostic payload: object members
    // whose KEY matches a sensitive name have their value masked
    // (recursively — the whole subtree is replaced); strings are scanned
    // for explicit secret values.
    void redact(nlohmann::json& payload) const;

    // Redact only explicit secret values, including occurrences in object
    // keys and JSON primitive spellings. Runtime consumers use this on live
    // process/file data after injecting the values resolved for that single
    // operation; the broader sensitive-key heuristic remains diagnostic-only.
    void redact_explicit_values(nlohmann::json& payload) const;

    // Exact-value-only text pass used before parsing untrusted process output.
    std::string redact_explicit_values(std::string_view text) const;

    // Free-text redaction (stderr heads, error digests): explicit secret
    // values are masked, and `key=value` / `key: value` spans whose key is
    // sensitive are masked up to the next whitespace.
    std::string redact_text(std::string_view text) const;

    const RedactionPolicy& policy() const { return policy_; }
    bool key_is_sensitive(std::string_view key) const;

  private:
    RedactionPolicy policy_;
    std::vector<std::string> keys_; // lowered built-ins + extras
    std::vector<std::string> secret_values_; // non-empty, longest first
};

// Stateful exact-value redaction for streaming bytes. `push` retains at most
// max(secret length)-1 raw bytes so a value split across arbitrary chunks is
// still masked before it reaches a parser. `finish` flushes the bounded tail.
class ExplicitValueStreamRedactor {
  public:
    explicit ExplicitValueStreamRedactor(RedactionPolicy policy = {});

    std::string push(std::string_view chunk);
    std::string finish();
    std::size_t pending_bytes() const noexcept { return pending_.size(); }

  private:
    std::string redact_prefix(std::size_t raw_bytes);

    std::vector<std::string> secret_values_;
    std::string mask_;
    std::string pending_;
    std::size_t max_secret_bytes_ = 0;
};

} // namespace avui::data
