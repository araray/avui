/* avui_c embedding example 03 of 05: headless terminal
 * (AVUI-ABI-006; terminal-session lifecycle of AVUI-ABI-002/003).
 *
 * Acquires the deterministic in-memory headless backend at an explicit
 * size with an explicit input-mode bit set, proves the busy-runtime
 * double-acquisition failure (structured "terminal.already_acquired"),
 * then exercises release idempotency, re-acquisition after release
 * (fresh application lifecycle), host-driven resize with the effective
 * size reported back, and the exactly-once session destruction, ending
 * child-before-parent. */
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
    static const char app_id[] = "avui-examples/headless-terminal";
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    avui_terminal_options_t term = AVUI_TERMINAL_OPTIONS_INIT;
    avui_error_t err = AVUI_ERROR_INIT;
    avui_runtime_h rt = NULL;
    avui_session_h session = NULL;
    avui_session_h second = NULL;

    puts("avui headless terminal");

    opts.app_id = app_id;
    opts.app_id_len = sizeof(app_id) - 1;
    CHECK(avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK);
    CHECK(rt != NULL);

    term.use_headless_backend = 1;
    term.headless_width = 120;
    term.headless_height = 30;
    term.input_mode_flags = AVUI_INPUT_MODE_BRACKETED_PASTE
                          | AVUI_INPUT_MODE_FOCUS_EVENTS
                          | AVUI_INPUT_MODE_MOUSE_SGR1006;
    CHECK(term.input_mode_flags == 7u);
    CHECK(avui_terminal_acquire(rt, &term, &session, &err) == AVUI_STATUS_OK);
    CHECK(session != NULL);
    printf("session ok acquired %ux%u headless\n", term.headless_width,
           term.headless_height);

    printf("flags ok requested=%u\n", term.input_mode_flags);

    /* A second acquisition on the busy runtime fails structured. */
    CHECK(avui_terminal_acquire(rt, &term, &second, &err)
          == AVUI_STATUS_ERROR);
    CHECK(second == NULL);
    CHECK(err.code_string != NULL
          && err.code_string_len == sizeof("terminal.already_acquired") - 1
          && memcmp(err.code_string, "terminal.already_acquired",
                    err.code_string_len) == 0);
    puts("double-acquire ok error=terminal.already_acquired");

    /* Release is idempotent and NULL-safe; the handle stays valid for
     * avui_session_destroy. */
    CHECK(session != NULL);
    avui_session_release(session);
    puts("release ok");
    avui_session_release(session);
    puts("release ok idempotent");

    /* Re-acquisition after release starts a fresh application lifecycle
     * (the released lifecycle stays terminated). */
    CHECK(avui_terminal_acquire(rt, &term, &session, &err) == AVUI_STATUS_OK);
    CHECK(session != NULL);
    puts("re-acquire ok after release");

    /* Host-driven resize through the session's backend, reported back. */
    uint32_t cols = 0, rows = 0;
    CHECK(avui_session_resize(session, 100, 30, &cols, &rows, &err)
          == AVUI_STATUS_OK);
    CHECK(cols == 100u && rows == 30u);
    printf("resize ok %ux%u reported\n", cols, rows);

    CHECK(avui_session_resize(session, 0, 30, &cols, &rows, &err)
          == AVUI_STATUS_INVALID_ARGUMENT);
    puts("resize zero rejected invalid-argument");

    avui_session_release(session);
    puts("release ok re-acquired");

    CHECK(avui_session_resize(session, 100, 30, &cols, &rows, &err)
          == AVUI_STATUS_ERROR);
    CHECK(err.code_string != NULL
          && err.code_string_len == sizeof("terminal.not_acquired") - 1
          && memcmp(err.code_string, "terminal.not_acquired",
                    err.code_string_len) == 0);
    puts("resize released rejected terminal.not_acquired");
    avui_session_destroy(session);
    puts("destroy ok session re-acquired");

    avui_runtime_destroy(rt);

    if (failures != 0) {
        fprintf(stderr, "%d headless-terminal check(s) failed\n", failures);
        return 1;
    }
    puts("headless terminal ok");
    return 0;
}
