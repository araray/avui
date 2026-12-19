/* avui_c embedding example 05 of 05: diagnostics (AVUI-ABI-001…009).
 *
 * TypeScript port of bindings/c/examples/05_diagnostics.c against the
 * same staged libavui_c.so via node:ffi. Attaches a host log sink at
 * runtime creation and reports the record count the runtime actually
 * emits (this example opens no terminal session, and the runtime logs
 * only terminal acquisition, so the observed count is zero), requests a
 * lane-0 shutdown with a reason, then exercises PARENT-FIRST
 * destruction: the runtime is destroyed while the borrowed app handle
 * is still live, and every later use of that handle fails with the
 * structured abi.handle_detached error.
 */
import {
  AVUI_STATUS_ERROR, AVUI_STATUS_OK,
  allocBytes, errorCodeString, expect, f, isNull, newError,
  newRuntimeOptions, out64, registerLogCallback, report, runExample, strPtr,
} from '../avui_ffi.ts';

const APP_ID = 'avui-examples/diagnostics';
const REASON = 'demo.complete';

let err = 0n;
let opts = 0n;
let appId = 0n;
let logToken = 0n;
let rt = 0n;
let app = 0n;

function cleanup(): void {
  f.appDestroy(app); app = 0n;      /* NULL-safe; child before parent */
  f.runtimeDestroy(rt); rt = 0n;
  f.free(logToken); logToken = 0n;
  f.free(appId); appId = 0n;
  f.free(opts); opts = 0n;
  f.free(err); err = 0n;
}

/* Host log sink state: the callback only bumps a counter (it must not
 * throw), so the record count is plain JavaScript state recovered
 * exactly the way the C example recovers it through user_data. */
let records = 0;
const onLog = registerLogCallback((): void => {
  records += 1;
});

runExample('05_diagnostics', (): void => {
  report('avui diagnostics');

  err = newError();
  appId = strPtr(APP_ID);
  logToken = allocBytes(8); /* distinct user_data, mirroring &logs */
  opts = newRuntimeOptions(appId, BigInt(Buffer.byteLength(APP_ID)),
                        onLog, logToken);
  const rtOut = out64();
  expect(f.runtimeCreate(opts, rtOut, err) === AVUI_STATUS_OK,
         'avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK');
  rt = rtOut[0];
  expect(!isNull(rt), 'rt != NULL');
  expect(records === 0, 'logs.records == 0');
  report(`log ok sink-attached records=${records}`);

  expect(f.runtimeRequestShutdown(rt, REASON, BigInt(Buffer.byteLength(REASON)), err)
         === AVUI_STATUS_OK,
         'avui_runtime_request_shutdown(rt, reason, ...) == AVUI_STATUS_OK');
  report(`shutdown ok reason=${REASON}`);

  /* Parent-first destruction: the app handle stays live across it. */
  const appOut = out64();
  expect(f.runtimeApp(rt, appOut, err) === AVUI_STATUS_OK,
         'avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK');
  app = appOut[0];
  expect(!isNull(app), 'app != NULL');
  f.runtimeDestroy(rt); rt = 0n;
  const orphan = 'demo.orphan';
  expect(f.appEmitEvent(app, orphan, BigInt(Buffer.byteLength(orphan)), err)
         === AVUI_STATUS_ERROR,
         'avui_app_emit_event(app, "demo.orphan", ...) == AVUI_STATUS_ERROR');
  expect(errorCodeString(err) === 'abi.handle_detached',
         'err.code_string == "abi.handle_detached"');
  report('runtime ok destroyed parent-first');
  report('app ok detached error=abi.handle_detached');
  f.appDestroy(app); app = 0n; /* safe on the detached handle */

  report('diagnostics ok');
}, cleanup);
