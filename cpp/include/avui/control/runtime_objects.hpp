// Live writer-owned control-object inspection and listing.
#pragma once

#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui {
class Application;
class WidgetTree;
} // namespace avui

namespace avui::control {

class ControlObjectResolverError : public std::invalid_argument {
public:
  using std::invalid_argument::invalid_argument;
};

struct InspectionReport {
  std::string object_class;
  std::string identifier;
  std::string summary;
  std::vector<std::string> child_addresses;

  void validate() const;
  nlohmann::json to_json() const;
};

class ControlObjectResolver {
public:
  virtual ~ControlObjectResolver() = default;

  // These methods are called only by the central runtime queue's writer.
  virtual std::optional<InspectionReport>
  inspect(std::string_view canonical_target) const = 0;
  virtual std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const = 0;
};

// Production resolver for the application, every registered View, and the
// selected View's live widget tree. Other object-class adapters can join the
// composite resolver without changing envelope or dispatcher semantics.
class RuntimeControlObjectResolver final : public ControlObjectResolver {
public:
  RuntimeControlObjectResolver(Application &application, WidgetTree &tree,
                               std::string selected_view_id);

  std::optional<InspectionReport>
  inspect(std::string_view canonical_target) const override;
  std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const override;

private:
  std::string view_address(std::string_view identifier) const;

  Application *application_ = nullptr;
  WidgetTree *tree_ = nullptr;
  std::string selected_view_id_;
  std::string app_address_;
  std::string selected_view_address_;
};

} // namespace avui::control
