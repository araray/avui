#include <avui/control/runtime_objects.hpp>

#include <algorithm>
#include <set>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/runtime/application.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::control {
namespace {

[[noreturn]] void fail(const std::string &message) {
  throw ControlObjectResolverError("avui::control::resolver: " + message);
}

bool known_class(std::string_view value) {
  static const std::set<std::string> classes = {
      "app",      "session",  "view",     "overlay",    "widget",
      "provider", "model",    "binding",  "command",    "selection",
      "tag",      "snapshot", "approval", "diagnostic", "semantree"};
  return classes.count(std::string(value)) != 0;
}

void require_text(std::string_view value, std::size_t maximum,
                  std::string_view field) {
  if (value.empty() || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded non-empty text");
  }
}

} // namespace

void InspectionReport::validate() const {
  if (!known_class(object_class)) {
    fail("inspection class is unknown");
  }
  require_text(identifier, 256, "inspection id");
  require_text(summary, 1024, "inspection summary");
  if (child_addresses.size() > 10'000) {
    fail("inspection child addresses exceed their bound");
  }
  std::set<std::string> unique;
  for (const std::string &address : child_addresses) {
    try {
      if (text::decode_to_utf32(address).size() > 4096 ||
          canonicalize(address) != address || !unique.insert(address).second) {
        fail("inspection child addresses must be canonical and unique");
      }
    } catch (const AddressError &) {
      fail("inspection child address is invalid");
    }
  }
}

nlohmann::json InspectionReport::to_json() const {
  validate();
  return {{"class", object_class},
          {"id", identifier},
          {"summary", summary},
          {"childAddresses", child_addresses}};
}

RuntimeControlObjectResolver::RuntimeControlObjectResolver(
    Application &application, WidgetTree &tree, std::string selected_view_id)
    : application_(&application), tree_(&tree),
      selected_view_id_(std::move(selected_view_id)),
      app_address_("avui://app/" + encode_segment(application.app_id())) {
  require_text(application.app_id(), 256, "application id");
  require_text(selected_view_id_, 256, "selected view id");
  if (!application_->views().contains(selected_view_id_)) {
    fail("selected view is not registered");
  }
  selected_view_address_ = view_address(selected_view_id_);
  if (tree_->address_prefix() != selected_view_address_ + "/widget/") {
    fail("widget tree address scope does not match the selected view");
  }
}

std::string
RuntimeControlObjectResolver::view_address(std::string_view identifier) const {
  return app_address_ + "/view/" + encode_segment(identifier);
}

std::optional<InspectionReport>
RuntimeControlObjectResolver::inspect(std::string_view canonical_target) const {
  Address address;
  try {
    if (canonicalize(canonical_target) != canonical_target) {
      fail("resolver target must be canonical");
    }
    address = parse(canonical_target);
  } catch (const AddressError &) {
    fail("resolver target is invalid");
  }
  if (address.app != application_->app_id()) {
    return std::nullopt;
  }
  if (address.chain.empty()) {
    std::vector<std::string> children;
    for (const std::string &identifier : application_->views().ids()) {
      children.push_back(view_address(identifier));
    }
    return InspectionReport{"app", application_->app_id(),
                            "application " + application_->app_id() + " [" +
                                std::string(to_string(application_->state())) +
                                "]",
                            std::move(children)};
  }
  if (address.chain.size() == 1 && address.chain[0].first == "view") {
    const std::string &identifier = address.chain[0].second;
    if (!application_->views().contains(identifier)) {
      return std::nullopt;
    }
    std::vector<std::string> children;
    if (identifier == selected_view_id_) {
      for (const auto &root : tree_->roots()) {
        children.push_back(root->address());
      }
    }
    return InspectionReport{
        "view", identifier,
        "view " + identifier + " [" +
            std::string(to_string(application_->views().state(identifier))) +
            "; " +
            std::string(
                to_string(application_->views().availability(identifier))) +
            "]",
        std::move(children)};
  }
  if (address.chain.size() == 2 &&
      address.chain[0] ==
          std::make_pair(std::string("view"), selected_view_id_) &&
      address.chain[1].first == "widget") {
    const std::string &identifier = address.chain[1].second;
    Widget *widget = tree_->find(identifier);
    if (widget == nullptr || widget->address() != canonical_target) {
      return std::nullopt;
    }
    std::vector<std::string> children;
    children.reserve(widget->child_count());
    for (std::size_t index = 0; index < widget->child_count(); ++index) {
      Widget *child = widget->child_widget(index);
      if (child != nullptr) {
        children.push_back(child->address());
      }
    }
    return InspectionReport{
        "widget", identifier,
        std::string(widget->type_name()) + " widget " + identifier + " [" +
            std::string(to_string(widget->lifecycle())) + "]",
        std::move(children)};
  }
  return std::nullopt;
}

std::optional<std::vector<std::string>>
RuntimeControlObjectResolver::list(std::string_view canonical_scope) const {
  const auto report = inspect(canonical_scope);
  if (!report) {
    return std::nullopt;
  }
  if (report->object_class == "app") {
    std::vector<std::string> addresses;
    for (const std::string &identifier : application_->views().ids()) {
      addresses.push_back(view_address(identifier));
    }
    return addresses;
  }
  if (report->object_class == "view" &&
      report->identifier == selected_view_id_) {
    std::vector<std::string> addresses;
    for (const Widget *widget : tree_->preorder()) {
      addresses.push_back(widget->address());
    }
    return addresses;
  }
  static const std::set<std::string> empty_list_classes = {
      "view",    "overlay", "provider",  "model",
      "command", "tag",     "selection", "snapshot"};
  if (empty_list_classes.count(report->object_class) != 0) {
    return std::vector<std::string>{};
  }
  return std::nullopt;
}

} // namespace avui::control
