// SemVer and framework-range evaluation. See semver.hpp for the contract.
#include <avui/plugins/semver.hpp>

#include <algorithm>
#include <charconv>
#include <string>
#include <vector>

namespace avui::plugins {
namespace {

bool ascii_digit(char item) { return item >= '0' && item <= '9'; }

bool ascii_alpha(char item) {
  return (item >= 'a' && item <= 'z') || (item >= 'A' && item <= 'Z');
}

bool starts_with(std::string_view value, std::string_view prefix) {
  return value.size() >= prefix.size() &&
         value.substr(0, prefix.size()) == prefix;
}

bool valid_identifier(std::string_view identifier) {
  if (identifier.empty()) {
    return false;
  }
  return std::all_of(identifier.begin(), identifier.end(), [](char item) {
    return ascii_digit(item) || ascii_alpha(item) || item == '-';
  });
}

bool leading_zero_number(std::string_view identifier) {
  return identifier.size() > 1 && ascii_digit(identifier.front()) &&
         std::all_of(identifier.begin(), identifier.end(), ascii_digit);
}

bool try_parse_uint(std::string_view text, std::uint64_t &out) {
  if (text.empty() || (text.size() > 1 && text.front() == '0')) {
    return false;
  }
  if (!std::all_of(text.begin(), text.end(), ascii_digit)) {
    return false;
  }
  const auto result =
      std::from_chars(text.data(), text.data() + text.size(), out);
  return result.ec == std::errc() && result.ptr == text.data() + text.size();
}

// The partial-version grammar of the range pattern: major[.minor[.patch]]
// with `*`/`x`/`X` wildcards and an optional prerelease on a full triple.
struct Partial {
  std::uint64_t major = 0;
  std::uint64_t minor = 0;
  std::uint64_t patch = 0;
  std::vector<std::string> prerelease;
  bool major_wild = false;
  bool minor_wild = false;
  bool patch_wild = false;
  std::size_t parts = 0; // number of specified components (wildcards count)
};

bool try_parse_partial(std::string_view text, Partial &out) {
  if (text.empty()) {
    return false;
  }
  std::string_view core = text;
  const std::size_t dash = core.find('-');
  if (dash != std::string_view::npos) {
    const std::string_view prerelease = core.substr(dash + 1);
    core = core.substr(0, dash);
    if (prerelease.empty()) {
      return false;
    }
    std::size_t offset = 0;
    while (offset <= prerelease.size()) {
      const std::size_t next = prerelease.find('.', offset);
      const std::string_view identifier = prerelease.substr(
          offset, next == std::string_view::npos ? std::string_view::npos
                                                 : next - offset);
      if (!valid_identifier(identifier) || leading_zero_number(identifier)) {
        return false;
      }
      out.prerelease.emplace_back(identifier);
      if (next == std::string_view::npos) {
        break;
      }
      offset = next + 1;
    }
  }
  std::size_t offset = 0;
  while (true) {
    const std::size_t next = core.find('.', offset);
    const std::string_view part = core.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    if (part.empty() || out.parts >= 3) {
      return false;
    }
    if (part == "*" || part == "x" || part == "X") {
      if (out.parts == 0) {
        out.major_wild = true;
      } else if (out.parts == 1) {
        out.minor_wild = true;
      } else {
        out.patch_wild = true;
      }
    } else {
      std::uint64_t number = 0;
      if (!try_parse_uint(part, number)) {
        return false;
      }
      if (out.parts == 0) {
        out.major = number;
      } else if (out.parts == 1) {
        out.minor = number;
      } else {
        out.patch = number;
      }
    }
    ++out.parts;
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 1;
  }
  if (!out.prerelease.empty() &&
      (out.major_wild || out.minor_wild || out.patch_wild || out.parts < 3)) {
    return false; // a prerelease requires a full concrete triple
  }
  return true;
}

int compare_prerelease(const std::vector<std::string> &left,
                       const std::vector<std::string> &right) {
  if (left.empty() != right.empty()) {
    // A release outranks a prerelease with the same triple.
    return left.empty() ? 1 : -1;
  }
  const std::size_t common = std::min(left.size(), right.size());
  for (std::size_t index = 0; index < common; ++index) {
    if (left[index] == right[index]) {
      continue;
    }
    const bool left_number =
        std::all_of(left[index].begin(), left[index].end(), ascii_digit);
    const bool right_number =
        std::all_of(right[index].begin(), right[index].end(), ascii_digit);
    if (left_number != right_number) {
      return left_number ? -1 : 1;
    }
    if (left_number) {
      std::uint64_t left_value = 0;
      std::uint64_t right_value = 0;
      (void)try_parse_uint(left[index], left_value);
      (void)try_parse_uint(right[index], right_value);
      return left_value < right_value ? -1 : 1;
    }
    return left[index] < right[index] ? -1 : 1;
  }
  if (left.size() == right.size()) {
    return 0;
  }
  return left.size() < right.size() ? -1 : 1;
}

int compare_full(const Semver &left, const Semver &right) {
  if (left.major != right.major) {
    return left.major < right.major ? -1 : 1;
  }
  if (left.minor != right.minor) {
    return left.minor < right.minor ? -1 : 1;
  }
  if (left.patch != right.patch) {
    return left.patch < right.patch ? -1 : 1;
  }
  return compare_prerelease(left.prerelease, right.prerelease);
}

// One comparator expanded into primitive ordered comparisons; a version
// satisfies the comparator when it satisfies every primitive. `any` marks
// the wildcard-only match-everything comparator.
struct Primitive {
  enum class Op { Eq, Lt, Lte, Gt, Gte } op = Primitive::Op::Eq;
  Semver bound;
  bool bound_has_prerelease = false;
};

struct Comparator {
  bool any = false;
  std::vector<Primitive> primitives;
};

Semver zero_filled(const Partial &partial) {
  Semver bound;
  bound.major = partial.major;
  bound.minor = partial.minor;
  bound.patch = partial.patch;
  bound.prerelease = partial.prerelease;
  return bound;
}

Semver upper_of(const std::uint64_t major, const std::uint64_t minor,
                const std::uint64_t patch) {
  Semver bound;
  bound.major = major;
  bound.minor = minor;
  bound.patch = patch;
  return bound;
}

void push_primitive(Comparator &comparator, Primitive::Op op, Semver bound,
                    bool bound_has_prerelease) {
  Primitive primitive;
  primitive.op = op;
  primitive.bound = std::move(bound);
  primitive.bound_has_prerelease = bound_has_prerelease;
  comparator.primitives.push_back(std::move(primitive));
}

// Expands one comparator token (operator + partial) into primitives.
bool expand_comparator(std::string_view token, Comparator &out) {
  std::size_t offset = 0;
  enum class Kind {
    Bare,
    Caret,
    Tilde,
    Lt,
    Lte,
    Gt,
    Gte,
    Eq
  } kind = Kind::Bare;
  if (offset < token.size()) {
    if (token[offset] == '^') {
      kind = Kind::Caret;
      ++offset;
    } else if (token[offset] == '~') {
      kind = Kind::Tilde;
      ++offset;
    } else if (starts_with(token, ">=")) {
      kind = Kind::Gte;
      offset += 2;
    } else if (starts_with(token, "<=")) {
      kind = Kind::Lte;
      offset += 2;
    } else if (starts_with(token, "==")) {
      kind = Kind::Eq;
      offset += 2;
    } else if (token[offset] == '>') {
      kind = Kind::Gt;
      ++offset;
    } else if (token[offset] == '<') {
      kind = Kind::Lt;
      ++offset;
    } else if (token[offset] == '=') {
      kind = Kind::Eq;
      ++offset;
    }
  }
  Partial partial;
  if (!try_parse_partial(token.substr(offset), partial)) {
    return false;
  }
  if (partial.major_wild) {
    out.any = true; // `*` / `x` alone matches every version
    return true;
  }
  switch (kind) {
  case Kind::Bare:
  case Kind::Eq: {
    if (partial.minor_wild) {
      push_primitive(out, Primitive::Op::Gte, zero_filled(partial), false);
      push_primitive(out, Primitive::Op::Lt, upper_of(partial.major + 1, 0, 0),
                     false);
      return true;
    }
    if (partial.patch_wild || partial.parts < 3) {
      push_primitive(out, Primitive::Op::Gte, zero_filled(partial), false);
      push_primitive(out, Primitive::Op::Lt,
                     upper_of(partial.major, partial.minor + 1, 0), false);
      return true;
    }
    push_primitive(out, Primitive::Op::Eq, zero_filled(partial),
                   !partial.prerelease.empty());
    return true;
  }
  case Kind::Caret: {
    push_primitive(out, Primitive::Op::Gte, zero_filled(partial), false);
    Semver upper;
    if (partial.parts == 1) {
      upper = upper_of(partial.major + 1, 0, 0);
    } else if (partial.major > 0) {
      upper = upper_of(partial.major + 1, 0, 0);
    } else if (partial.parts == 2 || partial.minor_wild) {
      upper = upper_of(0, partial.minor + 1, 0);
    } else if (partial.minor > 0) {
      upper = upper_of(0, partial.minor + 1, 0);
    } else {
      upper = upper_of(0, 0, partial.patch + 1);
    }
    push_primitive(out, Primitive::Op::Lt, std::move(upper), false);
    return true;
  }
  case Kind::Tilde: {
    push_primitive(out, Primitive::Op::Gte, zero_filled(partial), false);
    Semver upper;
    if (partial.parts == 1) {
      upper = upper_of(partial.major + 1, 0, 0);
    } else {
      upper = upper_of(partial.major, partial.minor + 1, 0);
    }
    push_primitive(out, Primitive::Op::Lt, std::move(upper), false);
    return true;
  }
  case Kind::Gt:
    push_primitive(out, Primitive::Op::Gt, zero_filled(partial),
                   !partial.prerelease.empty());
    return true;
  case Kind::Gte:
    push_primitive(out, Primitive::Op::Gte, zero_filled(partial),
                   !partial.prerelease.empty());
    return true;
  case Kind::Lt:
    push_primitive(out, Primitive::Op::Lt, zero_filled(partial),
                   !partial.prerelease.empty());
    return true;
  case Kind::Lte:
    push_primitive(out, Primitive::Op::Lte, zero_filled(partial),
                   !partial.prerelease.empty());
    return true;
  }
  return false;
}

bool primitive_satisfied(const Semver &version, const Primitive &primitive) {
  // Documented simplification: a prerelease version only satisfies a
  // comparator that itself carries a prerelease bound.
  if (!version.prerelease.empty() && primitive.bound.prerelease.empty()) {
    return false;
  }
  const int order = compare_full(version, primitive.bound);
  switch (primitive.op) {
  case Primitive::Op::Eq:
    return order == 0;
  case Primitive::Op::Lt:
    return order < 0;
  case Primitive::Op::Lte:
    return order <= 0;
  case Primitive::Op::Gt:
    return order > 0;
  case Primitive::Op::Gte:
    return order >= 0;
  }
  return false;
}

bool try_parse_range(std::string_view range,
                     std::vector<std::vector<Comparator>> &alternatives) {
  if (range.empty()) {
    return false;
  }
  std::size_t offset = 0;
  while (offset <= range.size()) {
    const std::size_t next = range.find("||", offset);
    const std::string_view branch = range.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    const std::size_t first = branch.find_first_not_of(" \t\r\n");
    if (first == std::string_view::npos) {
      return false; // empty alternative
    }
    const std::size_t last = branch.find_last_not_of(" \t\r\n");
    const std::string_view trimmed = branch.substr(first, last - first + 1);
    std::vector<Comparator> comparators;
    std::size_t cursor = 0;
    while (cursor < trimmed.size()) {
      while (cursor < trimmed.size() &&
             (trimmed[cursor] == ' ' || trimmed[cursor] == '\t' ||
              trimmed[cursor] == '\r' || trimmed[cursor] == '\n')) {
        ++cursor;
      }
      if (cursor >= trimmed.size()) {
        break;
      }
      const std::size_t end = trimmed.find_first_of(" \t\r\n", cursor);
      const std::string_view token = trimmed.substr(
          cursor, end == std::string_view::npos ? std::string_view::npos
                                                : end - cursor);
      Comparator comparator;
      if (!expand_comparator(token, comparator)) {
        return false;
      }
      comparators.push_back(std::move(comparator));
      cursor = end == std::string_view::npos ? trimmed.size() : end;
    }
    if (comparators.empty()) {
      return false;
    }
    alternatives.push_back(std::move(comparators));
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 2;
  }
  return !alternatives.empty();
}

} // namespace

bool try_parse_semver(std::string_view value, Semver &out) {
  out = Semver{};
  const std::size_t plus = value.find('+');
  if (plus != std::string_view::npos) {
    const std::string_view build = value.substr(plus + 1);
    if (build.empty()) {
      return false;
    }
    std::size_t offset = 0;
    while (offset <= build.size()) {
      const std::size_t next = build.find('.', offset);
      const std::string_view identifier = build.substr(
          offset, next == std::string_view::npos ? std::string_view::npos
                                                 : next - offset);
      if (!valid_identifier(identifier)) {
        return false;
      }
      if (next == std::string_view::npos) {
        break;
      }
      offset = next + 1;
    }
    value = value.substr(0, plus);
  }
  const std::size_t dash = value.find('-');
  std::string_view core = value;
  if (dash != std::string_view::npos) {
    const std::string_view prerelease = value.substr(dash + 1);
    core = value.substr(0, dash);
    if (prerelease.empty()) {
      return false;
    }
    std::size_t offset = 0;
    while (offset <= prerelease.size()) {
      const std::size_t next = prerelease.find('.', offset);
      const std::string_view identifier = prerelease.substr(
          offset, next == std::string_view::npos ? std::string_view::npos
                                                 : next - offset);
      if (!valid_identifier(identifier) || leading_zero_number(identifier)) {
        return false;
      }
      out.prerelease.emplace_back(identifier);
      if (next == std::string_view::npos) {
        break;
      }
      offset = next + 1;
    }
  }
  std::uint64_t parts[3] = {0, 0, 0};
  std::size_t count = 0;
  std::size_t offset = 0;
  while (true) {
    const std::size_t next = core.find('.', offset);
    const std::string_view part = core.substr(
        offset, next == std::string_view::npos ? std::string_view::npos
                                               : next - offset);
    if (part.empty() || count >= 3 || !try_parse_uint(part, parts[count])) {
      return false;
    }
    ++count;
    if (next == std::string_view::npos) {
      break;
    }
    offset = next + 1;
  }
  if (count != 3) {
    return false;
  }
  out.major = parts[0];
  out.minor = parts[1];
  out.patch = parts[2];
  return true;
}

int compare_semver(const Semver &left, const Semver &right) {
  return compare_full(left, right);
}

bool framework_range_valid(std::string_view range) {
  std::vector<std::vector<Comparator>> alternatives;
  return try_parse_range(range, alternatives);
}

bool framework_version_satisfies(std::string_view version,
                                 std::string_view range) {
  Semver parsed;
  if (!try_parse_semver(version, parsed)) {
    return false;
  }
  std::vector<std::vector<Comparator>> alternatives;
  if (!try_parse_range(range, alternatives)) {
    return false;
  }
  for (const std::vector<Comparator> &branch : alternatives) {
    bool satisfied = true;
    for (const Comparator &comparator : branch) {
      if (comparator.any) {
        continue;
      }
      for (const Primitive &primitive : comparator.primitives) {
        if (!primitive_satisfied(parsed, primitive)) {
          satisfied = false;
          break;
        }
      }
      if (!satisfied) {
        break;
      }
    }
    if (satisfied) {
      return true;
    }
  }
  return false;
}

} // namespace avui::plugins
