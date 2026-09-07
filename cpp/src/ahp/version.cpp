#include <avui/ahp/version.hpp>

#include <array>

namespace avui::ahp {
namespace {

constexpr std::size_t kMaxVersionChars = 32;
constexpr std::uint32_t kMaxComponent = 9999;

std::optional<std::uint32_t> parse_component(std::string_view text) {
  if (text.empty() || text.size() > 4) {
    return std::nullopt;
  }
  if (text.size() > 1 && text.front() == '0') {
    return std::nullopt; // no leading zeroes
  }
  std::uint32_t value = 0;
  for (const char c : text) {
    if (c < '0' || c > '9') {
      return std::nullopt;
    }
    value = value * 10 + static_cast<std::uint32_t>(c - '0');
  }
  if (value > kMaxComponent) {
    return std::nullopt;
  }
  return value;
}

} // namespace

std::string SemanticVersion::to_string() const {
  return std::to_string(major) + "." + std::to_string(minor) + "." +
         std::to_string(patch);
}

std::optional<SemanticVersion> SemanticVersion::parse(std::string_view text) {
  if (text.empty() || text.size() > kMaxVersionChars) {
    return std::nullopt;
  }
  std::array<std::string_view, 3> parts{};
  std::size_t index = 0;
  std::size_t start = 0;
  for (std::size_t i = 0; i <= text.size(); ++i) {
    if (i == text.size() || text[i] == '.') {
      if (index >= 3) {
        return std::nullopt;
      }
      parts[index++] = text.substr(start, i - start);
      start = i + 1;
    }
  }
  if (index != 3) {
    return std::nullopt;
  }
  const auto major = parse_component(parts[0]);
  const auto minor = parse_component(parts[1]);
  const auto patch = parse_component(parts[2]);
  if (!major || !minor || !patch) {
    return std::nullopt;
  }
  return SemanticVersion{*major, *minor, *patch};
}

void VersionRange::validate() const {
  if (maximum < minimum) {
    throw AhpError("version range maximum is below the minimum");
  }
}

nlohmann::json VersionRange::to_json() const {
  return {{"minimum", minimum.to_string()}, {"maximum", maximum.to_string()}};
}

VersionRange VersionRange::parse(std::string_view minimum,
                                 std::string_view maximum) {
  const auto min = SemanticVersion::parse(minimum);
  const auto max = SemanticVersion::parse(maximum);
  if (!min || !max) {
    throw AhpError("version range endpoints must be strict SemVer");
  }
  VersionRange range{*min, *max};
  range.validate();
  return range;
}

std::optional<SemanticVersion> negotiate_version(const VersionRange &client,
                                                 const VersionRange &host) {
  const SemanticVersion highest =
      client.maximum < host.maximum ? client.maximum : host.maximum;
  if (client.contains(highest) && host.contains(highest)) {
    return highest;
  }
  return std::nullopt;
}

} // namespace avui::ahp
