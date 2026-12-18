// The bounded time-travel debug buffer (spec file 13 §14.4.3;
// AVUI-OBS-015/016).
//
// One bounded ring per runtime captures recent normalized input events,
// provider deltas, scheduler ticks, and the resulting display-list frames
// (defaults: 1,024 events and 120 frames, each configurable downward), so a
// transient UI fault can be scrubbed after the fact instead of reproduced
// live. The buffer is inert capture over injected state: it owns no clock,
// terminal, provider, or application reference, so scrubbing cannot mutate
// the live application.
//
// Scrubbing moves a cursor through the retained frame history. The cursor
// is deterministic and sequence-addressed, so it survives eviction: it
// rides the application display sequence and is clamped forward to the
// oldest retained frame when eviction drops it, never backward. In headless
// mode the same cursor is scriptable, and the closed
// `avui.scrub-state/v1` document returned by scrub_state() is the
// overlay-consumable state projection; the visual overlay itself is
// registered by the integrator (B03 I03).
//
// The buffer shares the §14.2.1 redaction pipeline: every captured value is
// redacted and re-validated before retention, so enabling time travel never
// creates a shadow credential store. Retention is bounded per stream with
// visible eviction accounting, plus an optional tick-based age bound for
// frames (events and deltas carry no tick, so an age bound cannot honestly
// apply to them). Saving finalizes the retained history into a valid
// `avui.record/v1` envelope through the ordinary recording codec of
// avui/persistence/recording.hpp, at any retained horizon (including an
// empty buffer).
//
// Parity contract with python/avui/observability/time_travel.py: identical
// bounds, capture rules, sequence discipline, cursor semantics, scrub-state
// document, evidence shape, and save order, frozen by the shared corpus at
// tests/timetravel/.
//
// Errors: argument-domain failures throw ObservabilityError (the
// observability structured-error root); buffer-state, scrub-range, and
// sequence-domain failures throw TimeTravelError with a stable code.
// Like the recording codec, this module catches nothing and performs no
// ambient execution.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/data/sample.hpp>
#include <avui/observability/fields.hpp>
#include <avui/persistence/recording.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/event.hpp>

namespace avui::observability {

inline constexpr std::size_t kDefaultTimeTravelEventCapacity = 1024;
inline constexpr std::size_t kDefaultTimeTravelProviderDeltaCapacity = 1024;
inline constexpr std::size_t kDefaultTimeTravelFrameCapacity = 120;
inline constexpr std::string_view kScrubStateSchema = "avui.scrub-state/v1";

enum class TimeTravelErrorCode : std::uint8_t {
  State,      // capture after close, or reset after close
  ScrubRange, // cursor target outside the retained range
  Sequence,   // application sequence position not strictly increasing
};

const char *to_string(TimeTravelErrorCode code) noexcept;

class TimeTravelError : public Error {
public:
  TimeTravelError(TimeTravelErrorCode code, std::string message);
  TimeTravelErrorCode code() const noexcept { return code_; }

private:
  TimeTravelErrorCode code_;
};

struct TimeTravelOptions {
  std::size_t event_capacity = kDefaultTimeTravelEventCapacity;
  std::size_t provider_delta_capacity =
      kDefaultTimeTravelProviderDeltaCapacity;
  std::size_t frame_capacity = kDefaultTimeTravelFrameCapacity;
  std::optional<std::uint64_t> max_age_ms;
  data::RedactionPolicy redaction_policy{};
};

// One retained frame with its causative retained events: the evidence dump
// behind "the 20 frames before the divergence". The frozen event window
// makes eviction visible (a window whose events were evicted shows the seq
// span with fewer retained causative events).
struct FrameEvidence {
  std::uint64_t seq = 0;
  std::uint64_t epoch = 0;
  std::uint64_t tick_ms = 0;
  std::optional<std::uint64_t> first_event_seq;
  std::optional<std::uint64_t> last_event_seq;
  DisplayList frame;
  std::vector<Event> causative_events;

  nlohmann::json to_json() const;
};

// Closed overlay-consumable scrub state (`avui.scrub-state/v1`);
// canonical-JSON stable and byte-identical with the Python projection.
struct ScrubState {
  std::size_t event_capacity = 0;
  std::size_t provider_delta_capacity = 0;
  std::size_t frame_capacity = 0;
  std::optional<std::uint64_t> max_age_ms;
  std::size_t events = 0;
  std::size_t provider_deltas = 0;
  std::size_t frames = 0;
  bool cursor_live = true;
  std::optional<std::size_t> cursor_index;
  std::optional<std::uint64_t> cursor_seq;
  std::uint64_t evicted_events = 0;
  std::uint64_t evicted_provider_deltas = 0;
  std::uint64_t evicted_frames = 0;
  bool open = true;
  std::optional<std::uint64_t> oldest_seq;
  std::optional<std::uint64_t> newest_seq;
  std::optional<std::uint64_t> oldest_tick_ms;
  std::optional<std::uint64_t> newest_tick_ms;
  bool redaction_applied = false;

  nlohmann::json to_json() const;
};

// Bounded capture of events, provider deltas, ticks, and frames.
// Single-writer: capture calls must come from the owning application
// writer; scrub and inspection are read-only projections. Every retained
// value passed the shared redaction pipeline first, and every capture is
// atomic: a rejected capture mutates nothing.
class TimeTravelBuffer {
public:
  explicit TimeTravelBuffer(TimeTravelOptions options = {});

  TimeTravelBuffer(const TimeTravelBuffer &) = delete;
  TimeTravelBuffer &operator=(const TimeTravelBuffer &) = delete;

  // Retain one normalized input event / provider output envelope /
  // display-list frame delivered at a scheduler tick. Each redacts and
  // re-validates before retention. A sequence position not strictly
  // greater than the previous entry's in the same stream is a stable
  // structured failure: the buffer records the one shared application
  // sequence domain, not a private one. The tick travels with its frame
  // (the recording clock stream is aligned to frame sequences), and the
  // frame's causative event window — the events captured since the
  // previous frame — is frozen at capture time.
  bool capture_event(const Event &event);
  bool capture_provider_delta(const data::Sample &sample);
  bool capture_frame(std::uint64_t tick_ms, const DisplayList &frame);

  bool open() const noexcept;
  std::size_t event_count() const noexcept;
  std::size_t provider_delta_count() const noexcept;
  std::size_t frame_count() const noexcept;

  // Stop retention permanently. Idempotent; read-only projections stay
  // available after close (an operator may close and then dump evidence).
  void close() noexcept;

  // Drop every retained entry and counter, and reopen the cursor.
  // Terminal closure is not undoable: reset on a closed buffer is a
  // structured failure.
  void reset();

  // --- scrub cursor (read-only; never mutates retained entries) ---

  void scrub_to_index(std::size_t index); // 0-based retained index
  void scrub_to_seq(std::uint64_t seq);   // retained application seq
  void scrub_backward(std::size_t count = 1);
  void scrub_forward(std::size_t count = 1);
  void scrub_oldest();
  void scrub_newest() noexcept; // release the cursor to the live edge

  bool cursor_live() const noexcept;
  std::optional<std::size_t> cursor_index() const;
  std::optional<std::uint64_t> cursor_seq() const noexcept;

  // The closed overlay-consumable scrub-state document.
  ScrubState scrub_state() const;

  // The up-to-`count` retained frames ending at the cursor (at the live
  // edge, ending at the newest frame).
  std::vector<FrameEvidence> evidence_window(std::size_t count) const;

  // Finalize the retained history into a valid `avui.record/v1` file
  // through the recording codec injected by the host (the buffer owns no
  // header/identity of its own). Saving is read-only for the buffer.
  persistence::RecordingMetadata
  save(const std::filesystem::path &path,
       persistence::ApplicationRecorder &recorder) const;

private:
  struct FrameEntry {
    std::uint64_t seq = 0;
    std::uint64_t epoch = 0;
    std::uint64_t tick_ms = 0;
    std::optional<std::uint64_t> first_event_seq;
    std::optional<std::uint64_t> last_event_seq;
    DisplayList frame;
  };

  std::size_t frame_index_(std::size_t index) const;
  std::size_t stepped_index_(std::ptrdiff_t delta) const;
  void evict_frames_(std::uint64_t newest_tick);
  FrameEvidence evidence_(const FrameEntry &entry) const;

  std::size_t event_capacity_;
  std::size_t provider_delta_capacity_;
  std::size_t frame_capacity_;
  std::optional<std::uint64_t> max_age_ms_;
  data::Redactor redactor_;
  std::deque<Event> events_;
  std::deque<data::Sample> provider_deltas_;
  std::deque<FrameEntry> frames_;
  std::uint64_t evicted_events_ = 0;
  std::uint64_t evicted_provider_deltas_ = 0;
  std::uint64_t evicted_frames_ = 0;
  std::optional<std::uint64_t> first_open_event_seq_;
  std::optional<std::uint64_t> last_open_event_seq_;
  std::optional<std::uint64_t> last_event_seq_;
  std::optional<std::uint64_t> last_delta_sequence_;
  std::optional<std::uint64_t> last_frame_seq_;
  std::optional<std::uint64_t> cursor_seq_;
  bool redaction_applied_ = false;
  bool open_ = true;
};

} // namespace avui::observability
