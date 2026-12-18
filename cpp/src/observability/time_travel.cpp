// The bounded time-travel debug buffer (spec file 13 §14.4.3;
// AVUI-OBS-015/016) — implementation of time_travel.hpp.
//
// Byte-parity discipline with python/avui/observability/time_travel.py:
// identical closed bounds (defaults 1,024 events / 1,024 provider deltas /
// 120 frames, each configurable downward), identical capture rules and
// sequence discipline, identical cursor semantics, identical canonical
// `avui.scrub-state/v1` scrub-state document and evidence shape, identical
// redaction-before-entry, and an identical save order through the shared
// recording codec. The shared corpus at tests/timetravel/ freezes the
// canonical documents.
#include <avui/observability/time_travel.hpp>

#include <algorithm>
#include <utility>

#include <avui/persistence/snapshot.hpp>

namespace avui::observability {
namespace {

constexpr std::size_t kMaxDiagnosticBytes = 512;

[[noreturn]] void fail(TimeTravelErrorCode code, std::string message) {
  throw TimeTravelError(code, std::move(message));
}

std::string bounded(std::string message) {
  if (message.size() > kMaxDiagnosticBytes) {
    message.resize(kMaxDiagnosticBytes);
  }
  std::replace(message.begin(), message.end(), '\n', ' ');
  return message;
}

std::size_t validate_capacity(std::size_t value, std::size_t maximum,
                              const char *name) {
  if (value < 1 || value > maximum) {
    throw ObservabilityError(std::string("time-travel ") + name +
                             " must be between 1 and " +
                             std::to_string(maximum));
  }
  return value;
}

const char *kNull = "null";

nlohmann::json optional_u64(const std::optional<std::uint64_t> &value) {
  if (value.has_value()) {
    return nlohmann::json(value.value());
  }
  return nullptr;
}

} // namespace

const char *to_string(TimeTravelErrorCode code) noexcept {
  switch (code) {
  case TimeTravelErrorCode::State:
    return "State";
  case TimeTravelErrorCode::ScrubRange:
    return "ScrubRange";
  case TimeTravelErrorCode::Sequence:
    return "Sequence";
  }
  return "Unknown";
}

TimeTravelError::TimeTravelError(TimeTravelErrorCode code, std::string message)
    : Error(bounded(std::move(message)), [&] {
        Error::Options options;
        options.code = "observability.time_travel_error";
        return options;
    }()), code_(code) {}

nlohmann::json FrameEvidence::to_json() const {
  nlohmann::json causative = nlohmann::json::array();
  for (const Event &event : causative_events) {
    causative.push_back(event.to_json());
  }
  return {
      {"seq", seq},
      {"epoch", epoch},
      {"tickMs", tick_ms},
      {"eventWindow",
       {{"firstSeq", optional_u64(first_event_seq)},
        {"lastSeq", optional_u64(last_event_seq)}}},
      {"frame", frame.to_json()},
      {"causativeEvents", std::move(causative)},
  };
}

nlohmann::json ScrubState::to_json() const {
  return {
      {"$schema", std::string(kScrubStateSchema)},
      {"bounds",
       {{"eventCapacity", event_capacity},
        {"providerDeltaCapacity", provider_delta_capacity},
        {"frameCapacity", frame_capacity},
        {"maxAgeMs", optional_u64(max_age_ms)}}},
      {"counts",
       {{"events", events},
        {"providerDeltas", provider_deltas},
        {"frames", frames}}},
      {"cursor",
       {{"live", cursor_live},
        {"index", cursor_index.has_value()
                      ? nlohmann::json(cursor_index.value())
                      : nlohmann::json(nullptr)},
        {"seq", optional_u64(cursor_seq)}}},
      {"eviction",
       {{"events", evicted_events},
        {"providerDeltas", evicted_provider_deltas},
        {"frames", evicted_frames}}},
      {"open", open},
      {"range",
       {{"oldestSeq", optional_u64(oldest_seq)},
        {"newestSeq", optional_u64(newest_seq)},
        {"oldestTickMs", optional_u64(oldest_tick_ms)},
        {"newestTickMs", optional_u64(newest_tick_ms)}}},
      {"redactionApplied", redaction_applied},
  };
}

TimeTravelBuffer::TimeTravelBuffer(TimeTravelOptions options)
    : event_capacity_(validate_capacity(options.event_capacity,
                                        kDefaultTimeTravelEventCapacity,
                                        "event_capacity")),
      provider_delta_capacity_(
          validate_capacity(options.provider_delta_capacity,
                            kDefaultTimeTravelProviderDeltaCapacity,
                            "provider_delta_capacity")),
      frame_capacity_(validate_capacity(options.frame_capacity,
                                        kDefaultTimeTravelFrameCapacity,
                                        "frame_capacity")),
      max_age_ms_(options.max_age_ms),
      redactor_(options.redaction_policy) {
  if (max_age_ms_.has_value() && max_age_ms_.value() == 0) {
    throw ObservabilityError("time-travel max_age_ms must be a positive integer");
  }
}

bool TimeTravelBuffer::open() const noexcept { return open_; }

void TimeTravelBuffer::close() noexcept { open_ = false; }

void TimeTravelBuffer::reset() {
  if (!open_) {
    fail(TimeTravelErrorCode::State, "cannot reset a closed time-travel buffer");
  }
  events_.clear();
  provider_deltas_.clear();
  frames_.clear();
  evicted_events_ = 0;
  evicted_provider_deltas_ = 0;
  evicted_frames_ = 0;
  first_open_event_seq_.reset();
  last_open_event_seq_.reset();
  last_event_seq_.reset();
  last_delta_sequence_.reset();
  last_frame_seq_.reset();
  cursor_seq_.reset();
  redaction_applied_ = false;
}

std::size_t TimeTravelBuffer::event_count() const noexcept {
  return events_.size();
}

std::size_t TimeTravelBuffer::provider_delta_count() const noexcept {
  return provider_deltas_.size();
}

std::size_t TimeTravelBuffer::frame_count() const noexcept {
  return frames_.size();
}

bool TimeTravelBuffer::capture_event(const Event &event) {
  if (!open_) {
    fail(TimeTravelErrorCode::State, "capture is closed for this time-travel buffer");
  }
  nlohmann::json encoded = event.to_json();
  redactor_.redact(encoded);
  if (encoded != event.to_json()) {
    redaction_applied_ = true;
  }
  Event revalidated = Event::from_json(encoded);
  if (last_event_seq_.has_value() && revalidated.seq <= last_event_seq_.value()) {
    fail(TimeTravelErrorCode::Sequence,
         "time-travel event sequence is not strictly increasing");
  }
  events_.push_back(revalidated);
  last_event_seq_ = revalidated.seq;
  if (!first_open_event_seq_.has_value()) {
    first_open_event_seq_ = revalidated.seq;
  }
  last_open_event_seq_ = revalidated.seq;
  while (events_.size() > event_capacity_) {
    events_.pop_front();
    ++evicted_events_;
  }
  return true;
}

bool TimeTravelBuffer::capture_provider_delta(const data::Sample &sample) {
  if (!open_) {
    fail(TimeTravelErrorCode::State, "capture is closed for this time-travel buffer");
  }
  nlohmann::json encoded = sample.to_json();
  redactor_.redact(encoded);
  if (encoded != sample.to_json()) {
    redaction_applied_ = true;
  }
  data::Sample revalidated = data::Sample::from_json(encoded);
  if (last_delta_sequence_.has_value() &&
      revalidated.sequence <= last_delta_sequence_.value()) {
    fail(TimeTravelErrorCode::Sequence,
         "time-travel provider delta sequence is not strictly increasing");
  }
  provider_deltas_.push_back(revalidated);
  last_delta_sequence_ = revalidated.sequence;
  while (provider_deltas_.size() > provider_delta_capacity_) {
    provider_deltas_.pop_front();
    ++evicted_provider_deltas_;
  }
  return true;
}

bool TimeTravelBuffer::capture_frame(std::uint64_t tick_ms,
                                     const DisplayList &frame) {
  if (!open_) {
    fail(TimeTravelErrorCode::State, "capture is closed for this time-travel buffer");
  }
  nlohmann::json encoded = frame.to_json();
  redactor_.redact(encoded);
  if (encoded != frame.to_json()) {
    redaction_applied_ = true;
  }
  DisplayList revalidated = DisplayList::from_json(encoded);
  if (last_frame_seq_.has_value() && revalidated.seq <= last_frame_seq_.value()) {
    fail(TimeTravelErrorCode::Sequence,
         "time-travel frame sequence is not strictly increasing");
  }
  FrameEntry entry;
  entry.seq = revalidated.seq;
  entry.epoch = revalidated.epoch;
  entry.tick_ms = tick_ms;
  entry.first_event_seq = first_open_event_seq_;
  entry.last_event_seq = last_open_event_seq_;
  entry.frame = revalidated;
  frames_.push_back(std::move(entry));
  last_frame_seq_ = revalidated.seq;
  first_open_event_seq_.reset();
  last_open_event_seq_.reset();
  evict_frames_(tick_ms);
  return true;
}

void TimeTravelBuffer::scrub_to_index(std::size_t index) {
  const std::size_t selected = frame_index_(index);
  cursor_seq_ = frames_[selected].seq;
}

void TimeTravelBuffer::scrub_to_seq(std::uint64_t seq) {
  for (const FrameEntry &entry : frames_) {
    if (entry.seq == seq) {
      cursor_seq_ = seq;
      return;
    }
  }
  fail(TimeTravelErrorCode::ScrubRange,
       "scrub sequence is outside the retained range");
}

void TimeTravelBuffer::scrub_backward(std::size_t count) {
  cursor_seq_ = frames_[stepped_index_(-static_cast<std::ptrdiff_t>(count))].seq;
}

void TimeTravelBuffer::scrub_forward(std::size_t count) {
  cursor_seq_ = frames_[stepped_index_(static_cast<std::ptrdiff_t>(count))].seq;
}

void TimeTravelBuffer::scrub_oldest() {
  if (frames_.empty()) {
    fail(TimeTravelErrorCode::ScrubRange, "scrub requires a retained frame");
  }
  cursor_seq_ = frames_.front().seq;
}

void TimeTravelBuffer::scrub_newest() noexcept { cursor_seq_.reset(); }

bool TimeTravelBuffer::cursor_live() const noexcept {
  return !cursor_seq_.has_value();
}

std::optional<std::size_t> TimeTravelBuffer::cursor_index() const {
  if (!cursor_seq_.has_value()) {
    return std::nullopt;
  }
  for (std::size_t index = 0; index < frames_.size(); ++index) {
    if (frames_[index].seq == cursor_seq_.value()) {
      return index;
    }
  }
  return std::nullopt;
}

std::optional<std::uint64_t> TimeTravelBuffer::cursor_seq() const noexcept {
  return cursor_seq_;
}

ScrubState TimeTravelBuffer::scrub_state() const {
  ScrubState state;
  state.event_capacity = event_capacity_;
  state.provider_delta_capacity = provider_delta_capacity_;
  state.frame_capacity = frame_capacity_;
  state.max_age_ms = max_age_ms_;
  state.events = events_.size();
  state.provider_deltas = provider_deltas_.size();
  state.frames = frames_.size();
  state.cursor_live = !cursor_seq_.has_value();
  state.cursor_index = cursor_index();
  state.cursor_seq = cursor_seq_;
  state.evicted_events = evicted_events_;
  state.evicted_provider_deltas = evicted_provider_deltas_;
  state.evicted_frames = evicted_frames_;
  state.open = open_;
  if (!frames_.empty()) {
    state.oldest_seq = frames_.front().seq;
    state.newest_seq = frames_.back().seq;
    state.oldest_tick_ms = frames_.front().tick_ms;
    state.newest_tick_ms = frames_.back().tick_ms;
  }
  state.redaction_applied = redaction_applied_;
  return state;
}

std::vector<FrameEvidence> TimeTravelBuffer::evidence_window(std::size_t count) const {
  if (count > frame_capacity_) {
    throw ObservabilityError(
        "time-travel evidence window cannot exceed the frame capacity");
  }
  std::size_t end = frames_.size();
  const std::optional<std::size_t> cursor = cursor_index();
  if (cursor.has_value()) {
    end = cursor.value() + 1;
  }
  const std::size_t start = end > count ? end - count : 0;
  std::vector<FrameEvidence> evidence;
  for (std::size_t index = start; index < end; ++index) {
    evidence.push_back(evidence_(frames_[index]));
  }
  return evidence;
}

persistence::RecordingMetadata
TimeTravelBuffer::save(const std::filesystem::path &path,
                       persistence::ApplicationRecorder &recorder) const {
  for (const Event &event : events_) {
    recorder.capture_input(event);
  }
  for (const data::Sample &sample : provider_deltas_) {
    recorder.capture_provider(sample);
  }
  for (const FrameEntry &entry : frames_) {
    recorder.capture_frame(entry.tick_ms, entry.frame);
  }
  return recorder.finalize(path);
}

std::size_t TimeTravelBuffer::frame_index_(std::size_t index) const {
  if (frames_.empty() || index >= frames_.size()) {
    fail(TimeTravelErrorCode::ScrubRange,
         "scrub index is outside the retained range");
  }
  return index;
}

std::size_t TimeTravelBuffer::stepped_index_(std::ptrdiff_t delta) const {
  std::ptrdiff_t current = frames_.empty()
                               ? std::ptrdiff_t{0}
                               : static_cast<std::ptrdiff_t>(frames_.size()) - 1;
  const std::optional<std::size_t> cursor = cursor_index();
  if (cursor.has_value()) {
    current = static_cast<std::ptrdiff_t>(cursor.value());
  }
  const std::ptrdiff_t target = current + delta;
  if (frames_.empty() || target < 0 ||
      target >= static_cast<std::ptrdiff_t>(frames_.size())) {
    fail(TimeTravelErrorCode::ScrubRange,
         "scrub step is outside the retained range");
  }
  return static_cast<std::size_t>(target);
}

void TimeTravelBuffer::evict_frames_(std::uint64_t newest_tick) {
  while (frames_.size() > frame_capacity_) {
    frames_.pop_front();
    ++evicted_frames_;
  }
  if (max_age_ms_.has_value()) {
    const std::uint64_t horizon = newest_tick - max_age_ms_.value();
    while (!frames_.empty() && frames_.front().tick_ms < horizon) {
      frames_.pop_front();
      ++evicted_frames_;
    }
  }
  if (!frames_.empty() && cursor_seq_.has_value() &&
      cursor_seq_.value() < frames_.front().seq) {
    cursor_seq_ = frames_.front().seq;
  }
}

FrameEvidence TimeTravelBuffer::evidence_(const FrameEntry &entry) const {
  FrameEvidence evidence;
  evidence.seq = entry.seq;
  evidence.epoch = entry.epoch;
  evidence.tick_ms = entry.tick_ms;
  evidence.first_event_seq = entry.first_event_seq;
  evidence.last_event_seq = entry.last_event_seq;
  evidence.frame = entry.frame;
  if (entry.first_event_seq.has_value() && entry.last_event_seq.has_value()) {
    for (const Event &event : events_) {
      if (event.seq >= entry.first_event_seq.value() &&
          event.seq <= entry.last_event_seq.value()) {
        evidence.causative_events.push_back(event);
      }
    }
  }
  return evidence;
}

} // namespace avui::observability
