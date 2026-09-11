#include <string>

#include <avui/i18n/format.hpp>

// forbidden: two translated fragments concatenated into one sentence
std::string greeting = translate("app.greeting") + translate("app.punctuation");

// forbidden: translated fragment glued to a string literal
std::string farewell = "Goodbye, " + translate("app.username") + "!";
