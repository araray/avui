// Live declarative command aliases and application keymaps — stage-10 plan
// to an inert command-routing graph (AVUI-CFG-009/011/027/028,
// AVUI-CMD-001…004).
#pragma once

#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/commands/keymap.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/tags/predicate.hpp>

namespace avui::config {

class CommandConstructionError : public Error {
  public:
    CommandConstructionError(std::string command_id,
                             std::string object_path, std::string detail);

    const std::string& command_id() const noexcept { return command_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string command_id_;
    std::string object_path_;
};

struct RuntimeCommandServices {
    commands::CommandRegistry* commands = nullptr;
    commands::Keymap* keymap = nullptr;
    // Required only when a declaration uses the conventional fixed
    // `args.widget` target selector shown by file 07's worked example.
    RuntimeWidgetForest* widgets = nullptr;
    const tags::TypeRegistry* tag_types = nullptr;
    std::function<void(std::string)> diagnostic_sink;
};

class RuntimeCommandGraph {
  public:
    ~RuntimeCommandGraph();
    RuntimeCommandGraph(const RuntimeCommandGraph&) = delete;
    RuntimeCommandGraph& operator=(const RuntimeCommandGraph&) = delete;

    const std::vector<std::string>& command_order() const noexcept {
        return command_order_;
    }
    const std::vector<std::uint64_t>& keymap_bindings() const noexcept {
        return keymap_bindings_;
    }

  private:
    friend std::unique_ptr<RuntimeCommandGraph> instantiate_command_graph(
        const ConstructionPlan&, RuntimeCommandServices);

    explicit RuntimeCommandGraph(RuntimeCommandServices services)
        : services_(std::move(services)) {}

    RuntimeCommandServices services_;
    std::vector<std::string> command_order_;
    std::vector<std::string> registered_aliases_;
    std::vector<std::uint64_t> keymap_bindings_;
};

// Registers data-only aliases and key bindings. It executes no command and
// performs no input/terminal work. Semantic target commands must already be
// registered (normally after the selected widget forest has mounted). Every
// non-null service, especially the optional widget forest used by live target
// resolvers, must outlive the returned graph.
std::unique_ptr<RuntimeCommandGraph> instantiate_command_graph(
    const ConstructionPlan& plan, RuntimeCommandServices services);

} // namespace avui::config
