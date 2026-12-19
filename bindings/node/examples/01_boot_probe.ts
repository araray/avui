/* avui_c embedding example 01 of 05: boot probe (AVUI-ABI-001…009).
 *
 * TypeScript port of bindings/c/examples/01_boot_probe.c against the same
 * staged libavui_c.so via node:ffi. Probes the boot path a binding
 * touches first: the packed ABI version and header/library compatibility,
 * runtime creation with an explicit application id, the owned app-id
 * round trip (extra NUL terminator, byte equality over the length), the
 * fresh runtime's empty-queue drain, and parent-first destruction — the
 * live app handle is verified to detach before the destroy line is
 * claimed.
 */
import {
  AVUI_C_ABI_MAJOR, AVUI_C_ABI_MINOR, AVUI_C_ABI_VERSION,
  AVUI_STATUS_ERROR, AVUI_STATUS_OK,
  errorCodeString, expect, f, isNull, newError, newRuntimeOptions,
  out32, out64, readBytes, report, runExample, strPtr,
} from '../avui_ffi.ts';

const APP_ID = 'avui-examples/boot-probe';

/* Owned native storage this example releases exactly once on every exit
 * path (destroy/free sites null their variable first, so cleanup only
 * ever sees live-once handles or NULL). */
let err = 0n;
let opts = 0n;
let appId = 0n;
let rt = 0n;
let app = 0n;

function cleanup(): void {
  f.appDestroy(app); app = 0n;      /* NULL-safe; child before parent */
  f.runtimeDestroy(rt); rt = 0n;
  f.free(appId); appId = 0n;
  f.free(opts); opts = 0n;
  f.free(err); err = 0n;
}

runExample('01_boot_probe', (): void => {
  report('avui boot probe');

  const packed = f.abiVersion() as number;
  expect(packed === AVUI_C_ABI_VERSION, 'packed == AVUI_C_ABI_VERSION');
  expect(packed === 65536, 'packed == 65536u');
  expect((packed >> 16) === AVUI_C_ABI_MAJOR, '(packed >> 16) == AVUI_C_ABI_MAJOR');
  expect((packed & 0xffff) === AVUI_C_ABI_MINOR, '(packed & 0xFFFFu) == AVUI_C_ABI_MINOR');
  report(`abi ok packed=${packed} major=${packed >> 16} minor=${packed & 0xffff}`);

  /* The loaded library reports the same major/minor as the headers this
   * consumer was written against, so the two are binary-compatible. */
  report(`compatibility ok runtime=${packed >> 16}.${packed & 0xffff}`);

  err = newError();
  appId = strPtr(APP_ID);
  opts = newRuntimeOptions(appId, BigInt(Buffer.byteLength(APP_ID)));
  const rtOut = out64();
  expect(f.runtimeCreate(opts, rtOut, err) === AVUI_STATUS_OK,
         'avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK');
  rt = rtOut[0];
  expect(!isNull(rt), 'rt != NULL');
  report('runtime ok created');

  const idOut = out64();
  const lenOut = out64();
  expect(f.runtimeAppIdCopy(rt, idOut, lenOut, err) === AVUI_STATUS_OK,
         'avui_runtime_app_id_copy(rt, &id, &id_len, &err) == AVUI_STATUS_OK');
  const id = idOut[0];
  const idLen = Number(lenOut[0]);
  expect(!isNull(id), 'id != NULL');
  expect(idLen === Buffer.byteLength(APP_ID), 'id_len == sizeof(app_id) - 1');
  expect(readBytes(id, idLen).equals(Buffer.from(APP_ID, 'utf8')),
         'memcmp(id, app_id, id_len) == 0');
  expect(readBytes(id, idLen + 1)[idLen] === 0, "id[id_len] == '\\0'");
  report(`app-id ok roundtrip ${readBytes(id, idLen).toString('utf8')}`);

  const drained = out32();
  expect(f.runtimeDrain(rt, 64, drained, err) === AVUI_STATUS_OK,
         'avui_runtime_drain(rt, 64, &drained, &err) == AVUI_STATUS_OK');
  expect(drained[0] === 0, 'drained == 0');
  report(`drain ok messages=${drained[0]}`);

  /* Parent-first destruction: borrow the app handle while the runtime is
   * live, destroy the runtime, then verify that every use of the
   * orphaned handle fails with the structured detach error. */
  const appOut = out64();
  expect(f.runtimeApp(rt, appOut, err) === AVUI_STATUS_OK,
         'avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK');
  app = appOut[0];
  expect(!isNull(app), 'app != NULL');
  f.runtimeDestroy(rt); rt = 0n;
  const orphan = 'boot.orphan';
  expect(f.appEmitEvent(app, orphan, BigInt(Buffer.byteLength(orphan)), err)
         === AVUI_STATUS_ERROR,
         'avui_app_emit_event(app, "boot.orphan", ...) == AVUI_STATUS_ERROR');
  expect(errorCodeString(err) === 'abi.handle_detached',
         'err.code_string == "abi.handle_detached"');
  report('runtime ok destroyed');
  f.appDestroy(app); app = 0n;

  report('boot probe ok');
}, cleanup);
