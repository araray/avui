// Test helper: put a directory into the "unsafe plugin root" state on every
// platform (AVUI-PLG discovery safety). POSIX: mode bits 0o777. Windows:
// the POSIX permission bits are ACL no-ops, so Everyone is granted write
// through an explicit DACL entry — exactly what the product check refuses.
#ifndef AVUI_TESTS_MAKE_UNSAFE_ROOT_HPP_INCLUDED
#define AVUI_TESTS_MAKE_UNSAFE_ROOT_HPP_INCLUDED

#include <filesystem>
#include <system_error>

#ifdef _WIN32
#include <aclapi.h>
#include <avui/portable/windows.hpp>
#include <sddl.h>
#endif

namespace avui_test {

inline void make_world_writable(const std::filesystem::path &path) {
#ifdef _WIN32
    PSID everyone = nullptr;
    ConvertStringSidToSidW(L"S-1-1-0", &everyone);
    EXPLICIT_ACCESSW entry{};
    entry.grfAccessPermissions = FILE_GENERIC_WRITE;
    entry.grfAccessMode = GRANT_ACCESS;
    entry.grfInheritance = SUB_CONTAINERS_AND_OBJECTS_INHERIT;
    entry.Trustee.TrusteeForm = TRUSTEE_IS_SID;
    entry.Trustee.TrusteeType = TRUSTEE_IS_WELL_KNOWN_GROUP;
    entry.Trustee.ptstrName = reinterpret_cast<LPWSTR>(everyone);
    PACL existing = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    const DWORD got = GetNamedSecurityInfoW(
        path.wstring().c_str(), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
        nullptr, nullptr, &existing, nullptr, &descriptor);
    if (got != ERROR_SUCCESS) {
        LocalFree(everyone);
        return;
    }
    PACL merged = nullptr;
    if (SetEntriesInAclW(1, &entry, existing, &merged) == ERROR_SUCCESS) {
        SetNamedSecurityInfoW(const_cast<LPWSTR>(path.wstring().c_str()),
                              SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                              nullptr, nullptr, merged, nullptr);
        LocalFree(merged);
    }
    LocalFree(descriptor);
    LocalFree(everyone);
#else
    std::error_code ignored;
    std::filesystem::permissions(
        path, std::filesystem::perms::owner_all |
                  std::filesystem::perms::group_write |
                  std::filesystem::perms::others_write,
        ignored);
#endif
}

} // namespace avui_test

#endif // AVUI_TESTS_MAKE_UNSAFE_ROOT_HPP_INCLUDED
