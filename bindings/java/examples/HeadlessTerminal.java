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
import java.nio.charset.StandardCharsets;
import java.lang.foreign.MemorySegment;

public final class HeadlessTerminal {
    private static final byte[] APP_ID =
        "avui-examples/headless-terminal".getBytes(StandardCharsets.UTF_8);

    private static int failures = 0;

    private static void check(boolean cond, String what) {
        if (!cond) {
            System.err.println("FAIL HeadlessTerminal: " + what);
            ++failures;
        }
    }

    private static void say(String line) {
        System.out.print(line + "\n");
    }

    public static void main(String[] args) throws Throwable {
        say("avui headless terminal");

        MemorySegment opts = Avui.runtimeOptions(APP_ID, null, null);
        MemorySegment err = Avui.newError();
        MemorySegment rtOut = Avui.outSlot(8);
        check(Avui.runtimeCreate(opts, rtOut, err) == Avui.STATUS_OK,
            "runtime_create == OK");
        MemorySegment rt = Avui.readPtr(rtOut);
        check(!Avui.isNull(rt), "rt != NULL");

        int flags = Avui.INPUT_MODE_BRACKETED_PASTE
            | Avui.INPUT_MODE_FOCUS_EVENTS
            | Avui.INPUT_MODE_MOUSE_SGR1006;
        check(flags == 7, "input_mode_flags == 7");
        MemorySegment term = Avui.terminalOptions(flags, 120, 30);
        MemorySegment sessOut = Avui.outSlot(8);
        check(Avui.terminalAcquire(rt, term, sessOut, err) == Avui.STATUS_OK,
            "terminal_acquire == OK");
        MemorySegment session = Avui.readPtr(sessOut);
        check(!Avui.isNull(session), "session != NULL");
        say("session ok acquired "
            + Avui.u32(term, Avui.TERMINAL_OPTIONS, "headless_width") + "x"
            + Avui.u32(term, Avui.TERMINAL_OPTIONS, "headless_height")
            + " headless");

        say("flags ok requested="
            + Avui.u32(term, Avui.TERMINAL_OPTIONS, "input_mode_flags"));

        /* A second acquisition on the busy runtime fails structured. */
        MemorySegment secondOut = Avui.outSlot(8);
        check(Avui.terminalAcquire(rt, term, secondOut, err)
            == Avui.STATUS_ERROR, "second acquire == ERROR");
        check(Avui.isNull(Avui.readPtr(secondOut)), "second == NULL");
        check(Avui.codeStringIs(err, "terminal.already_acquired"),
            "code_string == terminal.already_acquired");
        say("double-acquire ok error=terminal.already_acquired");

        /* Release is idempotent and NULL-safe; the handle stays valid for
         * avui_session_destroy. */
        check(!Avui.isNull(session), "session live");
        Avui.sessionRelease(session);
        say("release ok");
        Avui.sessionRelease(session);
        say("release ok idempotent");

        /* Re-acquisition after release starts a fresh application lifecycle
         * (the released lifecycle stays terminated). */
        check(Avui.terminalAcquire(rt, term, sessOut, err) == Avui.STATUS_OK,
            "re-acquire == OK");
        session = Avui.readPtr(sessOut);
        check(!Avui.isNull(session), "session re-acquired");
        say("re-acquire ok after release");

        /* Host-driven resize through the session's backend, reported back. */
        MemorySegment colsOut = Avui.outSlot(4);
        MemorySegment rowsOut = Avui.outSlot(4);
        check(Avui.sessionResize(session, 100, 30, colsOut, rowsOut, err)
            == Avui.STATUS_OK, "resize == OK");
        check(Avui.readInt(colsOut) == 100 && Avui.readInt(rowsOut) == 30,
            "cols == 100 && rows == 30");
        say("resize ok " + Avui.readInt(colsOut) + "x" + Avui.readInt(rowsOut)
            + " reported");

        check(Avui.sessionResize(session, 0, 30, colsOut, rowsOut, err)
            == Avui.STATUS_INVALID_ARGUMENT, "resize zero == INVALID_ARGUMENT");
        say("resize zero rejected invalid-argument");

        Avui.sessionRelease(session);
        say("release ok re-acquired");

        check(Avui.sessionResize(session, 100, 30, colsOut, rowsOut, err)
            == Avui.STATUS_ERROR, "resize released == ERROR");
        check(Avui.codeStringIs(err, "terminal.not_acquired"),
            "code_string == terminal.not_acquired");
        say("resize released rejected terminal.not_acquired");
        Avui.sessionDestroy(session);
        say("destroy ok session re-acquired");

        Avui.runtimeDestroy(rt);

        if (failures != 0) {
            System.err.println(failures + " headless-terminal check(s) failed");
            System.exit(1);
        }
        say("headless terminal ok");
    }
}
