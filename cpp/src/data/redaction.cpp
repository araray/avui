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
        for (auto& [key, value] : payload.items()) {
            if (key_is_sensitive(key)) {
                // The whole subtree is replaced — nested secrets under a
                // sensitive key never leak (AVUI-DAT-040).
                value = policy_.mask;
                continue;
            }
            redact(value);
        }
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
    }
}

std::string Redactor::redact_text(std::string_view text) const {
    std::string out(text);
    // Explicit secret values first (longest first so overlapping markers
    // redact deterministically).
    std::vector<std::string> secrets = policy_.secret_values;
    std::sort(secrets.begin(), secrets.end(),
              [](const std::string& a, const std::string& b) {
                  return a.size() > b.size();
              });
    for (const std::string& secret : secrets) {
        if (secret.empty()) {
            continue;
        }
        std::size_t pos = 0;
        while ((pos = out.find(secret, pos)) != std::string::npos) {
            out.replace(pos, secret.size(), policy_.mask);
            pos += policy_.mask.size();
        }
    }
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

} // namespace avui::data
