// AHP protocol version model: strict SemVer parsing and the initialize-time
// negotiation of AHP 0.8.0 (AVUI-AHP-008). AHP is pre-1.0 and tracked with
// SemVer negotiation: each side declares a supported range and the session
// proceeds at the highest mutually supported version; an empty intersection
// fails negotiation.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::ahp {

class AhpError : public Error {
public:
  explicit AhpError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

// The pinned AHP baseline of the ratified contract (file 10, §11).
inline constexpr std::string_view kAhpProtocolVersion = "0.8.0";

struct SemanticVersion {
  std::uint32_t major = 0;
  std::uint32_t minor = 0;
  std::uint32_t patch = 0;

  friend bool operator==(const SemanticVersion &a, const SemanticVersion &b) {
    return a.major == b.major && a.minor == b.minor && a.patch == b.patch;
  }
  friend bool operator!=(const SemanticVersion &a, const SemanticVersion &b) {
    return !(a == b);
  }
  friend bool operator<(const SemanticVersion &a, const SemanticVersion &b) {
    if (a.major != b.major)
      return a.major < b.major;
    if (a.minor != b.minor)
      return a.minor < b.minor;
    return a.patch < b.patch;
  }
  friend bool operator<=(const SemanticVersion &a, const SemanticVersion &b) {
    return !(b < a);
  }
  friend bool operator>(const SemanticVersion &a, const SemanticVersion &b) {
    return b < a;
  }
  friend bool operator>=(const SemanticVersion &a, const SemanticVersion &b) {
    return !(a < b);
  }

  std::string to_string() const;
  nlohmann::json to_json() const { return to_string(); }

  // Strict "MAJOR.MINOR.PATCH" numeric form; components are decimal without
  // leading zeroes and individually bounded. Rejects malformed or oversized
  // input instead of partially parsing it.
  static std::optional<SemanticVersion> parse(std::string_view text);
};

// Inclusive supported-version range declared at initialize.
struct VersionRange {
  SemanticVersion minimum;
  SemanticVersion maximum;

  bool contains(const SemanticVersion &version) const noexcept {
    return minimum <= version && version <= maximum;
  }
  void validate() const;
  nlohmann::json to_json() const;
  static VersionRange parse(std::string_view minimum, std::string_view maximum);
  static VersionRange pinned(SemanticVersion version) {
    return {version, version};
  }
};

// Highest mutually supported version, or nullopt when the intersection is
// empty (negotiation failure: NEGOTIATING → DISCONNECTED).
std::optional<SemanticVersion> negotiate_version(const VersionRange &client,
                                                 const VersionRange &host);

} // namespace avui::ahp
