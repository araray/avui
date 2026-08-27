// Secret redaction — AVUI-DAT-040 (file 06 §7.6.4 diagnostics rule; N-38).
// Provider and binding diagnostics MUST redact configured sensitive values
// (secrets, credentials, declared-sensitive fields) BEFORE recording in
// error records, envelope metadata, logs, inspector output, or crash
// reports. The pass is pattern-based (common key names plus explicit
// markers) and deterministic: the same input always produces the same
// redacted output.
//
// The redactor runs at the recording boundary (error records, diagnostic
// payloads), never on the live data path — parsed records keep their real
// values for model/binding use.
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

    // Free-text redaction (stderr heads, error digests): explicit secret
    // values are masked, and `key=value` / `key: value` spans whose key is
    // sensitive are masked up to the next whitespace.
    std::string redact_text(std::string_view text) const;

    const RedactionPolicy& policy() const { return policy_; }
    bool key_is_sensitive(std::string_view key) const;

  private:
    RedactionPolicy policy_;
    std::vector<std::string> keys_; // lowered built-ins + extras
};

} // namespace avui::data
