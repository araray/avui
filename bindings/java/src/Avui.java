/* Java (Panama) binding machinery for the avui_c shared library
 * (AVUI-ABI-001…010; spec file 11 §12.3.1, Schema 12.1).
 *
 * This class loads the staged libavui_c.so (cpp/abi/avui_c_abi.json is the
 * deterministic symbol manifest), declares every downcall of the pure C
 * surface plus the avui_event_fn / avui_log_fn upcall stubs, and exposes
 * small static helpers so each example main stays thin.
 *
 * Struct contract (AVUI-ABI-006): the size-versioned C structs are
 * mirrored as GroupLayouts with explicit padding, so every computed
 * offset equals the C offsetof; the `size` field is always set to the
 * full layout byteSize (the callee reads only what that size covers).
 *
 * Callback contract (AVUI-ABI-005): each counter object owns one upcall
 * stub (the avui_event_fn / avui_log_fn function pointer) and one
 * distinct user_data token, so avui_off_event on the (stub, userData)
 * pair unregisters exactly that counter — the same identity scheme the
 * C examples build with distinct functions and &counter addresses.
 *
 * Arena discipline: one shared arena backs the library handle, every upcall
 * stub, and all off-heap scratch segments. It is never closed, so it
 * always outlives the runtimes it feeds (upcall stubs must stay alive for
 * the runtime's lifetime); the examples destroy every handle they own
 * before the process exits.
 */
import java.lang.foreign.*;
import java.lang.foreign.MemoryLayout.PathElement;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import static java.lang.foreign.ValueLayout.*;

public final class Avui {
    /* --- header constants (cpp/include/avui/c/*.h) --- */
    public static final int ABI_MAJOR = 1;
    public static final int ABI_MINOR = 0;
    public static final int ABI_VERSION = (ABI_MAJOR << 16) | ABI_MINOR; /* 65536 */

    public static final int STATUS_OK = 0;
    public static final int STATUS_ERROR = 1;
    public static final int STATUS_INVALID_ARGUMENT = 2;
    public static final int STATUS_FATAL = 3;

    public static final int CATEGORY_RUNTIME = 0;

    public static final int INPUT_MODE_BRACKETED_PASTE = 1 << 0;
    public static final int INPUT_MODE_FOCUS_EVENTS = 1 << 1;
    public static final int INPUT_MODE_MOUSE_SGR1006 = 1 << 2;
    public static final int INPUT_MODE_KITTY_KEYBOARD = 1 << 3;

    public static final int CALLBACK_THREAD_UI = 0;
    public static final int CALLBACK_THREAD_CALLING = 1;

    private static final String LIBRARY = System.getProperty("avui.native",
        java.nio.file.Path.of("bindings", ".native", System.mapLibraryName("avui_c"))
            .toAbsolutePath().toString());

    /* --- library, linker, and the process-lifetime arena --- */
    private static final Arena ARENA = Arena.ofShared();
    private static final Linker LINKER = Linker.nativeLinker();
    private static final SymbolLookup SYMBOLS =
        SymbolLookup.libraryLookup(LIBRARY, ARENA);

    /* --- size-versioned struct layouts (padding explicit, offsets == C) --- */
    public static final GroupLayout RUNTIME_OPTIONS = MemoryLayout.structLayout(
        JAVA_INT.withName("size"),
        MemoryLayout.paddingLayout(4),
        ADDRESS.withName("app_id"),
        JAVA_LONG.withName("app_id_len"),
        JAVA_INT.withName("worker_threads"),
        JAVA_INT.withName("worker_queue_capacity"),
        JAVA_INT.withName("max_backend_events_per_cycle"),
        MemoryLayout.paddingLayout(4),
        JAVA_LONG.withName("max_idle_wait_ms"),
        ADDRESS.withName("log_sink"),
        ADDRESS.withName("log_user_data"));

    public static final GroupLayout TERMINAL_OPTIONS = MemoryLayout.structLayout(
        JAVA_INT.withName("size"),
        JAVA_INT.withName("input_mode_flags"),
        JAVA_INT.withName("max_backend_events_per_cycle"),
        MemoryLayout.paddingLayout(4),
        JAVA_LONG.withName("max_idle_wait_ms"),
        JAVA_INT.withName("use_headless_backend"),
        JAVA_INT.withName("headless_width"),
        JAVA_INT.withName("headless_height"),
        MemoryLayout.paddingLayout(4));

    public static final GroupLayout ERROR_STRUCT = MemoryLayout.structLayout(
        JAVA_INT.withName("size"),
        JAVA_INT.withName("code"),
        JAVA_INT.withName("category"),
        JAVA_INT.withName("retryable"),
        ADDRESS.withName("message"),
        JAVA_LONG.withName("message_len"),
        ADDRESS.withName("context_json"),
        JAVA_LONG.withName("context_json_len"),
        JAVA_INT.withName("fatal"),
        MemoryLayout.paddingLayout(4),
        ADDRESS.withName("code_string"),
        JAVA_LONG.withName("code_string_len"),
        ADDRESS.withName("internal_store"));

    public static final GroupLayout EVENT_SUBSCRIPTION = MemoryLayout.structLayout(
        JAVA_INT.withName("size"),
        MemoryLayout.paddingLayout(4),
        ADDRESS.withName("pattern"),
        JAVA_LONG.withName("pattern_len"),
        ADDRESS.withName("fn"),
        ADDRESS.withName("user_data"),
        JAVA_INT.withName("thread"),
        MemoryLayout.paddingLayout(4));

    /* --- the 23 downcalls of the manifest --- */
    private static final MethodHandle ABI_VERSION_DOWN =
        dc("avui_abi_version", FunctionDescriptor.of(JAVA_INT));
    private static final MethodHandle ALLOC =
        dc("avui_alloc", FunctionDescriptor.of(ADDRESS, JAVA_LONG));
    private static final MethodHandle FREE =
        dc("avui_free", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle ERROR_CLEAR =
        dc("avui_error_clear", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle ERROR_COPY =
        dc("avui_error_copy", FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS));
    private static final MethodHandle ERROR_FREE_CONTENTS =
        dc("avui_error_free_contents", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle ERROR_CAUSE_COUNT =
        dc("avui_error_cause_count", FunctionDescriptor.of(JAVA_INT, ADDRESS));
    private static final MethodHandle ERROR_CAUSE =
        dc("avui_error_cause",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, JAVA_INT, ADDRESS));
    private static final MethodHandle RUNTIME_CREATE =
        dc("avui_runtime_create",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle RUNTIME_DESTROY =
        dc("avui_runtime_destroy", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle RUNTIME_APP_ID_COPY =
        dc("avui_runtime_app_id_copy",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle RUNTIME_REQUEST_SHUTDOWN =
        dc("avui_runtime_request_shutdown",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, JAVA_LONG, ADDRESS));
    private static final MethodHandle RUNTIME_DRAIN =
        dc("avui_runtime_drain",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, JAVA_INT, ADDRESS, ADDRESS));
    private static final MethodHandle RUNTIME_APP =
        dc("avui_runtime_app",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle APP_DESTROY =
        dc("avui_app_destroy", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle ON_EVENT =
        dc("avui_on_event",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, JAVA_LONG,
                ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle ON_EVENT_EX =
        dc("avui_on_event_ex",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle OFF_EVENT =
        dc("avui_off_event",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle EMIT_EVENT =
        dc("avui_app_emit_event",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, JAVA_LONG, ADDRESS));
    private static final MethodHandle TERMINAL_ACQUIRE =
        dc("avui_terminal_acquire",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle SESSION_RESIZE =
        dc("avui_session_resize",
            FunctionDescriptor.of(JAVA_INT, ADDRESS, JAVA_INT, JAVA_INT,
                ADDRESS, ADDRESS, ADDRESS));
    private static final MethodHandle SESSION_RELEASE =
        dc("avui_session_release", FunctionDescriptor.ofVoid(ADDRESS));
    private static final MethodHandle SESSION_DESTROY =
        dc("avui_session_destroy", FunctionDescriptor.ofVoid(ADDRESS));

    private static MethodHandle dc(String name, FunctionDescriptor fd) {
        return LINKER.downcallHandle(SYMBOLS.findOrThrow(name), fd);
    }

    private static long off(GroupLayout layout, String field) {
        return layout.byteOffset(PathElement.groupElement(field));
    }

    private Avui() {
    }

    /* --- memory helpers --- */

    public static boolean isNull(MemorySegment pointer) {
        return pointer.address() == 0;
    }

    private static MemorySegment bytes(byte[] bytes) {
        return ARENA.allocateFrom(JAVA_BYTE, bytes);
    }

    public static byte[] utf8(String s) {
        return s.getBytes(StandardCharsets.UTF_8);
    }

    public static String string(byte[] bytes) {
        return new String(bytes, StandardCharsets.UTF_8);
    }

    /** The `len` bytes at a raw pointer (embedded NULs preserved). */
    public static byte[] bytesOf(MemorySegment raw, long len) {
        return sized(raw, len).toArray(JAVA_BYTE);
    }

    /** The `len` bytes at a raw pointer plus the terminator cell raw[len]. */
    public static byte[] bytesWithTerm(MemorySegment raw, long len) {
        return sized(raw, len + 1).toArray(JAVA_BYTE);
    }

    public static boolean bytesMatch(byte[] want, MemorySegment raw, long len) {
        if (isNull(raw) || len != want.length) {
            return false;
        }
        return Arrays.equals(want, bytesOf(raw, len));
    }

    /** want at raw[0..len) and an extra NUL at raw[len] (not counted in len). */
    public static boolean bytesMatchWithNul(byte[] want, MemorySegment raw, long len) {
        if (isNull(raw) || len != want.length) {
            return false;
        }
        byte[] got = bytesWithTerm(raw, len);
        return Arrays.equals(want, Arrays.copyOfRange(got, 0, want.length))
            && got[want.length] == 0;
    }

    /** Dereferences a raw (zero-length) pointer to a `len`-byte view. */
    private static MemorySegment sized(MemorySegment raw, long len) {
        MemorySegment cell = ARENA.allocate(8);
        cell.set(ADDRESS, 0, raw);
        return cell.get(ADDRESS.withTargetLayout(
            MemoryLayout.sequenceLayout(len, JAVA_BYTE)), 0);
    }

    public static int byteAt(MemorySegment seg, long index) {
        return seg.get(JAVA_BYTE, index) & 0xFF;
    }

    public static void setByteAt(MemorySegment seg, long index, int value) {
        seg.set(JAVA_BYTE, index, (byte) value);
    }

    /** Fresh zeroed out-parameter cell of `byteSize` bytes. */
    public static MemorySegment outSlot(long byteSize) {
        MemorySegment slot = ARENA.allocate(byteSize);
        slot.fill((byte) 0);
        return slot;
    }

    public static int readInt(MemorySegment slot) {
        return slot.get(JAVA_INT, 0);
    }

    public static long readLong(MemorySegment slot) {
        return slot.get(JAVA_LONG, 0);
    }

    public static MemorySegment readPtr(MemorySegment slot) {
        return slot.get(ADDRESS, 0);
    }

    public static int u32(MemorySegment struct, GroupLayout layout, String field) {
        return struct.get(JAVA_INT, off(layout, field));
    }

    /* --- struct builders (every field set: the *_INIT defaults, then overrides) --- */

    /** AVUI_RUNTIME_OPTIONS_INIT plus an explicit app id and/or log sink. */
    public static MemorySegment runtimeOptions(byte[] appId,
                                             MemorySegment logSink,
                                             MemorySegment logUserData) {
        MemorySegment opts = ARENA.allocate(RUNTIME_OPTIONS);
        opts.fill((byte) 0);
        opts.set(JAVA_INT, off(RUNTIME_OPTIONS, "size"),
            (int) RUNTIME_OPTIONS.byteSize());
        opts.set(JAVA_LONG, off(RUNTIME_OPTIONS, "max_idle_wait_ms"), -1L);
        if (appId != null) {
            opts.set(ADDRESS, off(RUNTIME_OPTIONS, "app_id"), bytes(appId));
            opts.set(JAVA_LONG, off(RUNTIME_OPTIONS, "app_id_len"),
                (long) appId.length);
        }
        if (logSink != null) {
            opts.set(ADDRESS, off(RUNTIME_OPTIONS, "log_sink"), logSink);
            opts.set(ADDRESS, off(RUNTIME_OPTIONS, "log_user_data"), logUserData);
        }
        return opts;
    }

    /** AVUI_TERMINAL_OPTIONS_INIT pinned to the headless backend. */
    public static MemorySegment terminalOptions(int inputModeFlags, int width,
                                               int height) {
        MemorySegment opts = ARENA.allocate(TERMINAL_OPTIONS);
        opts.fill((byte) 0);
        opts.set(JAVA_INT, off(TERMINAL_OPTIONS, "size"),
            (int) TERMINAL_OPTIONS.byteSize());
        opts.set(JAVA_LONG, off(TERMINAL_OPTIONS, "max_idle_wait_ms"), -1L);
        opts.set(JAVA_INT, off(TERMINAL_OPTIONS, "use_headless_backend"), 1);
        opts.set(JAVA_INT, off(TERMINAL_OPTIONS, "headless_width"), width);
        opts.set(JAVA_INT, off(TERMINAL_OPTIONS, "headless_height"), height);
        opts.set(JAVA_INT, off(TERMINAL_OPTIONS, "input_mode_flags"), inputModeFlags);
        return opts;
    }

    /** AVUI_EVENT_SUBSCRIPTION_INIT with every field set explicitly. */
    public static MemorySegment eventSubscription(byte[] pattern,
                                                 MemorySegment fn,
                                                 MemorySegment userData,
                                                 int thread) {
        MemorySegment sub = ARENA.allocate(EVENT_SUBSCRIPTION);
        sub.fill((byte) 0);
        sub.set(JAVA_INT, off(EVENT_SUBSCRIPTION, "size"),
            (int) EVENT_SUBSCRIPTION.byteSize());
        sub.set(ADDRESS, off(EVENT_SUBSCRIPTION, "pattern"), bytes(pattern));
        sub.set(JAVA_LONG, off(EVENT_SUBSCRIPTION, "pattern_len"),
            (long) pattern.length);
        sub.set(ADDRESS, off(EVENT_SUBSCRIPTION, "fn"), fn);
        sub.set(ADDRESS, off(EVENT_SUBSCRIPTION, "user_data"), userData);
        sub.set(JAVA_INT, off(EVENT_SUBSCRIPTION, "thread"), thread);
        return sub;
    }

    /* --- error projection accessors --- */

    /** AVUI_ERROR_INIT: zeroed, size set to the full struct. */
    public static MemorySegment newError() {
        MemorySegment err = ARENA.allocate(ERROR_STRUCT);
        err.fill((byte) 0);
        err.set(JAVA_INT, off(ERROR_STRUCT, "size"),
            (int) ERROR_STRUCT.byteSize());
        return err;
    }

    public static int errCode(MemorySegment err) {
        return err.get(JAVA_INT, off(ERROR_STRUCT, "code"));
    }

    public static int errCategory(MemorySegment err) {
        return err.get(JAVA_INT, off(ERROR_STRUCT, "category"));
    }

    public static MemorySegment errMessagePtr(MemorySegment err) {
        return err.get(ADDRESS, off(ERROR_STRUCT, "message"));
    }

    public static MemorySegment errCodeStringPtr(MemorySegment err) {
        return err.get(ADDRESS, off(ERROR_STRUCT, "code_string"));
    }

    public static long errCodeStringLength(MemorySegment err) {
        return err.get(JAVA_LONG, off(ERROR_STRUCT, "code_string_len"));
    }

    public static MemorySegment errInternalStore(MemorySegment err) {
        return err.get(ADDRESS, off(ERROR_STRUCT, "internal_store"));
    }

    /** The stable dotted code text, or null when the projection has none. */
    public static byte[] codeStringBytes(MemorySegment err) {
        MemorySegment ptr = errCodeStringPtr(err);
        if (isNull(ptr)) {
            return null;
        }
        return bytesOf(ptr, errCodeStringLength(err));
    }

    /** True iff the projection carries exactly this stable dotted code. */
    public static boolean codeStringIs(MemorySegment err, String expected) {
        byte[] want = utf8(expected);
        MemorySegment ptr = errCodeStringPtr(err);
        return !isNull(ptr)
            && errCodeStringLength(err) == want.length
            && bytesMatch(want, ptr, want.length);
    }

    /* --- thin downcall wrappers --- */

    public static int abiVersion() throws Throwable {
        return (int) ABI_VERSION_DOWN.invoke();
    }

    /** avui_alloc with a sized view when the block is non-NULL. */
    public static MemorySegment alloc(long size) throws Throwable {
        MemorySegment block = (MemorySegment) ALLOC.invoke(size);
        return block.address() == 0 || size == 0 ? block : sized(block, size);
    }

    public static void free(MemorySegment pointer) throws Throwable {
        FREE.invoke(pointer);
    }

    public static void errorClear(MemorySegment err) throws Throwable {
        ERROR_CLEAR.invoke(err);
    }

    public static int errorCopy(MemorySegment src, MemorySegment dst)
            throws Throwable {
        return (int) ERROR_COPY.invoke(src, dst);
    }

    public static void errorFreeContents(MemorySegment err) throws Throwable {
        ERROR_FREE_CONTENTS.invoke(err);
    }

    public static int errorCauseCount(MemorySegment err) throws Throwable {
        return (int) ERROR_CAUSE_COUNT.invoke(err);
    }

    public static int runtimeCreate(MemorySegment opts, MemorySegment out,
                                  MemorySegment err) throws Throwable {
        return (int) RUNTIME_CREATE.invoke(opts, out, err);
    }

    public static void runtimeDestroy(MemorySegment rt) throws Throwable {
        RUNTIME_DESTROY.invoke(rt);
    }

    public static int runtimeAppIdCopy(MemorySegment rt, MemorySegment outPtr,
                                     MemorySegment outLen, MemorySegment err)
            throws Throwable {
        return (int) RUNTIME_APP_ID_COPY.invoke(rt, outPtr, outLen, err);
    }

    public static int runtimeRequestShutdown(MemorySegment rt, byte[] reason,
                                           MemorySegment err) throws Throwable {
        return (int) RUNTIME_REQUEST_SHUTDOWN.invoke(rt, bytes(reason),
            (long) reason.length, err);
    }

    public static int runtimeDrain(MemorySegment rt, int maxMessages,
                                 MemorySegment outDrained, MemorySegment err)
            throws Throwable {
        return (int) RUNTIME_DRAIN.invoke(rt, maxMessages, outDrained, err);
    }

    public static int runtimeApp(MemorySegment rt, MemorySegment out,
                               MemorySegment err) throws Throwable {
        return (int) RUNTIME_APP.invoke(rt, out, err);
    }

    public static void appDestroy(MemorySegment app) throws Throwable {
        APP_DESTROY.invoke(app);
    }

    public static int onEvent(MemorySegment app, byte[] pattern,
                            MemorySegment fn, MemorySegment userData,
                            MemorySegment err) throws Throwable {
        return (int) ON_EVENT.invoke(app, bytes(pattern),
            (long) pattern.length, fn, userData, err);
    }

    public static int onEventEx(MemorySegment app, MemorySegment subscription,
                              MemorySegment outId, MemorySegment err)
            throws Throwable {
        return (int) ON_EVENT_EX.invoke(app, subscription, outId, err);
    }

    public static int offEvent(MemorySegment app, MemorySegment fn,
                            MemorySegment userData, MemorySegment err)
            throws Throwable {
        return (int) OFF_EVENT.invoke(app, fn, userData, err);
    }

    public static int emitEvent(MemorySegment app, byte[] event,
                              MemorySegment err) throws Throwable {
        return (int) EMIT_EVENT.invoke(app, bytes(event),
            (long) event.length, err);
    }

    public static int terminalAcquire(MemorySegment rt, MemorySegment opts,
                                    MemorySegment out, MemorySegment err)
            throws Throwable {
        return (int) TERMINAL_ACQUIRE.invoke(rt, opts, out, err);
    }

    public static int sessionResize(MemorySegment session, int cols, int rows,
                                  MemorySegment outCols, MemorySegment outRows,
                                  MemorySegment err) throws Throwable {
        return (int) SESSION_RESIZE.invoke(session, cols, rows, outCols,
            outRows, err);
    }

    public static void sessionRelease(MemorySegment session) throws Throwable {
        SESSION_RELEASE.invoke(session);
    }

    public static void sessionDestroy(MemorySegment session) throws Throwable {
        SESSION_DESTROY.invoke(session);
    }

    /* --- callback counters (state as fields; stub per counter) --- */

    /** Event-callback counter. The stub is the avui_event_fn and the
     * userData token is the user_data pair member, so avui_off_event on
     * (stub, userData) unregisters exactly this counter. */
    public static final class EventCounter {
        public int calls;
        public boolean unregistered;
        public int afterOff;

        private MemorySegment stub;
        private MemorySegment userData;

        public MemorySegment stub() {
            return stub;
        }

        public MemorySegment userData() {
            return userData;
        }
    }

    /** Log-sink record counter (level/message ignored, as in the C example). */
    public static final class LogCounter {
        public int records;

        private MemorySegment stub;
        private MemorySegment userData;

        public MemorySegment stub() {
            return stub;
        }

        public MemorySegment userData() {
            return userData;
        }
    }

    private static void eventTrampoline(EventCounter counter,
                                       MemorySegment userData,
                                       MemorySegment event, long eventLen) {
        counter.calls++;
        if (counter.unregistered) {
            counter.afterOff = 1;
        }
    }

    private static void logTrampoline(LogCounter counter, MemorySegment userData,
                                    int level, MemorySegment message,
                                    long messageLen) {
        counter.records++;
    }

    private static final MethodHandle EVENT_TRAMPOLINE;
    private static final MethodHandle LOG_TRAMPOLINE;
    static {
        try {
            EVENT_TRAMPOLINE = MethodHandles.lookup().findStatic(Avui.class,
                "eventTrampoline", MethodType.methodType(void.class,
                    EventCounter.class, MemorySegment.class,
                    MemorySegment.class, long.class));
            LOG_TRAMPOLINE = MethodHandles.lookup().findStatic(Avui.class,
                "logTrampoline", MethodType.methodType(void.class,
                    LogCounter.class, MemorySegment.class, int.class,
                    MemorySegment.class, long.class));
        } catch (ReflectiveOperationException e) {
            throw new ExceptionInInitializerError(e);
        }
    }

    public static EventCounter newEventCounter() {
        EventCounter counter = new EventCounter();
        MethodHandle bound =
            MethodHandles.insertArguments(EVENT_TRAMPOLINE, 0, counter);
        counter.stub = LINKER.upcallStub(bound,
            FunctionDescriptor.ofVoid(ADDRESS, ADDRESS, JAVA_LONG), ARENA);
        counter.userData = ARENA.allocate(8);
        return counter;
    }

    public static LogCounter newLogCounter() {
        LogCounter counter = new LogCounter();
        MethodHandle bound =
            MethodHandles.insertArguments(LOG_TRAMPOLINE, 0, counter);
        counter.stub = LINKER.upcallStub(bound,
            FunctionDescriptor.ofVoid(ADDRESS, JAVA_INT, ADDRESS, JAVA_LONG),
            ARENA);
        counter.userData = ARENA.allocate(8);
        return counter;
    }
}
