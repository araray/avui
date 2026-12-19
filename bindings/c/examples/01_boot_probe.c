/* avui_c embedding example 01 of 05: boot probe (AVUI-ABI-001…009).
 *
 * Probes the boot path a binding touches first: the packed ABI version and
 * header/library compatibility, runtime creation with an explicit
 * application id, the owned app-id round trip (extra NUL terminator,
 * byte equality over the length), the fresh runtime's empty-queue drain,
 * and parent-first destruction — the live app handle is verified to
 * detach before the destroy line is claimed. */
#include <stdio.h>
#include <string.h>

#include <avui/c/avui_c.h>

static int failures = 0;

#define CHECK(cond)                                              \
    do {                                                         \
        if (!(cond)) {                                           \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__,        \
                    __LINE__, #cond);                            \
            ++failures;                                          \
        }                                                        \
    } while (0)

int main(void)
{
    static const char app_id[] = "avui-examples/boot-probe";
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    avui_error_t err = AVUI_ERROR_INIT;
    avui_runtime_h rt = NULL;
    avui_app_h app = NULL;
    char* id = NULL;
    size_t id_len = 0;
    uint32_t drained = 0;
    const uint32_t packed = avui_abi_version();

    puts("avui boot probe");

    CHECK(packed == AVUI_C_ABI_VERSION);
    CHECK(packed == 65536u);
    CHECK((packed >> 16) == AVUI_C_ABI_MAJOR);
    CHECK((packed & 0xFFFFu) == AVUI_C_ABI_MINOR);
    printf("abi ok packed=%u major=%u minor=%u\n",
           packed, packed >> 16, packed & 0xFFFFu);

    /* The loaded library reports the same major/minor as the headers this
     * consumer compiled against, so the two are binary-compatible. */
    printf("compatibility ok runtime=%u.%u\n",
           packed >> 16, packed & 0xFFFFu);

    opts.app_id = app_id;
    opts.app_id_len = sizeof(app_id) - 1;
    CHECK(avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK);
    CHECK(rt != NULL);
    puts("runtime ok created");

    CHECK(avui_runtime_app_id_copy(rt, &id, &id_len, &err) == AVUI_STATUS_OK);
    CHECK(id != NULL);
    CHECK(id_len == sizeof(app_id) - 1);
    CHECK(memcmp(id, app_id, id_len) == 0);
    CHECK(id[id_len] == '\0'); /* extra NUL terminator, not counted in len */
    printf("app-id ok roundtrip %.*s\n", (int)id_len, id);
    avui_free(id);

    CHECK(avui_runtime_drain(rt, 64, &drained, &err) == AVUI_STATUS_OK);
    CHECK(drained == 0);
    printf("drain ok messages=%u\n", drained);

    /* Parent-first destruction: borrow the app handle while the runtime is
     * live, destroy the runtime, then verify (silently) that every use of
     * the orphaned handle fails with the structured detach error. */
    CHECK(avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK);
    CHECK(app != NULL);
    avui_runtime_destroy(rt);
    CHECK(avui_app_emit_event(app, "boot.orphan", sizeof("boot.orphan") - 1,
                             &err) == AVUI_STATUS_ERROR);
    CHECK(err.code_string != NULL
          && err.code_string_len == sizeof("abi.handle_detached") - 1
          && memcmp(err.code_string, "abi.handle_detached",
                    err.code_string_len) == 0);
    puts("runtime ok destroyed");
    avui_app_destroy(app);

    if (failures != 0) {
        fprintf(stderr, "%d boot-probe check(s) failed\n", failures);
        return 1;
    }
    puts("boot probe ok");
    return 0;
}
