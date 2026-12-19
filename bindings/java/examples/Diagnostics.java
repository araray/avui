/* avui_c embedding example 05 of 05: diagnostics (AVUI-ABI-001…009).
 *
 * Attaches a host log sink at runtime creation and reports the record
 * count the runtime actually emits (this example opens no terminal
 * session, and the runtime logs only terminal acquisition, so the
 * observed count is zero), requests a lane-0 shutdown with a reason,
 * then exercises PARENT-FIRST destruction: the runtime is destroyed
 * while the borrowed app handle is still live, and every later use of
 * that handle fails with the structured abi.handle_detached error. */
import java.nio.charset.StandardCharsets;
import java.lang.foreign.MemorySegment;

public final class Diagnostics {
    private static final byte[] APP_ID =
        "avui-examples/diagnostics".getBytes(StandardCharsets.UTF_8);
    private static final byte[] REASON =
        "demo.complete".getBytes(StandardCharsets.UTF_8);

    private static final Avui.LogCounter LOGS = Avui.newLogCounter();

    private static int failures = 0;

    private static void check(boolean cond, String what) {
        if (!cond) {
            System.err.println("FAIL Diagnostics: " + what);
            ++failures;
        }
    }

    private static void say(String line) {
        System.out.print(line + "\n");
    }

    public static void main(String[] args) throws Throwable {
        say("avui diagnostics");

        MemorySegment opts = Avui.runtimeOptions(APP_ID, LOGS.stub(),
            LOGS.userData());
        MemorySegment err = Avui.newError();
        MemorySegment rtOut = Avui.outSlot(8);
        check(Avui.runtimeCreate(opts, rtOut, err) == Avui.STATUS_OK,
            "runtime_create with log sink == OK");
        MemorySegment rt = Avui.readPtr(rtOut);
        check(!Avui.isNull(rt), "rt != NULL");
        check(LOGS.records == 0, "records == 0 at creation");
        say("log ok sink-attached records=" + LOGS.records);

        check(Avui.runtimeRequestShutdown(rt, REASON, err)
            == Avui.STATUS_OK, "request_shutdown == OK");
        say("shutdown ok reason=" + Avui.string(REASON));

        /* Parent-first destruction: the app handle stays live across it. */
        MemorySegment appOut = Avui.outSlot(8);
        check(Avui.runtimeApp(rt, appOut, err) == Avui.STATUS_OK,
            "runtime_app == OK");
        MemorySegment app = Avui.readPtr(appOut);
        check(!Avui.isNull(app), "app != NULL");
        Avui.runtimeDestroy(rt);
        check(Avui.emitEvent(app, Avui.utf8("demo.orphan"), err)
            == Avui.STATUS_ERROR, "emit on orphan == ERROR");
        check(Avui.codeStringIs(err, "abi.handle_detached"),
            "code_string == abi.handle_detached");
        say("runtime ok destroyed parent-first");
        say("app ok detached error=abi.handle_detached");
        Avui.appDestroy(app); /* safe on the detached handle */

        if (failures != 0) {
            System.err.println(failures + " diagnostics check(s) failed");
            System.exit(1);
        }
        say("diagnostics ok");
    }
}
