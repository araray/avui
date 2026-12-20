// Stock, inert projections shared by lists and table rows and cells.
#pragma once

#include <cmath>
#include <stdexcept>

#include <avui/widgets/list_view.hpp>

namespace avui::widgets::detail {

inline const nlohmann::json& item_value(const nlohmann::json& input) {
    if (input.is_object()) {
        if (input.contains("column") && input.contains("record") &&
            input.contains("value")) {
            return input.at("value");
        }
        for (const auto* field : {"label", "title", "name", "text", "value", "id"}) {
            if (input.contains(field)) {
                return input.at(field);
            }
        }
    }
    return input;
}

inline std::string item_label(const nlohmann::json& input) {
    const auto& value = item_value(input);
    return value.is_string() ? value.get<std::string>() : value.dump();
}

inline int percent_value(const nlohmann::json& input) {
    const auto& value = input.is_object() && input.contains("value")
                            ? input.at("value") : input;
    if (!value.is_number()) {
        throw std::invalid_argument("expected a numeric percentage");
    }
    const double n = value.get<double>();
    if (!std::isfinite(n) || n < 0 || n > 100) {
        throw std::invalid_argument("percentage outside 0 to 100");
    }
    return static_cast<int>(std::floor(n + 0.5));
}

inline const ItemRendererRegistry::Renderer* item_renderer(
    const ItemRendererRegistry* host, std::string_view name) {
    if (host) {
        if (const auto* found = host->lookup(name)) {
            return found;
        }
    }
    static const ItemRendererRegistry stock = [] {
        ItemRendererRegistry entries;
        entries.add("avui.label", item_label);
        entries.add("avui.badge", [](const nlohmann::json& item) {
            return "[ " + item_label(item) + " ]";
        });
        entries.add("avui.percent", [](const nlohmann::json& item) {
            return std::to_string(percent_value(item)) + "%";
        });
        entries.add("avui.bar", [](const nlohmann::json& item) {
            const int n = percent_value(item);
            const int fill = (n + 5) / 10;
            return std::string(fill, '#') + std::string(10 - fill, '.') +
                   " " + std::to_string(n) + "%";
        });
        return entries;
    }();
    return stock.lookup(name);
}

} // namespace avui::widgets::detail
