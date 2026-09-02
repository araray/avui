// Exact-version native module fixture for AVUI-AGT-022.
#include <avui/config/repl_adapter_plugins.hpp>

#ifdef _WIN32
#define AVUI_TEST_PLUGIN_EXPORT __declspec(dllexport)
#else
#define AVUI_TEST_PLUGIN_EXPORT __attribute__((visibility("default")))
#endif

extern "C" AVUI_TEST_PLUGIN_EXPORT void avui_repl_adapter_plugin_v1(
    avui::config::ReplAdapterPluginRegistrar &registrar) {
  using namespace avui::config;
  registrar.add("example.line", [](const nlohmann::json &) {
    return ReplAdapterValue{ReplLineEditingBridge{
        [](avui::widgets::AgentComposer &) { return true; }}};
  });
  registrar.add("example.complete", [](const nlohmann::json &) {
    return ReplAdapterValue{
        ReplCompletionAdapter{[](const avui::widgets::AgentCompletionRequest &,
                                 avui::widgets::AgentCompletionRegistry::Sink) {
          return avui::widgets::AgentCompletionRegistry::Cancel{[] {}};
        }}};
  });
  registrar.add("example.history", [](const nlohmann::json &config) {
    const std::string entry =
        config.value("entry", std::string("from-native-module"));
    return ReplAdapterValue{ReplHistoryImportAdapter{
        [entry] { return std::vector<std::string>{entry}; }}};
  });
  registrar.add("example.events", [](const nlohmann::json &) {
    return ReplAdapterValue{
        ReplEventStreamAdapter{[](const nlohmann::json &) {}}};
  });
}
