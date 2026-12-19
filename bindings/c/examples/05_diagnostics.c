/* avui_c embedding example 05 of 05: diagnostics (AVUI-ABI-001…009).
 *
 * Attaches a host log sink at runtime creation and reports the record
 * count the runtime actually emits (this example opens no terminal
 * session, and the runtime logs only terminal acquisition, so the
 * observed count is zero), requests a lane-0 shutdown with a reason,
 * then exercises PARENT-FIRST destruction: the runtime is destroyed
 * while the borrowed app handle is still live, and every later use of
 * that handle fails with the structured abi.handle_detached error. */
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

struct log_state {
    unsigned records;
};

static void AVUI_C_CALL on_log(void* user_data, int32_t level,
                               const char* message, size_t message_len)
{
    struct log_state* state = (struct log_state*)user_data;
    (void)level;
    (void)message;
    (void)message_len;
    ++state->records;
}

int main(void)
{
    static const char app_id[] = "avui-examples/diagnostics";
    static const char reason[] = "demo.complete";
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    avui_error_t err = AVUI_ERROR_INIT;
    struct log_state logs = {0};
    avui_runtime_h rt = NULL;
    avui_app_h app = NULL;

    puts("avui diagnostics");

    opts.app_id = app_id;
    opts.app_id_len = sizeof(app_id) - 1;
    opts.log_sink = on_log;
    opts.log_user_data = &logs;
    CHECK(avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK);
    CHECK(rt != NULL);
    CHECK(logs.records == 0);
    printf("log ok sink-attached records=%u\n", logs.records);

    CHECK(avui_runtime_request_shutdown(rt, reason, sizeof(reason) - 1,
                                        &err)
          == AVUI_STATUS_OK);
    printf("shutdown ok reason=%s\n", reason);

    /* Parent-first destruction: the app handle stays live across it. */
    CHECK(avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK);
    CHECK(app != NULL);
    avui_runtime_destroy(rt);
    CHECK(avui_app_emit_event(app, "demo.orphan", sizeof("demo.orphan") - 1,
                             &err) == AVUI_STATUS_ERROR);
    CHECK(err.code_string != NULL
          && err.code_string_len == sizeof("abi.handle_detached") - 1
          && memcmp(err.code_string, "abi.handle_detached",
                    err.code_string_len) == 0);
    puts("runtime ok destroyed parent-first");
    puts("app ok detached error=abi.handle_detached");
    avui_app_destroy(app); /* safe on the detached handle */

    if (failures != 0) {
        fprintf(stderr, "%d diagnostics check(s) failed\n", failures);
        return 1;
    }
    puts("diagnostics ok");
    return 0;
}
