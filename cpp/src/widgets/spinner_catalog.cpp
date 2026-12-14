// Registered spinner catalog — see the header for the contract notes.
#include <avui/widgets/spinner_catalog.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

namespace avui::widgets {
namespace {

SpinnerRegistrationResult rejected(std::string diagnostic) {
    return SpinnerRegistrationResult{false, std::move(diagnostic)};
}

// A name is quoted the way the Python twin's diagnostics quote it.
std::string quoted(std::string_view name) {
    return "'" + std::string(name) + "'";
}

SpinnerRegistrationResult validate_spec(const SpinnerSpec& spec) {
    if (spec.name.empty()) {
        return rejected("spinner registry: a bounded name is required");
    }
    if (spec.name.size() > kMaxSpinnerNameBytes) {
        return rejected("spinner registry: name exceeds " +
                       std::to_string(kMaxSpinnerNameBytes) + " bytes");
    }
    if (spec.frames.size() < 1 || spec.frames.size() > kMaxSpinnerFrames) {
        return rejected("spinner registry: " + quoted(spec.name) +
                       " needs 1 to " + std::to_string(kMaxSpinnerFrames) +
                       " frames");
    }
    for (const std::string& frame : spec.frames) {
        if (frame.empty()) {
            return rejected("spinner registry: " + quoted(spec.name) +
                           " frames must be non-empty strings");
        }
        if (frame.size() > kMaxSpinnerFrameBytes) {
            return rejected("spinner registry: " + quoted(spec.name) +
                           " frames exceed " +
                           std::to_string(kMaxSpinnerFrameBytes) + " bytes");
        }
    }
    if (spec.interval_frames < 1 ||
        spec.interval_frames > kMaxSpinnerIntervalFrames) {
        return rejected("spinner registry: " + quoted(spec.name) +
                       " interval_frames must be an integer in [1, " +
                       std::to_string(kMaxSpinnerIntervalFrames) + "]");
    }
    return SpinnerRegistrationResult{true, ""};
}

const SpinnerSpec* find_entry(const std::vector<SpinnerSpec>& entries,
                             std::string_view name) {
    const auto found = std::find_if(
        entries.begin(), entries.end(),
        [name](const SpinnerSpec& spec) { return spec.name == name; });
    return found == entries.end() ? nullptr : &*found;
}

// Shipped catalog (rich-compatible naming); frames are byte-identical in
// both runtimes. ASCII fallbacks exist for every mood: line, simpleDots,
// simpleDotsScrolling and bouncingBar are pure ASCII.
void register_built_ins(SpinnerRegistry& registry) {
    const auto register_built_in = [&registry](SpinnerSpec spec) {
        const SpinnerRegistrationResult result =
            registry.register_spec(std::move(spec));
        if (!result.ok) {
            // The shipped entries are compile-time constants; a refusal is a
            // catalog-authoring bug, not a runtime condition.
            throw std::runtime_error(result.diagnostic);
        }
    };
    register_built_in(SpinnerSpec{
        "dots",
        {"\xE2\xA0\x8B", "\xE2\xA0\x99", "\xE2\xA0\xB9", "\xE2\xA0\xB8",
         "\xE2\xA0\xBC", "\xE2\xA0\xB4", "\xE2\xA0\xA6", "\xE2\xA0\xA7",
         "\xE2\xA0\x87", "\xE2\xA0\x8F"},
        1});
    register_built_in(SpinnerSpec{
        "dots2",
        {"\xE2\xA3\xBE", "\xE2\xA3\xBD", "\xE2\xA3\xBB", "\xE2\xA2\xBF",
         "\xE2\xA1\xBF", "\xE2\xA1\x9F", "\xE2\xA3\xB9", "\xE2\xA3\xB7"},
        1});
    register_built_in(SpinnerSpec{"line", {"|", "/", "-", "\\"}, 2});
    register_built_in(SpinnerSpec{
        "line2",
        {"\xE2\xA0\x82", "-", "\xE2\x80\x93", "\xE2\x80\x94",
         "\xE2\x80\x93", "-"},
        2});
    register_built_in(SpinnerSpec{
        "pipe",
        {"\xE2\x94\xA4", "\xE2\x94\x98", "\xE2\x94\xB4", "\xE2\x94\x94",
         "\xE2\x94\x9C", "\xE2\x94\x8C", "\xE2\x94\xAC", "\xE2\x94\x90"},
        1});
    register_built_in(SpinnerSpec{"simpleDots", {".  ", ".. ", "..."}, 4});
    register_built_in(SpinnerSpec{"simpleDotsScrolling",
                                 {".  ", ".. ", "...", " ..", "  .", "   "},
                                 2});
    register_built_in(SpinnerSpec{
        "arrow",
        {"\xE2\x86\x90", "\xE2\x86\x96", "\xE2\x86\x91", "\xE2\x86\x97",
         "\xE2\x86\x92", "\xE2\x86\x98", "\xE2\x86\x93", "\xE2\x86\x99"},
        1});
    register_built_in(SpinnerSpec{
        "bouncingBar",
        {"[    ]", "[=   ]", "[==  ]", "[=== ]", "[ ===]", "[  ==]",
         "[   =]", "[    ]", "[   =]", "[  ==]", "[ ===]", "[=== ]",
         "[==  ]", "[=   ]"},
        1});
    register_built_in(
        SpinnerSpec{"toggle", {"\xE2\x8A\xB6", "\xE2\x8A\xB7"}, 3});
}

} // namespace

SpinnerRegistrationResult SpinnerRegistry::register_spec(SpinnerSpec spec) {
    const SpinnerRegistrationResult validation = validate_spec(spec);
    if (!validation.ok) {
        return validation;
    }
    const SpinnerSpec* existing = find_entry(entries_, spec.name);
    if (existing == nullptr && entries_.size() >= kMaxSpinnerNames) {
        return rejected("spinner registry: at most " +
                       std::to_string(kMaxSpinnerNames) +
                       " spinners are allowed");
    }
    if (existing != nullptr) {
        const bool identical =
            existing->interval_frames == spec.interval_frames &&
            existing->frames == spec.frames;
        if (!identical) {
            return rejected("spinner registry: duplicate spinner " +
                           quoted(spec.name));
        }
        return SpinnerRegistrationResult{true, ""};
    }
    entries_.push_back(std::move(spec));
    return SpinnerRegistrationResult{true, ""};
}

const SpinnerSpec* SpinnerRegistry::lookup(std::string_view name) const {
    return find_entry(entries_, name);
}

bool SpinnerRegistry::contains(std::string_view name) const {
    return lookup(name) != nullptr;
}

std::vector<std::string> SpinnerRegistry::names() const {
    std::vector<std::string> names;
    names.reserve(entries_.size());
    for (const SpinnerSpec& spec : entries_) {
        names.push_back(spec.name);
    }
    return names;
}

const std::string* SpinnerRegistry::frame_at(std::string_view name,
                                            std::int64_t phase) const {
    const SpinnerSpec* spec = lookup(name);
    if (spec == nullptr) {
        return nullptr;
    }
    const std::size_t index = static_cast<std::size_t>(
        (phase / spec->interval_frames) %
        static_cast<std::int64_t>(spec->frames.size()));
    return &spec->frames[index];
}

SpinnerRegistry& default_spinner_registry() {
    static SpinnerRegistry registry = [] {
        SpinnerRegistry fresh;
        register_built_ins(fresh);
        return fresh;
    }();
    return registry;
}

} // namespace avui::widgets
