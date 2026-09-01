#include <avui/config/schema.hpp>
#include <avui/core/geometry.hpp>

int main() {
  const avui::Size size{80, 24};
  return size.width == 80 && !avui::config::app_schema_json().empty() ? 0 : 1;
}
