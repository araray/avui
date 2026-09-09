// Shared in-process control stack for avui-host tests: a real Application,
// widget tree, resolver, dispatcher, sessions, approvals, and audit — the
// same wiring the dispatcher conformance fixture uses.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <utility>

#include <avui/commands/commands.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::host::test {

inline control::AuditLogOptions host_audit_options() {
  control::AuditLogOptions options;
  options.timestamp_factory = [] { return "2026-09-08T00:00:00.000Z"; };
  return options;
}

struct HostControlStack {
  VirtualClock clock;
  Application application{"demo", clock};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter{[this] { return ++event_sequence; }, clock, "host-test"};
  commands::CommandRegistry commands{emitter};
  focus::FocusManager focus{emitter};
  events::Router router{emitter, commands};
  control::AuditLog audit{host_audit_options()};
  control::ApprovalRegistry approvals{
      "avui://app/demo", application.scheduler(), emitter, {}, {}, &audit};
  control::SessionRegistry sessions{"avui://app/demo",
                                    application.scheduler(),
                                    emitter,
                                    {},
                                    &approvals,
                                    {},
                                    control::kMaximumControlSessions,
                                    &audit};
  std::unique_ptr<WidgetTree> tree;
  std::shared_ptr<control::RuntimeControlObjectResolver> resolver;
  std::unique_ptr<control::ControlDispatcher> dispatcher;

  HostControlStack() {
    application.views().add("main");
    WidgetTree::Config config;
    config.queue = &application.queue();
    config.focus = &focus;
    config.router = &router;
    config.address_prefix = "avui://app/demo/view/main/widget/";
    tree = std::make_unique<WidgetTree>(config);
    WidgetConfig root_config;
    root_config.id = "root";
    root_config.type_name = "Stack";
    auto root = std::make_unique<Widget>(std::move(root_config));
    root->set_focusable(true);
    tree->mount_root(std::move(root));
    router.set_focus_manager(&focus);
    application.queue().drain(4096);
    control::RuntimeControlObjectSources sources;
    sources.commands = &commands;
    sources.approvals = &approvals;
    sources.sessions = &sessions;
    resolver = std::make_shared<control::RuntimeControlObjectResolver>(
        application, *tree, "main", sources);
    dispatcher = std::make_unique<control::ControlDispatcher>(
        application.queue(), application.scheduler(), resolver, &sessions,
        &approvals, &audit);
  }

  ~HostControlStack() {
    dispatcher->close();
    sessions.close();
    approvals.close();
    audit.close();
    tree.reset();
    application.queue().drain(4096);
  }

  HostControlStack(const HostControlStack &) = delete;
  HostControlStack &operator=(const HostControlStack &) = delete;

  void pump(std::size_t budget = 4096) {
    application.scheduler().run_due();
    application.queue().drain(budget);
  }
};

} // namespace avui::host::test
