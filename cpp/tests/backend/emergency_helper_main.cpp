// Subprocess helper for the B06 R2 emergency-restoration tests. Each mode
// installs the emergency handlers, corrupts or uses the terminal as the mode
// requests, then takes the requested fatal/termination/watchdog action so the
// parent can verify restoration bytes, exit status, and bounded teardown
// (AVUI-REL-013/014, AVUI-REL-015 watchdog).
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>

#ifndef _WIN32
#include <termios.h>
#include <unistd.h>
#endif

#include "terminal_recovery.hpp"

int main(int argc, char **argv) {
  if (argc < 3) {
    std::fputs("usage: emergency_helper MODE OUTPUT_FD [GRACE_MS]\n", stderr);
    return 3;
  }
  const std::string mode = argv[1];
  const int output_fd = std::atoi(argv[2]);

  avui::cli::recovery::EmergencyRestoreOptions options;
  options.output_fd = output_fd;

  if (mode == "watchdog") {
    const int grace_ms = argc > 3 ? std::atoi(argv[3]) : 300;
    options.watchdog_grace = std::chrono::milliseconds(grace_ms);
    if (!avui::cli::recovery::install_emergency_terminal_restore(options)) {
      std::fputs("install failed\n", stderr);
      return 4;
    }
    if (!avui::cli::recovery::arm_emergency_watchdog()) {
      std::fputs("arm failed\n", stderr);
      return 5;
    }
    // Simulates teardown that never returns (stuck plugin/worker/transport).
    std::this_thread::sleep_for(std::chrono::seconds(30));
    std::fputs("watchdog did not fire\n", stderr);
    return 6;
  }

  // Fatal/termination modes never reach orderly restoration; the handlers
  // must emit the emergency sequence themselves.
  options.watchdog_grace = std::chrono::milliseconds(0);
  if (!avui::cli::recovery::install_emergency_terminal_restore(options)) {
    std::fputs("install failed\n", stderr);
    return 4;
  }

  if (mode == "segv") {
    ::raise(SIGSEGV);
  } else if (mode == "abort") {
    ::raise(SIGABRT);
  } else if (mode == "term") {
    ::raise(SIGTERM);
  } else if (mode == "int") {
    ::raise(SIGINT);
  } else if (mode == "remove") {
    avui::cli::recovery::remove_emergency_terminal_restore();
    ::raise(SIGSEGV); // default disposition: die by SIGSEGV, no extra bytes
  } else {
    std::fputs("unknown mode\n", stderr);
    return 3;
  }
  // Reaching this line means the handlers did not terminate the process.
  std::fputs("handler did not terminate the process\n", stderr);
  return 7;
}
