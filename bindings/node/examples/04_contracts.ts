/* avui_c embedding example 04 of 05: memory, string, and error
 * contracts (AVUI-ABI-004/006/007/008).
 *
 * TypeScript port of bindings/c/examples/04_contracts.c against the same
 * staged libavui_c.so via node:ffi. Exercises the avui_alloc/avui_free
 * pairing, the embedded-NUL application-id round trip (byte equality
 * over the length, extra NUL terminator), the structured rejection of
 * invalid UTF-8 ("abi.invalid_utf8", never truncated or sanitized),
 * and the owned error copy: avui_error_copy round-trips code/category/
 * causes and avui_error_free_contents + avui_error_clear leave clean
 * storage.
 *
 * JavaScript strings cannot carry an embedded NUL through the FFI's
 * automatic argument conversion, so every id buffer is marshalled as
 * raw bytes: a JS Buffer built with an explicit \0, copied into
 * avui_alloc'd memory, and compared byte-for-byte on the way out.
 */
import {
  AVUI_ERROR_CATEGORY_RUNTIME, AVUI_STATUS_INVALID_ARGUMENT,
  AVUI_STATUS_OK, allocBytes, bytesPtr, errorCode, errorCategory,
  errorCodeString, errorCodeStringPtr, errorMessagePtr, errorInternalStorePtr,
  expect, f, isNull, newError, newRuntimeOptions, out64, readBytes, report,
  runExample, writeBytes,
} from '../avui_ffi.ts';

let err = 0n;
let owned = 0n;
let block = 0n;
let embId = 0n;
let badId = 0n;
let optsB = 0n;
let optsC = 0n;
let rtB = 0n;
let idCopy = 0n;

function cleanup(): void {
  f.runtimeDestroy(rtB); rtB = 0n;
  /* owned is an avui_error_copy projection: release its avui_alloc'd
   * strings before the struct storage itself (idempotent when the flow
   * already released them, a no-op on a never-filled struct). */
  f.errorFreeContents(owned);
  f.free(owned); owned = 0n;
  f.free(idCopy); idCopy = 0n;
  f.free(embId); embId = 0n;
  f.free(badId); badId = 0n;
  f.free(optsB); optsB = 0n;
  f.free(optsC); optsC = 0n;
  f.free(block); block = 0n;
  f.free(err); err = 0n;
}

runExample('04_contracts', (): void => {
  err = newError();
  owned = newError();

  report('avui contracts');

  /* (a) allocator pairing: a 64-byte block writes and reads back. */
  {
    block = allocBytes(64);
    expect(!isNull(block), 'block != NULL');
    const seed = Buffer.alloc(64);
    for (let i = 0; i < 64; i++) seed[i] = (i * 37 + 11) & 0xff;
    writeBytes(block, seed);
    const back = readBytes(block, 64);
    let bytesOk = true;
    for (let i = 0; i < 64; i++) if (back[i] !== seed[i]) bytesOk = false;
    expect(bytesOk, 'all 64 bytes read back equal');
    expect(isNull(f.alloc(0n)), 'avui_alloc(0) == NULL');
    report('alloc ok pairing 64');
  }

  /* (b) an embedded NUL in the application id survives the round trip. */
  {
    const embedded = Buffer.from('avui-examples\0contracts-probe', 'latin1');
    expect(embedded.length === 29, 'sizeof(embedded) == 29');
    embId = bytesPtr(embedded);
    optsB = newRuntimeOptions(embId, BigInt(embedded.length));
    const rtOut = out64();
    expect(f.runtimeCreate(optsB, rtOut, err) === AVUI_STATUS_OK,
           'runtime create with embedded NUL == AVUI_STATUS_OK');
    rtB = rtOut[0];
    const idOut = out64();
    const lenOut = out64();
    expect(f.runtimeAppIdCopy(rtB, idOut, lenOut, err) === AVUI_STATUS_OK,
           'avui_runtime_app_id_copy == AVUI_STATUS_OK');
    idCopy = idOut[0];
    const idLen = Number(lenOut[0]);
    expect(!isNull(idCopy), 'id != NULL');
    expect(idLen === 29, 'id_len == 29');
    expect(readBytes(idCopy, idLen).equals(embedded),
           'memcmp(id, embedded, 29) == 0');
    expect(readBytes(idCopy, idLen + 1)[idLen] === 0, "id[id_len] == '\\0'");
    report(`utf8 ok embedded-nul roundtrip len=${idLen}`);
    f.runtimeDestroy(rtB); rtB = 0n;
  }

  /* (c) invalid UTF-8 is rejected with the structured abi.invalid_utf8. */
  {
    badId = bytesPtr(Buffer.from([0xff]));
    optsC = newRuntimeOptions(badId, 1n);
    const rtOut = out64();
    expect(f.runtimeCreate(optsC, rtOut, err) === AVUI_STATUS_INVALID_ARGUMENT,
           'runtime create with invalid UTF-8 == AVUI_STATUS_INVALID_ARGUMENT');
    expect(isNull(rtOut[0]), 'rt == NULL');
    expect(errorCode(err) !== 0, 'err.code != 0');
    expect(errorCategory(err) === AVUI_ERROR_CATEGORY_RUNTIME,
           'err.category == AVUI_ERROR_CATEGORY_RUNTIME');
    expect(errorCodeString(err) === 'abi.invalid_utf8',
           'err.code_string == "abi.invalid_utf8"');
    report('utf8 ok invalid rejected error=abi.invalid_utf8');
  }

  /* (d) the owned error copy round-trips against the borrowed
   * projection, then releases clean. No fallible call may intervene:
   * the borrowed projection aliases the thread's last-error store. */
  expect(f.errorCopy(err, owned) === AVUI_STATUS_OK,
         'avui_error_copy(&err, &owned) == AVUI_STATUS_OK');
  expect(errorCode(owned) === errorCode(err), 'owned.code == err.code');
  expect(errorCategory(owned) === errorCategory(err),
         'owned.category == err.category');
  expect(errorCodeString(owned) !== null && errorCodeString(err) !== null,
         'code_string != NULL');
  expect(errorCodeString(owned) === errorCodeString(err),
         'memcmp(owned.code_string, err.code_string, len) == 0');
  expect(f.errorCauseCount(owned) === f.errorCauseCount(err),
         'avui_error_cause_count(&owned) == avui_error_cause_count(&err)');
  report('error ok copy roundtrip');

  f.errorFreeContents(owned);
  expect(errorCode(owned) === 0, 'owned.code == 0');
  expect(isNull(errorMessagePtr(owned)), 'owned.message == NULL');
  expect(isNull(errorCodeStringPtr(owned)), 'owned.code_string == NULL');
  expect(isNull(errorInternalStorePtr(owned)), 'owned.internal_store == NULL');
  f.errorClear(err);
  expect(errorCode(err) === 0, 'err.code == 0');
  report('error ok cleared');

  report('contracts ok');
}, cleanup);
