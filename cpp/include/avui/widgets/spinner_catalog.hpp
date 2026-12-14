// Registered spinner catalog (AVUI-WID-056, OBS-022 backing registry).
//
// A bounded, closed-name registry of frame sequences for animated LOADING
// placeholders and the container overlay. Entries are data, never code: an
// unknown name degrades to the static placeholder at render time, never an
// import or a hang. Frames are plain text glyphs so every spinner survives
// mono terminals and TERM=dumb (AVUI-WID-008); the frame advance itself
// is owned by the scoped scheduler (file 16 §16.3), never by this module.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace avui::widgets {

// Registry bounds (AVUI-WID-056 bounded closed-name surface).
inline constexpr std::size_t kMaxSpinnerNames = 64;
inline constexpr std::size_t kMaxSpinnerNameBytes = 64;
inline constexpr std::size_t kMaxSpinnerFrames = 16;
inline constexpr std::size_t kMaxSpinnerFrameBytes = 256;
inline constexpr std::int64_t kMaxSpinnerIntervalFrames = 16;
inline constexpr const char* kDefaultSpinnerName = "dots";

// One catalog entry: a named frame cycle with a tick stride. The stride is
// the number of scheduler ticks a frame is held for (rich-compatible
// interval_frames).
struct SpinnerSpec {
    std::string name;
    std::vector<std::string> frames;
    std::int64_t interval_frames = 1;
};

// Registration outcome. Validation failures are reported as diagnostics,
// never thrown: a refused entry leaves the registry untouched.
struct SpinnerRegistrationResult {
    bool ok = false;
    std::string diagnostic;
};

// Deterministic closed-name spinner registry (bounded entries, idempotent
// re-registration of an identical spec, refusal of a conflicting one).
class SpinnerRegistry {
  public:
    // Validate + insert. `register` is a keyword; the _spec suffix keeps
    // the Python twin's register(spec) surface.
    SpinnerRegistrationResult register_spec(SpinnerSpec spec);

    // nullptr for unknown names (render-time degrade, never a throw).
    const SpinnerSpec* lookup(std::string_view name) const;
    bool contains(std::string_view name) const;
    std::vector<std::string> names() const;

    // The frame at a tick count; nullptr for unknown names. The stride is
    // integer division: frame_at == frames[(phase / interval) % count].
    const std::string* frame_at(std::string_view name,
                                std::int64_t phase) const;

  private:
    std::vector<SpinnerSpec> entries_;
};

// The process-wide catalog with the shipped entries registered.
SpinnerRegistry& default_spinner_registry();

} // namespace avui::widgets
