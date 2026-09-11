// Injected secret-provider contract and bounded point-of-use resolver
// (AVUI-CFG-020).
#include <avui/secrets/provider.hpp>

#include <algorithm>
#include <utility>

#include <avui/text/utf8.hpp>

#include "../data/i18n_messages.hpp"

namespace avui::secrets {
namespace {

void wipe(std::string& value) noexcept {
    volatile char* bytes = value.empty() ? nullptr : &value[0];
    for (std::size_t index = 0; index < value.size(); ++index) {
        bytes[index] = 0;
    }
    value.clear();
}

bool valid_component(std::string_view value, std::size_t limit) {
    return !value.empty() && value.size() <= limit &&
           value.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(value);
}

bool append_bounded(std::string_view value, std::size_t limit,
                    std::string& output) {
    if (value.size() > limit || output.size() > limit - value.size()) {
        return false;
    }
    output.append(value.data(), value.size());
    return true;
}

} // namespace

const char* to_string(SecretError error) noexcept {
    switch (error) {
    case SecretError::None:
        return "none";
    case SecretError::ProviderUnavailable:
        return "provider-unavailable";
    case SecretError::NotFound:
        return "not-found";
    case SecretError::AccessDenied:
        return "access-denied";
    case SecretError::TooLarge:
        return "too-large";
    case SecretError::InvalidReference:
        return "invalid-reference";
    case SecretError::InvalidValue:
        return "invalid-value";
    case SecretError::Internal:
        return "internal";
    }
    return "internal";
}

SecretResult::SecretResult(SecretError error, std::string value)
    : error_(error), value_(std::move(value)) {}

SecretResult SecretResult::success(std::string value) {
    return SecretResult(SecretError::None, std::move(value));
}

SecretResult SecretResult::failure(SecretError error) {
    return SecretResult(error == SecretError::None ? SecretError::Internal
                                                    : error,
                        {});
}

SecretResult::SecretResult(SecretResult&& other)
    : error_(other.error_), value_(other.value_) {
    wipe(other.value_);
    other.error_ = SecretError::Internal;
}

SecretResult& SecretResult::operator=(SecretResult&& other) {
    if (this == &other) {
        return *this;
    }
    wipe(value_);
    error_ = other.error_;
    value_ = other.value_;
    wipe(other.value_);
    other.error_ = SecretError::Internal;
    return *this;
}

SecretResult::~SecretResult() { wipe(value_); }

std::string SecretResult::take_value() {
    if (!ok()) {
        return {};
    }
    std::string value = value_;
    wipe(value_);
    return value;
}

SecretResolver::SecretResolver(std::shared_ptr<SecretProvider> provider,
                               SecretResolutionLimits limits)
    : provider_(std::move(provider)), limits_(limits) {
    // Zero limits would make the advertised bounded contract ambiguous.
    // Clamp them to a rejecting-but-defined minimum instead.
    limits_.max_references = std::max<std::size_t>(1, limits_.max_references);
    limits_.max_provider_bytes =
        std::max<std::size_t>(1, limits_.max_provider_bytes);
    limits_.max_path_bytes = std::max<std::size_t>(1, limits_.max_path_bytes);
    limits_.max_value_bytes = std::max<std::size_t>(1, limits_.max_value_bytes);
    limits_.max_output_bytes =
        std::max<std::size_t>(1, limits_.max_output_bytes);
}

SecretResolver::~SecretResolver() {
    for (auto& [reference, value] : cache_) {
        (void)reference;
        wipe(value);
    }
    for (std::string& value : resolved_values_) {
        wipe(value);
    }
}

bool SecretResolver::resolve_reference(std::string_view provider,
                                       std::string_view path,
                                       std::string& value,
                                       SecretResolutionError& error) {
    error = {};
    wipe(value);
    if (++reference_count_ > limits_.max_references) {
        error.kind = SecretError::TooLarge;
        return false;
    }
    if (!valid_component(provider, limits_.max_provider_bytes) ||
        !valid_component(path, limits_.max_path_bytes)) {
        error.kind = SecretError::InvalidReference;
        return false;
    }
    error.provider.assign(provider.data(), provider.size());
    error.path.assign(path.data(), path.size());
    const Reference key{error.provider, error.path};
    const auto cached = cache_.find(key);
    if (cached != cache_.end()) {
        value = cached->second;
        return true;
    }
    if (!provider_) {
        error.kind = SecretError::ProviderUnavailable;
        return false;
    }

    SecretResult result = SecretResult::failure(SecretError::Internal);
    try {
        result = provider_->resolve(provider, path);
    } catch (...) {
        error.kind = SecretError::Internal;
        return false;
    }
    if (!result.ok()) {
        error.kind = result.error();
        if (error.kind == SecretError::None) {
            error.kind = SecretError::Internal;
        }
        return false;
    }
    std::string resolved = result.take_value();
    if (resolved.size() > limits_.max_value_bytes) {
        wipe(resolved);
        error.kind = SecretError::TooLarge;
        return false;
    }
    if (resolved.find('\0') != std::string::npos ||
        !text::is_valid_utf8(resolved)) {
        wipe(resolved);
        error.kind = SecretError::InvalidValue;
        return false;
    }

    try {
        auto inserted = cache_.emplace(key, std::move(resolved));
        value = inserted.first->second;
        if (!value.empty() &&
            std::find(resolved_values_.begin(), resolved_values_.end(), value) ==
                resolved_values_.end()) {
            resolved_values_.push_back(value);
        }
    } catch (...) {
        wipe(resolved);
        wipe(value);
        error.kind = SecretError::Internal;
        return false;
    }
    return true;
}

bool SecretResolver::resolve_text(std::string_view input, std::string& output,
                                  SecretResolutionError& error) {
    wipe(output);
    error = {};
    const auto reject = [&](SecretError fallback) {
        wipe(output);
        if (error.kind == SecretError::None) {
            error.kind = fallback;
        }
        return false;
    };
    std::size_t cursor = 0;
    for (;;) {
        const std::size_t begin = input.find("${secret:", cursor);
        if (begin == std::string_view::npos) {
            if (!append_bounded(input.substr(cursor), limits_.max_output_bytes,
                                output)) {
                error.kind = SecretError::TooLarge;
                return reject(SecretError::TooLarge);
            }
            return true;
        }
        if (!append_bounded(input.substr(cursor, begin - cursor),
                            limits_.max_output_bytes, output)) {
            error.kind = SecretError::TooLarge;
            return reject(SecretError::TooLarge);
        }
        const std::size_t close = input.find('}', begin + 9);
        if (close == std::string_view::npos) {
            error.kind = SecretError::InvalidReference;
            return reject(SecretError::InvalidReference);
        }
        const std::string_view payload =
            input.substr(begin + 9, close - begin - 9);
        const std::size_t slash = payload.find('/');
        if (slash == std::string_view::npos || slash == 0 ||
            slash + 1 >= payload.size()) {
            error.kind = SecretError::InvalidReference;
            return reject(SecretError::InvalidReference);
        }
        std::string resolved;
        if (!resolve_reference(payload.substr(0, slash),
                               payload.substr(slash + 1), resolved, error)) {
            return reject(SecretError::Internal);
        }
        if (!append_bounded(resolved, limits_.max_output_bytes, output)) {
            wipe(resolved);
            error.kind = SecretError::TooLarge;
            return reject(SecretError::TooLarge);
        }
        wipe(resolved);
        cursor = close + 1;
    }
}

std::string resolution_error_message(const SecretResolutionError& error) {
    return data::l10n::translate(
        "secrets.resolution.failed",
        {{"kind", i18n::Argument::text(to_string(
                      error.kind == SecretError::None ? SecretError::Internal
                                                      : error.kind))}});
}

} // namespace avui::secrets
