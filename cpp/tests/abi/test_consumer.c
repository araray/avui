/* Pure-C consumer conformance check for the avui_c facade (AVUI-ABI-001…
 * 009): compiled with gcc -std=c11, this TU proves the public headers are
 * pure C and exercises the ownership, string, error, callback, and session
 * contract end to end against the shared library. */
#include <stdio.h>
#include <stdlib.h>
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

struct counter {
    int calls;
    int after_unregister;
    int unregistered;
};

static void AVUI_C_CALL on_any_event(void* user_data, const char* event,
                                     size_t event_len)
{
    struct counter* c = (struct counter*)user_data;
    (void)event;
    (void)event_len;
    ++c->calls;
    if (c->unregistered) {
        c->after_unregister = 1;
    }
}

int main(void)
{
    avui_runtime_h rt = NULL;
    avui_app_h app = NULL;
    avui_session_h session = NULL;
    avui_error_t err = AVUI_ERROR_INIT;
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    avui_terminal_options_t term = AVUI_TERMINAL_OPTIONS_INIT;
    char* id = NULL;
    size_t id_len = 0;
    uint32_t drained = 0;
    struct counter c = {0, 0, 0};

    /* Version query (packed major<<16 | minor). */
    CHECK(avui_abi_version() == ((1u << 16) | 0u));
    CHECK(avui_abi_version() == AVUI_C_ABI_VERSION);

    /* Create with defaults; owned app-id copy freed with avui_free. */
    CHECK(avui_runtime_create(NULL, &rt, &err) == AVUI_STATUS_OK);
    CHECK(rt != NULL);
    CHECK(avui_runtime_app_id_copy(rt, &id, &id_len, NULL) == AVUI_STATUS_OK);
    CHECK(id_len == strlen("avui.embedded"));
    CHECK(memcmp(id, "avui.embedded", id_len) == 0);
    avui_free(id);

    /* Invalid UTF-8 rejected with a structured error; deterministic code. */
    {
        static const char bad[] = {'x', (char)0xFE};
        avui_runtime_h bad_rt = NULL;
        int32_t first_code;
        opts.app_id = bad;
        opts.app_id_len = sizeof(bad);
        CHECK(avui_runtime_create(&opts, &bad_rt, &err)
              == AVUI_STATUS_INVALID_ARGUMENT);
        CHECK(bad_rt == NULL);
        CHECK(err.code != 0);
        CHECK(err.category == AVUI_ERROR_CATEGORY_RUNTIME);
        CHECK(err.code_string != NULL
              && strlen("abi.invalid_utf8") == err.code_string_len
              && memcmp(err.code_string, "abi.invalid_utf8",
                        err.code_string_len) == 0);
        first_code = err.code;
        CHECK(avui_runtime_create(&opts, &bad_rt, &err)
              == AVUI_STATUS_INVALID_ARGUMENT);
        CHECK(err.code == first_code);
    }

    /* Embedded NUL in the app id survives the round trip. */
    {
        static const char with_nul[] = {'a', '\0', 'b'};
        avui_runtime_h rt2 = NULL;
        opts.app_id = with_nul;
        opts.app_id_len = sizeof(with_nul);
        CHECK(avui_runtime_create(&opts, &rt2, NULL) == AVUI_STATUS_OK);
        CHECK(avui_runtime_app_id_copy(rt2, &id, &id_len, NULL)
              == AVUI_STATUS_OK);
        CHECK(id_len == sizeof(with_nul));
        CHECK(memcmp(id, with_nul, sizeof(with_nul)) == 0);
        avui_free(id);
        avui_runtime_destroy(rt2);
    }

    /* Bad struct size rejected; unknown tail ignored. */
    {
        avui_runtime_h wide_rt = NULL;
        opts.app_id = NULL;
        opts.app_id_len = 0;
        opts.size = 2;
        CHECK(avui_runtime_create(&opts, &wide_rt, &err)
              == AVUI_STATUS_INVALID_ARGUMENT);
        opts.size = 4096; /* caller from the future: callee ignores the tail */
        CHECK(avui_runtime_create(&opts, &wide_rt, NULL) == AVUI_STATUS_OK);
        avui_runtime_destroy(wide_rt);
        opts.size = (uint32_t)sizeof(avui_runtime_options_t);
    }

    /* Callback delivery on the draining thread; no call after unregister. */
    CHECK(avui_runtime_app(rt, &app, NULL) == AVUI_STATUS_OK);
    CHECK(avui_on_event(app, "tick.*", 6, on_any_event, &c, NULL)
          == AVUI_STATUS_OK);
    CHECK(avui_app_emit_event(app, "tick.one", 8, NULL) == AVUI_STATUS_OK);
    CHECK(c.calls == 0);
    CHECK(avui_runtime_drain(rt, 64, &drained, NULL) == AVUI_STATUS_OK);
    CHECK(c.calls == 1);
    CHECK(avui_off_event(app, on_any_event, &c, NULL) == AVUI_STATUS_OK);
    c.unregistered = 1;
    CHECK(avui_app_emit_event(app, "tick.two", 8, NULL) == AVUI_STATUS_OK);
    CHECK(avui_runtime_drain(rt, 64, &drained, NULL) == AVUI_STATUS_OK);
    CHECK(c.calls == 1);
    CHECK(c.after_unregister == 0);

    /* Headless terminal session; double acquire fails structured. */
    term.use_headless_backend = 1;
    term.headless_width = 60;
    term.headless_height = 17;
    CHECK(avui_terminal_acquire(rt, &term, &session, NULL)
          == AVUI_STATUS_OK);
    {
        avui_session_h second = NULL;
        CHECK(avui_terminal_acquire(rt, &term, &second, &err)
              == AVUI_STATUS_ERROR);
        CHECK(second == NULL);
        CHECK(err.code_string != NULL
              && err.code_string_len == strlen("terminal.already_acquired")
              && memcmp(err.code_string, "terminal.already_acquired",
                        err.code_string_len) == 0);
    }

    /* Error copy is caller-owned and survives later calls. */
    {
        avui_error_t owned = AVUI_ERROR_INIT;
        char saved[64];
        size_t saved_len = err.code_string_len;
        CHECK(saved_len < sizeof(saved));
        memcpy(saved, err.code_string, saved_len);
        CHECK(avui_error_copy(&err, &owned) == AVUI_STATUS_OK);
        {
            /* Clobbers the thread error; the owned copy must survive. */
            avui_session_h third = NULL;
            CHECK(avui_terminal_acquire(rt, &term, &third, &err)
                  == AVUI_STATUS_ERROR);
        }
        CHECK(owned.code_string_len == saved_len
              && memcmp(owned.code_string, saved, saved_len) == 0);
        CHECK(avui_error_cause_count(&owned) == 0u);
        avui_error_free_contents(&owned);
        avui_error_free_contents(&owned); /* idempotent */
        CHECK(owned.code == 0);
    }

    /* Release once, then re-acquire on the same runtime: the lifecycle
     * rebirths; host-driven resize reports the effective size; zero dims
     * and a released handle fail structured. */
    avui_session_release(session);
    {
        avui_session_h reborn = NULL;
        uint32_t cols = 0;
        uint32_t rows = 0;
        CHECK(avui_terminal_acquire(rt, &term, &reborn, NULL)
              == AVUI_STATUS_OK);
        CHECK(avui_session_resize(reborn, 100, 30, &cols, &rows, NULL)
              == AVUI_STATUS_OK);
        CHECK(cols == 100 && rows == 30);
        CHECK(avui_session_resize(reborn, 0, 30, &cols, &rows, &err)
              == AVUI_STATUS_INVALID_ARGUMENT);
        CHECK(err.code_string != NULL
              && err.code_string_len == strlen("abi.invalid_argument")
              && memcmp(err.code_string, "abi.invalid_argument",
                        err.code_string_len) == 0);
        avui_session_release(reborn);
        CHECK(avui_session_resize(reborn, 100, 30, &cols, &rows, &err)
              == AVUI_STATUS_ERROR);
        CHECK(err.code_string != NULL
              && err.code_string_len == strlen("terminal.not_acquired")
              && memcmp(err.code_string, "terminal.not_acquired",
                        err.code_string_len) == 0);
        avui_session_destroy(reborn);
    }
    avui_session_destroy(session);
    avui_app_destroy(app);
    avui_runtime_destroy(rt);
    avui_runtime_destroy(NULL); /* NULL-safe */
    avui_session_destroy(NULL);

    if (failures != 0) {
        fprintf(stderr, "%d C consumer check(s) failed\n", failures);
        return 1;
    }
    puts("pure-C consumer checks passed");
    return 0;
}
