/* avui_c embedding example 02 of 05: event bus (AVUI-ABI-005).
 *
 * One app handle carries three subscriptions: an exact event name and a
 * ".*" prefix pattern on the UI thread (avui_on_event), and the "*"
 * wildcard on the CALLING thread (avui_on_event_ex with an explicit
 * thread declaration and a distinct stub + user_data pair). Emits run
 * CALLING subscribers synchronously before returning; UI subscribers run
 * when avui_runtime_drain drains the posted delivery on the calling
 * thread standing in as the UI thread. avui_off_event unregisters
 * every subscription of the exact (fn, user_data) pair, and nothing
 * fires for it afterwards. */
import java.nio.charset.StandardCharsets;
import java.lang.foreign.MemorySegment;

public final class EventBus {
    private static final byte[] APP_ID =
        "avui-examples/event-bus".getBytes(StandardCharsets.UTF_8);
    private static final byte[] PAT_EXACT =
        "app.lifecycle.started".getBytes(StandardCharsets.UTF_8);
    private static final byte[] PAT_PREFIX =
        "app.worker.*".getBytes(StandardCharsets.UTF_8);
    private static final byte[] PAT_WILD =
        "*".getBytes(StandardCharsets.UTF_8);
    private static final byte[] EV_STARTED =
        "app.lifecycle.started".getBytes(StandardCharsets.UTF_8);
    private static final byte[] EV_PROGRESS =
        "app.worker.progress".getBytes(StandardCharsets.UTF_8);

    private static final Avui.EventCounter EXACT = Avui.newEventCounter();
    private static final Avui.EventCounter PREFIX = Avui.newEventCounter();
    private static final Avui.EventCounter WILDCARD = Avui.newEventCounter();

    private static int failures = 0;

    private static void check(boolean cond, String what) {
        if (!cond) {
            System.err.println("FAIL EventBus: " + what);
            ++failures;
        }
    }

    private static void say(String line) {
        System.out.print(line + "\n");
    }

    public static void main(String[] args) throws Throwable {
        say("avui event bus");

        MemorySegment opts = Avui.runtimeOptions(APP_ID, null, null);
        MemorySegment err = Avui.newError();
        MemorySegment rtOut = Avui.outSlot(8);
        check(Avui.runtimeCreate(opts, rtOut, err) == Avui.STATUS_OK,
            "runtime_create == OK");
        MemorySegment rt = Avui.readPtr(rtOut);
        MemorySegment appOut = Avui.outSlot(8);
        check(Avui.runtimeApp(rt, appOut, err) == Avui.STATUS_OK,
            "runtime_app == OK");
        MemorySegment app = Avui.readPtr(appOut);
        check(!Avui.isNull(app), "app != NULL");

        check(Avui.onEvent(app, PAT_EXACT, EXACT.stub(), EXACT.userData(), err)
            == Avui.STATUS_OK, "on_event exact == OK");
        say("subscribe ok exact=" + Avui.string(PAT_EXACT));

        check(Avui.onEvent(app, PAT_PREFIX, PREFIX.stub(), PREFIX.userData(),
            err) == Avui.STATUS_OK, "on_event prefix == OK");
        say("subscribe ok prefix=" + Avui.string(PAT_PREFIX));

        MemorySegment sub = Avui.eventSubscription(PAT_WILD,
            WILDCARD.stub(), WILDCARD.userData(),
            Avui.CALLBACK_THREAD_CALLING);
        MemorySegment subIdOut = Avui.outSlot(8);
        check(Avui.onEventEx(app, sub, subIdOut, err) == Avui.STATUS_OK,
            "on_event_ex wildcard == OK");
        check(Avui.readLong(subIdOut) != 0, "wildcard_id != 0");
        say("subscribe ok wildcard=*");

        /* Emit 1: the wildcard runs synchronously before the emit returns;
         * the exact subscription is queued for the drain. */
        check(Avui.emitEvent(app, EV_STARTED, err) == Avui.STATUS_OK,
            "emit started == OK");
        check(WILDCARD.calls == 1, "wildcard.calls == 1 after emit 1");
        say("emit ok " + Avui.string(EV_STARTED));
        MemorySegment drainedOut = Avui.outSlot(4);
        check(Avui.runtimeDrain(rt, 64, drainedOut, err) == Avui.STATUS_OK,
            "drain 1 == OK");
        check(Avui.readInt(drainedOut) >= 1, "drained >= 1 after emit 1");
        check(EXACT.calls == 1, "exact.calls == 1 after drain 1");
        check(PREFIX.calls == 0, "prefix.calls == 0 after drain 1");
        say("drain ok");

        /* Emit 2: the prefix pattern matches; the exact name does not. */
        check(Avui.emitEvent(app, EV_PROGRESS, err) == Avui.STATUS_OK,
            "emit progress == OK");
        check(WILDCARD.calls == 2, "wildcard.calls == 2 after emit 2");
        say("emit ok " + Avui.string(EV_PROGRESS));
        check(Avui.runtimeDrain(rt, 64, drainedOut, err) == Avui.STATUS_OK,
            "drain 2 == OK");
        check(Avui.readInt(drainedOut) >= 1, "drained >= 1 after emit 2");
        check(PREFIX.calls == 1, "prefix.calls == 1 after drain 2");
        check(EXACT.calls == 1, "exact.calls == 1 after drain 2");
        say("drain ok");

        /* Unregister every subscription of the exact (fn, user_data) pair. */
        check(Avui.offEvent(app, EXACT.stub(), EXACT.userData(), err)
            == Avui.STATUS_OK, "off_event exact == OK");
        EXACT.unregistered = true;
        say("off ok exact-unregistered");

        /* Emit 3: the same event as emit 1, but the exact pair is gone — no
         * callback fires for it, before or at the drain. */
        check(Avui.emitEvent(app, EV_STARTED, err) == Avui.STATUS_OK,
            "emit started (3) == OK");
        check(WILDCARD.calls == 3, "wildcard.calls == 3 after emit 3");
        say("emit ok " + Avui.string(EV_STARTED));
        check(Avui.runtimeDrain(rt, 64, drainedOut, err) == Avui.STATUS_OK,
            "drain 3 == OK");
        check(Avui.readInt(drainedOut) >= 1, "drained >= 1 after emit 3");
        check(EXACT.calls == 1, "exact.calls == 1 after drain 3");
        check(PREFIX.calls == 1, "prefix.calls == 1 after drain 3");
        check(EXACT.afterOff == 0, "exact.afterOff == 0");
        say("drain ok");

        check(EXACT.calls == 1, "exact.calls final");
        check(PREFIX.calls == 1, "prefix.calls final");
        check(WILDCARD.calls == 3, "wildcard.calls final");
        check(EXACT.afterOff == 0, "exact.afterOff final");
        say("counts ok exact=" + EXACT.calls + " prefix=" + PREFIX.calls
            + " wildcard=" + WILDCARD.calls + " after-off=" + EXACT.afterOff);

        /* Declared-thread accounting: the wildcard ran synchronously on the
         * calling thread at each emit; the exact and prefix subscriptions
         * ran at drain in the UI-thread role. */
        int calling = WILDCARD.calls;
        int ui = EXACT.calls + PREFIX.calls;
        check(calling == 3, "calling == 3");
        check(ui == 2, "ui == 2");
        say("threads ok calling=" + calling + " ui=" + ui);

        Avui.appDestroy(app);
        Avui.runtimeDestroy(rt);

        if (failures != 0) {
            System.err.println(failures + " event-bus check(s) failed");
            System.exit(1);
        }
        say("event bus ok");
    }
}
