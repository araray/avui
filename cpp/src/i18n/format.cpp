// Bounded, diagnosable message formatting — see format.hpp.
#include <avui/i18n/format.hpp>

#include <algorithm>
#include <cmath>
#include <utility>

#include <avui/text/utf8.hpp>

namespace avui::i18n {
namespace {

constexpr std::size_t kMinOutputBytes = 16;
constexpr std::size_t kMaxDetailBytes = 200;
constexpr std::string_view kOverflowMarker = "...";

std::string clip(std::string_view text, std::size_t maximum) {
  if (text.size() <= maximum) {
    return std::string(text);
  }
  return std::string(text.substr(0, maximum));
}

// Byte-bounded output: appends `piece` unless the bound would be exceeded,
// in which case the result is clipped on a code-point boundary and the ASCII
// overflow marker is appended (AVUI-I18N-004 keeps degradation ASCII-safe).
void append_bounded(std::string &out, std::string_view piece, bool &overflow,
                    std::size_t max_bytes) {
  if (overflow) {
    return;
  }
  if (out.size() + piece.size() > max_bytes) {
    overflow = true;
    return;
  }
  out.append(piece);
}

// Replaces every ill-formed subpart with U+FFFD, keeping well-formed runs
// (maximal-subpart resynchronization per Unicode 15.1.0, UAX #9).
std::string sanitize_utf8(std::string_view text) {
  if (text::is_valid_utf8(text)) {
    return std::string(text);
  }
  std::string out;
  out.reserve(text.size());
  std::size_t i = 0;
  while (i < text.size()) {
    const auto decoded = text::decode_one(text, i);
    if (decoded.status == text::DecodeStatus::Ok) {
      out.append(text.substr(i, decoded.length));
    } else {
      out += "\xEF\xBF\xBD";
    }
    i += decoded.length;
  }
  return out;
}

std::string strip_nul(std::string_view text, bool &invalid) {
  if (text.find('\0') == std::string_view::npos) {
    return std::string(text);
  }
  invalid = true;
  std::string out;
  out.reserve(text.size());
  for (const char c : text) {
    if (c != '\0') {
      out.push_back(c);
    }
  }
  return out;
}

void add_diagnostic(FormatResult &result, FormatDiagnostic::Kind kind,
                    std::string placeholder, std::string detail) {
  FormatDiagnostic diagnostic;
  diagnostic.kind = kind;
  diagnostic.placeholder = std::move(placeholder);
  diagnostic.detail = clip(detail, kMaxDetailBytes);
  result.diagnostics.push_back(std::move(diagnostic));
}

} // namespace

std::string_view format_diagnostic_kind_name(FormatDiagnostic::Kind kind) {
  switch (kind) {
  case FormatDiagnostic::Kind::missing_message:
    return "missing_message";
  case FormatDiagnostic::Kind::missing_category:
    return "missing_category";
  case FormatDiagnostic::Kind::missing_argument:
    return "missing_argument";
  case FormatDiagnostic::Kind::type_mismatch:
    return "type_mismatch";
  case FormatDiagnostic::Kind::invalid_argument:
    return "invalid_argument";
  case FormatDiagnostic::Kind::extra_argument:
    return "extra_argument";
  case FormatDiagnostic::Kind::overflow:
    return "overflow";
  }
  return "overflow";
}

Argument Argument::text(std::string value) {
  Argument argument;
  argument.type = Type::text;
  argument.text_value = std::move(value);
  return argument;
}

Argument Argument::number(double value) {
  Argument argument;
  argument.type = Type::number;
  argument.number_value = value;
  return argument;
}

Argument Argument::date(std::int64_t epoch_seconds) {
  Argument argument;
  argument.type = Type::date;
  argument.epoch_value = epoch_seconds;
  return argument;
}

Argument Argument::time(std::int64_t epoch_seconds) {
  Argument argument;
  argument.type = Type::time;
  argument.epoch_value = epoch_seconds;
  return argument;
}

Argument Argument::duration(double seconds) {
  Argument argument;
  argument.type = Type::duration;
  argument.number_value = seconds;
  return argument;
}

Formatter::Formatter(const CatalogChain &chain,
                     const LocalizationService &service, Locale locale,
                     FormatOptions options)
    : chain_(chain), service_(service), locale_(std::move(locale)),
      options_(options) {
  if (options_.max_output_bytes < kMinOutputBytes) {
    throw I18nError("max_output_bytes must be at least " +
                    std::to_string(kMinOutputBytes));
  }
}

FormatResult Formatter::format(std::string_view message_id,
                               const MessageArguments &args) const {
  return render(message_id, false, 0.0, args);
}

FormatResult Formatter::format_plural(std::string_view message_id, double count,
                                      const MessageArguments &args) const {
  return render(message_id, true, count, args);
}

FormatResult Formatter::render(std::string_view message_id, bool plural_request,
                               double count,
                               const MessageArguments &args) const {
  FormatResult result;
  bool overflow = false;

  const Message *message = chain_.find(message_id, /*origin_language=*/nullptr);
  if (message == nullptr) {
    append_bounded(result.text, "{" + std::string(message_id) + "}", overflow,
                   options_.max_output_bytes);
    add_diagnostic(result, FormatDiagnostic::Kind::missing_message, "",
                   "no catalog in the fallback chain has message \"" +
                       std::string(message_id) + "\"");
    return result;
  }

  std::string selected;
  bool sentinel = false;
  if (message->plural != plural_request) {
    add_diagnostic(result,
                   plural_request ? FormatDiagnostic::Kind::type_mismatch
                                  : FormatDiagnostic::Kind::missing_category,
                   "",
                   plural_request ? "message \"" + std::string(message_id) +
                                        "\" is not plural; use format()"
                                  : "message \"" + std::string(message_id) +
                                        "\" is plural; use format_plural()");
    sentinel = true;
  } else if (message->plural) {
    const PluralCategory category = service_.select_plural(count, locale_);
    const auto it =
        message->plural_forms.find(std::string(plural_category_name(category)));
    if (it != message->plural_forms.end()) {
      selected = it->second;
    } else {
      const auto other = message->plural_forms.find("other");
      if (other == message->plural_forms.end()) {
        append_bounded(result.text, "{" + std::string(message_id) + "}",
                       overflow, options_.max_output_bytes);
        add_diagnostic(
            result, FormatDiagnostic::Kind::missing_category, "",
            "plural message \"" + std::string(message_id) + "\" lacks form \"" +
                std::string(plural_category_name(category)) + "\" and 'other'");
        return result;
      }
      selected = other->second;
    }
  } else {
    selected = message->text;
  }

  std::vector<detail::TextSegment> segments;
  if (sentinel) {
    // Wrong entry kind: render the bounded sentinel instead of the message
    // body; argument diagnostics still apply below.
    append_bounded(result.text, "{" + std::string(message_id) + "}", overflow,
                   options_.max_output_bytes);
  }
  try {
    segments = detail::parse_segments(sentinel ? "" : selected);
    for (const detail::TextSegment &segment : segments) {
      if (segment.is_placeholder) {
        placeholder_type_from_name(segment.type_name);
      }
    }
  } catch (const I18nError &error) {
    // Catalogs are validated at load, so this is unreachable for loaded
    // catalogs; formatting stays total by degrading with a diagnostic.
    append_bounded(result.text, "{" + std::string(message_id) + "}", overflow,
                   options_.max_output_bytes);
    add_diagnostic(result, FormatDiagnostic::Kind::invalid_argument, "",
                   error.what());
    return result;
  }

  std::vector<std::string> referenced;
  for (const detail::TextSegment &segment : segments) {
    if (!segment.is_placeholder) {
      append_bounded(result.text, segment.content, overflow,
                     options_.max_output_bytes);
      continue;
    }
    const std::string &name = segment.content;
    const PlaceholderType placeholder_type =
        placeholder_type_from_name(segment.type_name);
    referenced.push_back(name);
    const auto argument = args.find(name);
    if (argument == args.end()) {
      append_bounded(result.text, "{" + name + "}", overflow,
                     options_.max_output_bytes);
      add_diagnostic(result, FormatDiagnostic::Kind::missing_argument, name,
                     "no argument supplied for placeholder \"" + name + "\"");
      continue;
    }
    bool invalid = false;
    std::string rendered;
    const Argument &value = argument->second;
    switch (placeholder_type) {
    case PlaceholderType::text:
      if (value.type != Argument::Type::text) {
        add_diagnostic(result, FormatDiagnostic::Kind::type_mismatch, name,
                       "placeholder \"" + name + "\" expects text");
      }
      if (!text::is_valid_utf8(value.text_value)) {
        invalid = true;
      }
      rendered = strip_nul(value.text_value, invalid);
      rendered = sanitize_utf8(rendered);
      break;
    case PlaceholderType::number:
      if (value.type != Argument::Type::number) {
        add_diagnostic(result, FormatDiagnostic::Kind::type_mismatch, name,
                       "placeholder \"" + name + "\" expects a number");
      }
      if (!std::isfinite(value.number_value)) {
        invalid = true;
      }
      rendered = service_.format_number(value.number_value, locale_);
      break;
    case PlaceholderType::date:
      if (value.type != Argument::Type::date) {
        add_diagnostic(result, FormatDiagnostic::Kind::type_mismatch, name,
                       "placeholder \"" + name + "\" expects a date");
      }
      rendered = service_.format_date(value.epoch_value, locale_);
      break;
    case PlaceholderType::time:
      if (value.type != Argument::Type::time) {
        add_diagnostic(result, FormatDiagnostic::Kind::type_mismatch, name,
                       "placeholder \"" + name + "\" expects a time");
      }
      rendered = service_.format_time(value.epoch_value, locale_);
      break;
    case PlaceholderType::duration:
      if (value.type != Argument::Type::duration) {
        add_diagnostic(result, FormatDiagnostic::Kind::type_mismatch, name,
                       "placeholder \"" + name + "\" expects a duration");
      }
      if (!std::isfinite(value.number_value) || value.number_value < 0) {
        invalid = true;
      }
      rendered = service_.format_duration(value.number_value, locale_);
      break;
    }
    if (invalid) {
      add_diagnostic(result, FormatDiagnostic::Kind::invalid_argument, name,
                     "argument \"" + name +
                         "\" is outside the closed value domain");
    }
    append_bounded(result.text, rendered, overflow, options_.max_output_bytes);
  }
  for (const auto &[name, value] : args) {
    (void)value;
    if (std::find(referenced.begin(), referenced.end(), name) ==
        referenced.end()) {
      add_diagnostic(result, FormatDiagnostic::Kind::extra_argument, name,
                     "argument \"" + name +
                         "\" is not referenced by the message");
    }
  }
  if (overflow) {
    const std::size_t keep = options_.max_output_bytes - kOverflowMarker.size();
    if (result.text.size() > keep) {
      std::size_t end = keep;
      while (end > 0 &&
             (static_cast<unsigned char>(result.text[end]) & 0xC0) == 0x80) {
        --end;
      }
      result.text.erase(end);
    }
    result.text += kOverflowMarker;
    add_diagnostic(result, FormatDiagnostic::Kind::overflow, "",
                   "formatted output exceeded the " +
                       std::to_string(options_.max_output_bytes) +
                       "-byte bound");
  }
  return result;
}

} // namespace avui::i18n
