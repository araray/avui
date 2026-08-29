// Load an in-memory declarative app and run it through the library host.
#include <iostream>
#include <stdexcept>
#include <string_view>

#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/runtime/scheduler.hpp>

int main() {
    constexpr std::string_view source = R"yaml(
schema: avui.app/v1
application: {name: Embedded Example, id: com.example.embedded, profile: core}
providers: {message: {type: static, value: "Hello from an embedded declarative host"}}
bindings:
  - {id: message-text, source: provider:message, target: widget:message.text}
views:
  main:
    children:
      - type: frame
        id: root
        title: Embedded AVUI
        padding: 1
        children:
          - {type: label, id: message, text: Loading}
)yaml";

    avui::config::SourceResult parsed =
        avui::config::parse_app_source(source, "embedded-example.yaml");
    if (!parsed.document.has_value()) {
        std::cerr << "source parsing failed\n";
        return 1;
    }
    avui::config::ConstructionResult built =
        avui::config::build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        std::cerr << "construction planning failed\n";
        return 1;
    }

    avui::VirtualClock clock;
    avui::backend::HeadlessBackend backend(
        avui::backend::HeadlessBackend::Config{{60, 8}, "example", 8});
    avui::config::DeclarativeRuntimeHost host(
        std::move(*built.plan), backend, clock);
    host.start();
    (void)host.run_cycle();
    std::cout << backend.plain_text() << '\n';
    if (host.request_shutdown("example complete") ==
        avui::PostResult::Rejected) {
        throw std::runtime_error("shutdown request was rejected");
    }
    (void)host.run_cycle();
    return 0;
}
