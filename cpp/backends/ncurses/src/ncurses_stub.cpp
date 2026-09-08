// ncurses backend absence stub (AVUI-CPP-025). The build compiles this TU
// instead of ncurses_backend.cpp when ncursesw is not found or
// AVUI_BACKEND_NCURSES is off: the public header surface is unchanged,
// inspect_ncurses_availability() reports compiled=false, and initialize()
// fails with a typed Fatal BackendError. Nothing here links curses and
// nothing touches a terminal.
#include <avui/backend/ncurses.hpp>

namespace avui::backend::ncurses {

class NcursesBackend::Impl {
public:
  explicit Impl(Config config) : config_(std::move(config)) {
    profile_.backend.name = "ncurses";
    profile_.backend.version = config_.backend_version;
  }

  const CapabilityProfile &initialize() {
    throw BackendError(
        BackendErrorKind::Fatal, "initialize",
        "ncurses backend is not compiled (AVUI_BACKEND_NCURSES off or "
        "ncursesw not found)");
  }

  void shutdown() noexcept {
    initialized_ = false;
    shutdown_ = true;
  }

  void require_initialized(const char *operation) const {
    if (!initialized_ || shutdown_) {
      throw BackendError(BackendErrorKind::Fatal, operation,
                         "ncurses backend is not initialized");
    }
  }

  Config config_;
  CapabilityProfile profile_;
  InputModes input_modes_;
  bool initialized_ = false;
  bool shutdown_ = false;
};

NcursesBackend::NcursesBackend() : NcursesBackend(Config{}) {}

NcursesBackend::NcursesBackend(Config config)
    : impl_(std::make_unique<Impl>(std::move(config))) {}

NcursesBackend::NcursesBackend(std::FILE *input_stream,
                               std::FILE *output_stream, const Clock &clock,
                               std::function<std::uint64_t()> seq_source,
                               Config config)
    : NcursesBackend(std::move(config)) {
  (void)input_stream;
  (void)output_stream;
  (void)clock;
  (void)seq_source;
}

NcursesBackend::~NcursesBackend() = default;

const CapabilityProfile &NcursesBackend::initialize() {
  return impl_->initialize();
}
void NcursesBackend::shutdown() { impl_->shutdown(); }
Size NcursesBackend::size() const { return impl_->profile_.size; }
std::optional<Event> NcursesBackend::poll_event() {
  impl_->require_initialized("poll_event");
  return std::nullopt;
}
std::size_t NcursesBackend::pending_events() const { return 0; }
bool NcursesBackend::wait_for_event(std::int64_t timeout_ms) {
  impl_->require_initialized("wait_for_event");
  (void)timeout_ms;
  return false;
}
bool NcursesBackend::take_shutdown_request() { return false; }
void NcursesBackend::begin_transaction() {
  impl_->require_initialized("begin_transaction");
}
void NcursesBackend::write_run(Point, const Style &,
                               const std::vector<Cell> &) {
  impl_->require_initialized("write_run");
}
void NcursesBackend::clear_region(Rect, const Style &) {
  impl_->require_initialized("clear_region");
}
void NcursesBackend::set_cursor(const Cursor &) {
  impl_->require_initialized("set_cursor");
}
void NcursesBackend::hide_cursor() {
  impl_->require_initialized("hide_cursor");
}
bool NcursesBackend::commit() {
  impl_->require_initialized("commit");
  return false;
}
void NcursesBackend::set_title(const std::string &) {
  impl_->require_initialized("set_title");
}
InputModes NcursesBackend::set_input_modes(const InputModes &requested) {
  impl_->require_initialized("set_input_modes");
  (void)requested;
  return InputModes{};
}
const CapabilityProfile &NcursesBackend::capabilities() const {
  return impl_->profile_;
}

bool NcursesBackend::initialized() const noexcept {
  return impl_->initialized_;
}
bool NcursesBackend::shutdown_called() const noexcept {
  return impl_->shutdown_;
}
const InputModes &NcursesBackend::input_modes() const noexcept {
  return impl_->input_modes_;
}
std::uint64_t NcursesBackend::commits_attempted() const noexcept { return 0; }
std::uint64_t NcursesBackend::commits_succeeded() const noexcept { return 0; }
std::uint64_t NcursesBackend::titles_dropped() const noexcept { return 0; }
std::uint64_t NcursesBackend::hyperlinks_dropped() const noexcept { return 0; }
std::uint64_t NcursesBackend::input_events_dropped() const noexcept {
  return 0;
}
std::uint64_t NcursesBackend::cleanup_errors() const noexcept { return 0; }

bool ncurses_backend_compiled() noexcept { return false; }

AvailabilityInfo inspect_ncurses_availability() {
  AvailabilityInfo info;
  info.compiled = false;
  info.usable = false;
  info.detail = "ncurses backend is not compiled (AVUI_BACKEND_NCURSES off "
                "or ncursesw not found)";
  return info;
}

std::unique_ptr<Backend> make_ncurses_backend() {
  return make_ncurses_backend(NcursesBackend::Config{});
}

std::unique_ptr<Backend> make_ncurses_backend(NcursesBackend::Config config) {
  return std::make_unique<NcursesBackend>(std::move(config));
}

} // namespace avui::backend::ncurses
