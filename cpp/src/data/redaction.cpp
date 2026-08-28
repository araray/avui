// Secret redaction implementation — AVUI-DAT-040.
#include <avui/data/redaction.hpp>

#include <algorithm>
#include <cctype>

namespace avui::data {

namespace {

// Built-in sensitive key-name substrings (case-insensitive). A JSON member
// or text key matching ANY of these has its value masked.
constexpr const char* kBuiltinKeys[] = {
    "password", "passwd", "secret",     "token",   "api_key",
    "apikey",   "authorization", "auth", "credential", "private_key",
    "access_key", "session",  "cookie", "passphrase",
};

std::string lower(std::string_view s) {
    std::string out(s);
    std::transform(out.begin(), out.end(), out.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return out;
}

} // namespace

Redactor::Redactor(RedactionPolicy policy) : policy_(std::move(policy)) {
    keys_.reserve(std::size(kBuiltinKeys) + policy_.extra_keys.size());
    for (const char* k : kBuiltinKeys) {
        keys_.emplace_back(k);
    }
    for (const std::string& k : policy_.extra_keys) {
        keys_.push_back(lower(k));
    }
    for (const std::string& value : policy_.secret_values) {
        if (!value.empty()) {
            secret_values_.push_back(value);
        }
    }
    std::sort(secret_values_.begin(), secret_values_.end(),
              [](const std::string& a, const std::string& b) {
                  return a.size() > b.size();
              });
    secret_values_.erase(
        std::unique(secret_values_.begin(), secret_values_.end()),
        secret_values_.end());
}

bool Redactor::key_is_sensitive(std::string_view key) const {
    const std::string lowered = lower(key);
    for (const std::string& needle : keys_) {
        if (!needle.empty() && lowered.find(needle) != std::string::npos) {
            return true;
        }
    }
    return false;
}

void Redactor::redact(nlohmann::json& payload) const {
    if (payload.is_object()) {
        nlohmann::json rebuilt = nlohmann::json::object();
        for (auto& [key, value] : payload.items()) {
            if (key_is_sensitive(key)) {
                // The whole subtree is replaced — nested secrets under a
                // sensitive key never leak (AVUI-DAT-040).
                value = policy_.mask;
            } else {
                redact(value);
            }
            std::string output_key = redact_explicit_values(key);
            rebuilt[std::move(output_key)] = std::move(value);
        }
        payload = std::move(rebuilt);
        return;
    }
    if (payload.is_array()) {
        for (auto& element : payload) {
            redact(element);
        }
        return;
    }
    if (payload.is_string()) {
        payload = redact_text(payload.get_ref<const std::string&>());
        return;
    }
    if (!secret_values_.empty()) {
        const std::string spelling = payload.dump();
        if (std::find(secret_values_.begin(), secret_values_.end(), spelling) !=
            secret_values_.end()) {
            payload = policy_.mask;
        }
    }
}

void Redactor::redact_explicit_values(nlohmann::json& payload) const {
    if (payload.is_object()) {
        nlohmann::json rebuilt = nlohmann::json::object();
        for (auto& [key, value] : payload.items()) {
            redact_explicit_values(value);
            std::string output_key = redact_explicit_values(key);
            rebuilt[std::move(output_key)] = std::move(value);
        }
        payload = std::move(rebuilt);
        return;
    }
    if (payload.is_array()) {
        for (auto& element : payload) {
            redact_explicit_values(element);
        }
        return;
    }
    if (payload.is_string()) {
        payload = redact_explicit_values(payload.get_ref<const std::string&>());
        return;
    }
    if (!secret_values_.empty()) {
        const std::string spelling = payload.dump();
        if (std::find(secret_values_.begin(), secret_values_.end(), spelling) !=
            secret_values_.end()) {
            payload = policy_.mask;
        }
    }
}

std::string Redactor::redact_explicit_values(std::string_view text) const {
    std::string out;
    out.reserve(text.size());
    std::size_t cursor = 0;
    while (cursor < text.size()) {
        const std::string* matched = nullptr;
        for (const std::string& secret : secret_values_) {
            if (secret.size() <= text.size() - cursor &&
                text.compare(cursor, secret.size(), secret) == 0) {
                matched = &secret;
                break;
            }
        }
        if (matched != nullptr) {
            out += policy_.mask;
            cursor += matched->size();
        } else {
            out.push_back(text[cursor++]);
        }
    }
    return out;
}

std::string Redactor::redact_text(std::string_view text) const {
    std::string out = redact_explicit_values(text);
    // Sensitive `key=value` / `key: value` spans (stderr heads, digests).
    std::size_t pos = 0;
    const std::string& mask = policy_.mask;
    while (pos < out.size()) {
        // Find the start of a word (line start or after whitespace).
        if (pos != 0 && out[pos - 1] != ' ' && out[pos - 1] != '\t' &&
            out[pos - 1] != '\n' && out[pos - 1] != ',' &&
            out[pos - 1] != ';') {
            ++pos;
            continue;
        }
        std::size_t end = pos;
        while (end < out.size() &&
               (std::isalnum(static_cast<unsigned char>(out[end])) ||
                out[end] == '_' || out[end] == '-' || out[end] == '.')) {
            ++end;
        }
        if (end > pos && end < out.size() &&
            (out[end] == '=' || out[end] == ':') &&
            key_is_sensitive(std::string_view(out).substr(pos, end - pos))) {
            std::size_t value_start = end + 1;
            if (value_start < out.size() && out[value_start] == ' ') {
                ++value_start; // "key: value" spelling: keep the space
            }
            std::size_t value_end = value_start;
            while (value_end < out.size() && out[value_end] != ' ' &&
                   out[value_end] != '\t' && out[value_end] != '\n' &&
                   out[value_end] != ',' && out[value_end] != ';') {
                ++value_end;
            }
            out.replace(value_start, value_end - value_start, mask);
            pos = value_start + mask.size();
            continue;
        }
        pos = end > pos ? end : pos + 1;
    }
    return out;
}

ExplicitValueStreamRedactor::ExplicitValueStreamRedactor(
    RedactionPolicy policy)
    : mask_(std::move(policy.mask)) {
    for (std::string& value : policy.secret_values) {
        if (!value.empty()) {
            max_secret_bytes_ = std::max(max_secret_bytes_, value.size());
            secret_values_.push_back(std::move(value));
        }
    }
    std::sort(secret_values_.begin(), secret_values_.end(),
              [](const std::string& a, const std::string& b) {
                  return a.size() > b.size();
              });
    secret_values_.erase(
        std::unique(secret_values_.begin(), secret_values_.end()),
        secret_values_.end());
}

std::string ExplicitValueStreamRedactor::redact_prefix(std::size_t raw_bytes) {
    std::string output;
    output.reserve(raw_bytes);
    std::size_t cursor = 0;
    while (cursor < raw_bytes) {
        const std::string* matched = nullptr;
        for (const std::string& secret : secret_values_) {
            if (secret.size() <= pending_.size() - cursor &&
                pending_.compare(cursor, secret.size(), secret) == 0) {
                matched = &secret;
                break;
            }
        }
        if (matched != nullptr) {
            output += mask_;
            cursor += matched->size();
        } else {
            output.push_back(pending_[cursor++]);
        }
    }
    pending_.erase(0, cursor);
    return output;
}

std::string ExplicitValueStreamRedactor::push(std::string_view chunk) {
    pending_.append(chunk.data(), chunk.size());
    if (secret_values_.empty()) {
        return redact_prefix(pending_.size());
    }
    if (pending_.size() < max_secret_bytes_) {
        return {};
    }
    return redact_prefix(pending_.size() - max_secret_bytes_ + 1);
}

std::string ExplicitValueStreamRedactor::finish() {
    return redact_prefix(pending_.size());
}

} // namespace avui::data
