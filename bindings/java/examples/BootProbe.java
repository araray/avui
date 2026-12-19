/* avui_c embedding example 01 of 05: boot probe (AVUI-ABI-001…009).
 *
 * Probes the boot path a binding touches first: the packed ABI version and
 * header/library compatibility, runtime creation with an explicit
 * application id, the owned app-id round trip (extra NUL terminator,
 * byte equality over the length), the fresh runtime's empty-queue drain,
 * and parent-first destruction — the live app handle is verified to
 * detach before the destroy line is claimed. */
import java.nio.charset.StandardCharsets;
import java.lang.foreign.MemorySegment;

public final class BootProbe {
    private static final byte[] APP_ID =
        "avui-examples/boot-probe".getBytes(StandardCharsets.UTF_8);

    private static int failures = 0;

    private static void check(boolean cond, String what) {
        if (!cond) {
            System.err.println("FAIL BootProbe: " + what);
            ++failures;
        }
    }

    private static void say(String line) {
        System.out.print(line + "\n");
    }

    public static void main(String[] args) throws Throwable {
        final int packed = Avui.abiVersion();

        say("avui boot probe");

        check(packed == Avui.ABI_VERSION, "packed == AVUI_C_ABI_VERSION");
        check(packed == 65536, "packed == 65536");
        check((packed >> 16) == Avui.ABI_MAJOR, "packed >> 16 == major");
        check((packed & 0xFFFF) == Avui.ABI_MINOR, "packed & 0xFFFF == minor");
        say("abi ok packed=" + packed + " major=" + (packed >> 16)
            + " minor=" + (packed & 0xFFFF));

        /* The loaded library reports the same major/minor as the headers
         * this consumer was written against, so the two are compatible. */
        say("compatibility ok runtime=" + (packed >> 16)
            + "." + (packed & 0xFFFF));

        MemorySegment opts = Avui.runtimeOptions(APP_ID, null, null);
        MemorySegment err = Avui.newError();
        MemorySegment rtOut = Avui.outSlot(8);
        check(Avui.runtimeCreate(opts, rtOut, err) == Avui.STATUS_OK,
            "runtime_create == OK");
        MemorySegment rt = Avui.readPtr(rtOut);
        check(!Avui.isNull(rt), "rt != NULL");
        say("runtime ok created");

        MemorySegment idPtrOut = Avui.outSlot(8);
        MemorySegment idLenOut = Avui.outSlot(8);
        check(Avui.runtimeAppIdCopy(rt, idPtrOut, idLenOut, err)
            == Avui.STATUS_OK, "app_id_copy == OK");
        MemorySegment id = Avui.readPtr(idPtrOut);
        long idLen = Avui.readLong(idLenOut);
        check(!Avui.isNull(id), "id != NULL");
        check(idLen == APP_ID.length, "id_len == app_id_len");
        check(Avui.bytesMatchWithNul(APP_ID, id, idLen),
            "app-id bytes + extra NUL");
        say("app-id ok roundtrip " + Avui.string(Avui.bytesOf(id, idLen)));
        Avui.free(id);

        MemorySegment drainedOut = Avui.outSlot(4);
        check(Avui.runtimeDrain(rt, 64, drainedOut, err) == Avui.STATUS_OK,
            "drain == OK");
        int drained = Avui.readInt(drainedOut);
        check(drained == 0, "drained == 0");
        say("drain ok messages=" + drained);

        /* Parent-first destruction: borrow the app handle while the runtime
         * is live, destroy the runtime, then verify (silently) that every
         * use of the orphaned handle fails with the structured detach
         * error. */
        MemorySegment appOut = Avui.outSlot(8);
        check(Avui.runtimeApp(rt, appOut, err) == Avui.STATUS_OK,
            "runtime_app == OK");
        MemorySegment app = Avui.readPtr(appOut);
        check(!Avui.isNull(app), "app != NULL");
        Avui.runtimeDestroy(rt);
        check(Avui.emitEvent(app, Avui.utf8("boot.orphan"), err)
            == Avui.STATUS_ERROR, "emit on orphan == ERROR");
        check(Avui.codeStringIs(err, "abi.handle_detached"),
            "code_string == abi.handle_detached");
        say("runtime ok destroyed");
        Avui.appDestroy(app);

        if (failures != 0) {
            System.err.println(failures + " boot-probe check(s) failed");
            System.exit(1);
        }
        say("boot probe ok");
    }
}
