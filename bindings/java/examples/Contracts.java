/* avui_c embedding example 04 of 05: memory, string, and error
 * contracts (AVUI-ABI-004/006/007/008).
 *
 * Exercises the avui_alloc/avui_free pairing, the embedded-NUL
 * application-id round trip (byte equality over the length, extra NUL
 * terminator), the structured rejection of invalid UTF-8
 * ("abi.invalid_utf8", never truncated or sanitized), and the owned
 * error copy: avui_error_copy round-trips code/category/causes and
 * avui_error_free_contents + avui_error_clear leave clean storage. */
import java.nio.charset.StandardCharsets;
import java.lang.foreign.MemorySegment;

public final class Contracts {
    private static int failures = 0;

    private static void check(boolean cond, String what) {
        if (!cond) {
            System.err.println("FAIL Contracts: " + what);
            ++failures;
        }
    }

    private static void say(String line) {
        System.out.print(line + "\n");
    }

    public static void main(String[] args) throws Throwable {
        MemorySegment err = Avui.newError();
        MemorySegment owned = Avui.newError();

        say("avui contracts");

        /* (a) allocator pairing: a 64-byte block writes and reads back. */
        {
            MemorySegment block = Avui.alloc(64);
            check(!Avui.isNull(block), "alloc(64) != NULL");
            for (int i = 0; i < 64; ++i) {
                Avui.setByteAt(block, i, (i * 37 + 11) & 0xFF);
            }
            boolean bytesOk = true;
            for (int i = 0; i < 64; ++i) {
                bytesOk &= (Avui.byteAt(block, i) == ((i * 37 + 11) & 0xFF));
            }
            check(bytesOk, "64-byte block roundtrip");
            Avui.free(block);
            check(Avui.isNull(Avui.alloc(0)), "alloc(0) == NULL");
            say("alloc ok pairing 64");
        }

        /* (b) an embedded NUL in the application id survives the round trip. */
        {
            byte[] embedded = new byte[29];
            byte[] head = "avui-examples".getBytes(StandardCharsets.UTF_8);
            byte[] tail = "contracts-probe".getBytes(StandardCharsets.UTF_8);
            System.arraycopy(head, 0, embedded, 0, head.length);
            /* embedded[13] stays 0: the embedded NUL */
            System.arraycopy(tail, 0, embedded, head.length + 1, tail.length);
            check(embedded.length == 29, "embedded length == 29");

            MemorySegment opts = Avui.runtimeOptions(embedded, null, null);
            MemorySegment rtOut = Avui.outSlot(8);
            check(Avui.runtimeCreate(opts, rtOut, err) == Avui.STATUS_OK,
                "create with embedded NUL == OK");
            MemorySegment rt = Avui.readPtr(rtOut);
            check(!Avui.isNull(rt), "rt != NULL");

            MemorySegment idPtrOut = Avui.outSlot(8);
            MemorySegment idLenOut = Avui.outSlot(8);
            check(Avui.runtimeAppIdCopy(rt, idPtrOut, idLenOut, err)
                == Avui.STATUS_OK, "app_id_copy == OK");
            MemorySegment id = Avui.readPtr(idPtrOut);
            long idLen = Avui.readLong(idLenOut);
            check(!Avui.isNull(id), "id != NULL");
            check(idLen == 29, "id_len == 29");
            check(Avui.bytesMatch(embedded, id, idLen), "29 bytes equal");
            check(Avui.bytesWithTerm(id, idLen)[(int) idLen] == 0,
                "id[id_len] == extra NUL");
            say("utf8 ok embedded-nul roundtrip len=" + idLen);
            Avui.free(id);
            Avui.runtimeDestroy(rt);
        }

        /* (c) invalid UTF-8 is rejected with the structured
         * abi.invalid_utf8. */
        {
            byte[] bad = { (byte) 0xFF };
            MemorySegment opts = Avui.runtimeOptions(bad, null, null);
            MemorySegment rtOut = Avui.outSlot(8);
            check(Avui.runtimeCreate(opts, rtOut, err)
                == Avui.STATUS_INVALID_ARGUMENT,
                "create with invalid UTF-8 == INVALID_ARGUMENT");
            check(Avui.isNull(Avui.readPtr(rtOut)), "rt == NULL");
            check(Avui.errCode(err) != 0, "err.code != 0");
            check(Avui.errCategory(err) == Avui.CATEGORY_RUNTIME,
                "err.category == RUNTIME");
            check(Avui.codeStringIs(err, "abi.invalid_utf8"),
                "code_string == abi.invalid_utf8");
            say("utf8 ok invalid rejected error=abi.invalid_utf8");
        }

        /* (d) the owned error copy round-trips against the borrowed
         * projection, then releases clean. No fallible call may
         * intervene: the borrowed projection aliases the thread's
         * last-error store. */
        check(Avui.errorCopy(err, owned) == Avui.STATUS_OK,
            "error_copy == OK");
        check(Avui.errCode(owned) == Avui.errCode(err), "codes equal");
        check(Avui.errCategory(owned) == Avui.errCategory(err),
            "categories equal");
        check(!Avui.isNull(Avui.errCodeStringPtr(owned))
            && !Avui.isNull(Avui.errCodeStringPtr(err)),
            "code_strings != NULL");
        check(Avui.errCodeStringLength(owned)
            == Avui.errCodeStringLength(err), "code_string lens equal");
        check(java.util.Arrays.equals(Avui.codeStringBytes(owned),
            Avui.codeStringBytes(err)), "code_string bytes equal");
        check(Avui.errorCauseCount(owned) == Avui.errorCauseCount(err),
            "cause counts equal");
        say("error ok copy roundtrip");

        Avui.errorFreeContents(owned);
        check(Avui.errCode(owned) == 0, "owned.code == 0");
        check(Avui.isNull(Avui.errMessagePtr(owned)), "owned.message == NULL");
        check(Avui.isNull(Avui.errCodeStringPtr(owned)),
            "owned.code_string == NULL");
        check(Avui.isNull(Avui.errInternalStore(owned)),
            "owned.internal_store == NULL");
        Avui.errorClear(err);
        check(Avui.errCode(err) == 0, "err.code == 0 after clear");
        say("error ok cleared");

        if (failures != 0) {
            System.err.println(failures + " contracts check(s) failed");
            System.exit(1);
        }
        say("contracts ok");
    }
}
