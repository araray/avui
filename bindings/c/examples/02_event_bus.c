/* avui_c embedding example 02 of 05: event bus (AVUI-ABI-005).
 *
 * One app handle carries three subscriptions: an exact event name and a
 * ".*" prefix pattern on the UI thread (avui_on_event), and the "*"
 * wildcard on the CALLING thread (avui_on_event_ex with an explicit
 * thread declaration and a distinct callback + user_data pair). Emits run
 * CALLING subscribers synchronously before returning; UI subscribers run
 * when avui_runtime_drain drains the posted delivery on the calling
 * thread standing in as the UI thread. avui_off_event unregisters
 * every subscription of the exact (fn, user_data) pair, and nothing
 * fires for it afterwards. */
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

struct counter {
    int calls;
    int after_off;
    int unregistered;
};

static void AVUI_C_CALL on_exact(void* user_data, const char* event,
                                 size_t event_len)
{
    struct counter* c = (struct counter*)user_data;
    (void)event;
    (void)event_len;
    ++c->calls;
    if (c->unregistered) {
        c->after_off = 1;
    }
}

static void AVUI_C_CALL on_prefix(void* user_data, const char* event,
                                 size_t event_len)
{
    struct counter* c = (struct counter*)user_data;
    (void)event;
    (void)event_len;
    ++c->calls;
    if (c->unregistered) {
        c->after_off = 1;
    }
}

static void AVUI_C_CALL on_wildcard(void* user_data, const char* event,
                                   size_t event_len)
{
    struct counter* c = (struct counter*)user_data;
    (void)event;
    (void)event_len;
    ++c->calls;
    if (c->unregistered) {
        c->after_off = 1;
    }
}

static const char pat_exact[] = "app.lifecycle.started";
static const char pat_prefix[] = "app.worker.*";
static const char ev_started[] = "app.lifecycle.started";
static const char ev_progress[] = "app.worker.progress";

int main(void)
{
    static const char app_id[] = "avui-examples/event-bus";
    avui_runtime_options_t opts = AVUI_RUNTIME_OPTIONS_INIT;
    avui_error_t err = AVUI_ERROR_INIT;
    avui_event_subscription_t sub = AVUI_EVENT_SUBSCRIPTION_INIT;
    avui_runtime_h rt = NULL;
    avui_app_h app = NULL;
    struct counter exact = {0, 0, 0};
    struct counter prefix = {0, 0, 0};
    struct counter wildcard = {0, 0, 0};
    uint32_t drained = 0;
    uint64_t wildcard_id = 0;

    puts("avui event bus");

    opts.app_id = app_id;
    opts.app_id_len = sizeof(app_id) - 1;
    CHECK(avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK);
    CHECK(avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK);
    CHECK(app != NULL);

    CHECK(avui_on_event(app, pat_exact, sizeof(pat_exact) - 1, on_exact,
                       &exact, &err)
          == AVUI_STATUS_OK);
    printf("subscribe ok exact=%.*s\n", (int)(sizeof(pat_exact) - 1),
           pat_exact);

    CHECK(avui_on_event(app, pat_prefix, sizeof(pat_prefix) - 1, on_prefix,
                       &prefix, &err)
          == AVUI_STATUS_OK);
    printf("subscribe ok prefix=%.*s\n", (int)(sizeof(pat_prefix) - 1),
           pat_prefix);

    sub.pattern = "*";
    sub.pattern_len = 1;
    sub.fn = on_wildcard;
    sub.user_data = &wildcard;
    sub.thread = AVUI_CALLBACK_THREAD_CALLING;
    CHECK(avui_on_event_ex(app, &sub, &wildcard_id, &err) == AVUI_STATUS_OK);
    CHECK(wildcard_id != 0);
    puts("subscribe ok wildcard=*");

    /* Emit 1: the wildcard runs synchronously before the emit returns;
     * the exact subscription is queued for the drain. */
    CHECK(avui_app_emit_event(app, ev_started, sizeof(ev_started) - 1, &err)
          == AVUI_STATUS_OK);
    CHECK(wildcard.calls == 1);
    printf("emit ok %.*s\n", (int)(sizeof(ev_started) - 1), ev_started);
    CHECK(avui_runtime_drain(rt, 64, &drained, &err) == AVUI_STATUS_OK);
    CHECK(drained >= 1);
    CHECK(exact.calls == 1);
    CHECK(prefix.calls == 0);
    puts("drain ok");

    /* Emit 2: the prefix pattern matches; the exact name does not. */
    CHECK(avui_app_emit_event(app, ev_progress, sizeof(ev_progress) - 1,
                             &err)
          == AVUI_STATUS_OK);
    CHECK(wildcard.calls == 2);
    printf("emit ok %.*s\n", (int)(sizeof(ev_progress) - 1), ev_progress);
    CHECK(avui_runtime_drain(rt, 64, &drained, &err) == AVUI_STATUS_OK);
    CHECK(drained >= 1);
    CHECK(prefix.calls == 1);
    CHECK(exact.calls == 1);
    puts("drain ok");

    /* Unregister every subscription of the exact (fn, user_data) pair. */
    CHECK(avui_off_event(app, on_exact, &exact, &err) == AVUI_STATUS_OK);
    exact.unregistered = 1;
    puts("off ok exact-unregistered");

    /* Emit 3: the same event as emit 1, but the exact pair is gone — no
     * callback fires for it, before or at the drain. */
    CHECK(avui_app_emit_event(app, ev_started, sizeof(ev_started) - 1, &err)
          == AVUI_STATUS_OK);
    CHECK(wildcard.calls == 3);
    printf("emit ok %.*s\n", (int)(sizeof(ev_started) - 1), ev_started);
    CHECK(avui_runtime_drain(rt, 64, &drained, &err) == AVUI_STATUS_OK);
    CHECK(drained >= 1);
    CHECK(exact.calls == 1);
    CHECK(prefix.calls == 1);
    CHECK(exact.after_off == 0);
    puts("drain ok");

    CHECK(exact.calls == 1);
    CHECK(prefix.calls == 1);
    CHECK(wildcard.calls == 3);
    CHECK(exact.after_off == 0);
    printf("counts ok exact=%d prefix=%d wildcard=%d after-off=%d\n",
           exact.calls, prefix.calls, wildcard.calls, exact.after_off);

    {
        /* Declared-thread accounting: the wildcard ran synchronously on the
         * calling thread at each emit; the exact and prefix subscriptions
         * ran at drain in the UI-thread role. */
        const int calling = wildcard.calls;
        const int ui = exact.calls + prefix.calls;
        CHECK(calling == 3);
        CHECK(ui == 2);
        printf("threads ok calling=%d ui=%d\n", calling, ui);
    }

    avui_app_destroy(app);
    avui_runtime_destroy(rt);

    if (failures != 0) {
        fprintf(stderr, "%d event-bus check(s) failed\n", failures);
        return 1;
    }
    puts("event bus ok");
    return 0;
}
