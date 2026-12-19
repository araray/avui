// Stable CLI dispatch entry for the native executable (AVUI-CLI-001/002).
// The declarative runner is reached only through the explicitly installed
// hook; all other commands dispatch inertly on top of the canonical pipeline.
#include <avui/cli/recording_adapter.hpp>

#include "cli.hpp"

int avui_runner_entry(int argc, char **argv);

int main(int argc, char **argv) {
  avui::cli::install_runner_entry(&avui_runner_entry);
  avui::cli::recording::install_recording_runner(
      &avui::cli::recording::headless_recording_runner);
  return avui::cli::dispatch(argc, argv);
}
