// Cross-platform process-environment shims for the native test suite
// (2026-09-30 MSVC bring-up). Tests use set_environment /
// unset_environment / current_process_id instead of the POSIX spellings so
// the suite compiles unchanged on Windows (_putenv_s / _getpid).
#ifndef AVUI_TESTS_PORTABLE_ENV_HPP_INCLUDED
#define AVUI_TESTS_PORTABLE_ENV_HPP_INCLUDED

#include <string>

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

namespace avui_test {

inline void set_environment(const std::string &name,
                            const std::string &value) {
#ifdef _WIN32
  ::_putenv_s(name.c_str(), value.c_str());
#else
  ::setenv(name.c_str(), value.c_str(), 1);
#endif
}

inline void unset_environment(const std::string &name) {
#ifdef _WIN32
  ::_putenv_s(name.c_str(), "");
#else
  ::unsetenv(name.c_str());
#endif
}

inline int current_process_id() {
#ifdef _WIN32
  return ::_getpid();
#else
  return static_cast<int>(::getpid());
#endif
}

} // namespace avui_test

#endif // AVUI_TESTS_PORTABLE_ENV_HPP_INCLUDED
