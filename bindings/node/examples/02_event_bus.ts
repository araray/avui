/* avui_c embedding example 02 of 05: event bus (AVUI-ABI-005).
 *
 * TypeScript port of bindings/c/examples/02_event_bus.c against the same
 * staged libavui_c.so via node:ffi. One app handle carries three
 * subscriptions: an exact event name and a ".*" prefix pattern on the UI
 * thread (avui_on_event), and the "*" wildcard on the CALLING thread
 * (avui_on_event_ex with an explicit thread declaration and a distinct
 * callback + user_data pair). Emits run CALLING subscribers
 * synchronously before returning; UI subscribers run when
 * avui_runtime_drain drains the posted delivery on the calling thread
 * standing in as the UI thread. avui_off_event unregisters every
 * subscription of the exact (fn, user_data) pair, and nothing fires for
 * it afterwards.
 *
 * The C callbacks recover their counter through the user_data pointer;
 * the JavaScript callbacks close over their counter object and
 * additionally check that the ABI delivered their user_data token
 * verbatim, which restores the same strength of assertion.
 */
import {
  AVUI_CALLBACK_THREAD_CALLING, AVUI_STATUS_OK,
  allocBytes, expect, f, isNull, newError, newEventSubscription,
  newRuntimeOptions, out32, out64, registerEventCallback, report,
  runExample, strPtr,
} from '../avui_ffi.ts';

const APP_ID = 'avui-examples/event-bus';
const PAT_EXACT = 'app.lifecycle.started';
const PAT_PREFIX = 'app.worker.*';
const EV_STARTED = 'app.lifecycle.started';
const EV_PROGRESS = 'app.worker.progress';

let err = 0n;
let opts = 0n;
let appId = 0n;
let sub = 0n;
let pattern = 0n;
let tokExact = 0n;
let tokPrefix = 0n;
let tokWildcard = 0n;
let rt = 0n;
let app = 0n;

function cleanup(): void {
  f.appDestroy(app); app = 0n;      /* NULL-safe; child before parent */
  f.runtimeDestroy(rt); rt = 0n;
  f.free(tokExact); tokExact = 0n;
  f.free(tokPrefix); tokPrefix = 0n;
  f.free(tokWildcard); tokWildcard = 0n;
  f.free(pattern); pattern = 0n;
  f.free(sub); sub = 0n;
  f.free(appId); appId = 0n;
  f.free(opts); opts = 0n;
  f.free(err); err = 0n;
}

/* Counters are plain JavaScript state; callbacks must not throw, so every
 * consistency failure they detect is recorded as a flag and asserted
 * on the JavaScript thread after the call returns. */
type Counter = { calls: number; afterOff: number; unregistered: boolean; tokenOk: boolean };
function counter(): Counter {
  return { calls: 0, afterOff: 0, unregistered: false, tokenOk: true };
}

runExample('02_event_bus', (): void => {
  const exact = counter();
  const prefix = counter();
  const wildcard = counter();

  report('avui event bus');

  err = newError();
  appId = strPtr(APP_ID);
  opts = newRuntimeOptions(appId, BigInt(Buffer.byteLength(APP_ID)));
  const rtOut = out64();
  expect(f.runtimeCreate(opts, rtOut, err) === AVUI_STATUS_OK,
         'avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK');
  rt = rtOut[0];
  const appOut = out64();
  expect(f.runtimeApp(rt, appOut, err) === AVUI_STATUS_OK,
         'avui_runtime_app(rt, &app, &err) == AVUI_STATUS_OK');
  app = appOut[0];
  expect(!isNull(app), 'app != NULL');

  tokExact = allocBytes(8);
  tokPrefix = allocBytes(8);
  tokWildcard = allocBytes(8);

  const fnExact = registerEventCallback((ud): void => {
    exact.calls += 1;
    if (exact.unregistered) exact.afterOff = 1;
    if (ud !== tokExact) exact.tokenOk = false;
  });
  const fnPrefix = registerEventCallback((ud): void => {
    prefix.calls += 1;
    if (prefix.unregistered) prefix.afterOff = 1;
    if (ud !== tokPrefix) prefix.tokenOk = false;
  });
  const fnWildcard = registerEventCallback((ud): void => {
    wildcard.calls += 1;
    if (wildcard.unregistered) wildcard.afterOff = 1;
    if (ud !== tokWildcard) wildcard.tokenOk = false;
  });

  expect(f.onEvent(app, PAT_EXACT, BigInt(Buffer.byteLength(PAT_EXACT)),
         fnExact, tokExact, err) === AVUI_STATUS_OK,
         'avui_on_event(app, pat_exact, ...) == AVUI_STATUS_OK');
  report(`subscribe ok exact=${PAT_EXACT}`);

  expect(f.onEvent(app, PAT_PREFIX, BigInt(Buffer.byteLength(PAT_PREFIX)),
         fnPrefix, tokPrefix, err) === AVUI_STATUS_OK,
         'avui_on_event(app, pat_prefix, ...) == AVUI_STATUS_OK');
  report(`subscribe ok prefix=${PAT_PREFIX}`);

  pattern = strPtr('*');
  sub = newEventSubscription(pattern, 1n, fnWildcard, tokWildcard,
                           AVUI_CALLBACK_THREAD_CALLING);
  const idOut = out64();
  expect(f.onEventEx(app, sub, idOut, err) === AVUI_STATUS_OK,
         'avui_on_event_ex(app, &sub, &wildcard_id, &err) == AVUI_STATUS_OK');
  const wildcardId = idOut[0];
  expect(!isNull(wildcardId), 'wildcard_id != 0');
  report('subscribe ok wildcard=*');

  /* Emit 1: the wildcard runs synchronously before the emit returns; the
   * exact subscription is queued for the drain. */
  expect(f.appEmitEvent(app, EV_STARTED, BigInt(Buffer.byteLength(EV_STARTED)), err)
         === AVUI_STATUS_OK,
         'emit 1 == AVUI_STATUS_OK');
  expect(wildcard.calls === 1, 'wildcard.calls == 1 (emit 1)');
  report(`emit ok ${EV_STARTED}`);
  const drained = out32();
  expect(f.runtimeDrain(rt, 64, drained, err) === AVUI_STATUS_OK,
         'drain 1 == AVUI_STATUS_OK');
  expect(drained[0] >= 1, 'drained >= 1 (emit 1)');
  expect(exact.calls === 1, 'exact.calls == 1 (emit 1)');
  expect(prefix.calls === 0, 'prefix.calls == 0 (emit 1)');
  report('drain ok');

  /* Emit 2: the prefix pattern matches; the exact name does not. */
  expect(f.appEmitEvent(app, EV_PROGRESS, BigInt(Buffer.byteLength(EV_PROGRESS)), err)
         === AVUI_STATUS_OK,
         'emit 2 == AVUI_STATUS_OK');
  expect(wildcard.calls === 2, 'wildcard.calls == 2 (emit 2)');
  report(`emit ok ${EV_PROGRESS}`);
  expect(f.runtimeDrain(rt, 64, drained, err) === AVUI_STATUS_OK,
         'drain 2 == AVUI_STATUS_OK');
  expect(drained[0] >= 1, 'drained >= 1 (emit 2)');
  expect(prefix.calls === 1, 'prefix.calls == 1 (emit 2)');
  expect(exact.calls === 1, 'exact.calls == 1 (emit 2)');
  report('drain ok');

  /* Unregister every subscription of the exact (fn, user_data) pair. */
  expect(f.offEvent(app, fnExact, tokExact, err) === AVUI_STATUS_OK,
         'avui_off_event(app, on_exact, &exact, &err) == AVUI_STATUS_OK');
  exact.unregistered = true;
  report('off ok exact-unregistered');

  /* Emit 3: the same event as emit 1, but the exact pair is gone — no
   * callback fires for it, before or at the drain. */
  expect(f.appEmitEvent(app, EV_STARTED, BigInt(Buffer.byteLength(EV_STARTED)), err)
         === AVUI_STATUS_OK,
         'emit 3 == AVUI_STATUS_OK');
  expect(wildcard.calls === 3, 'wildcard.calls == 3 (emit 3)');
  report(`emit ok ${EV_STARTED}`);
  expect(f.runtimeDrain(rt, 64, drained, err) === AVUI_STATUS_OK,
         'drain 3 == AVUI_STATUS_OK');
  expect(drained[0] >= 1, 'drained >= 1 (emit 3)');
  expect(exact.calls === 1, 'exact.calls == 1 (emit 3)');
  expect(prefix.calls === 1, 'prefix.calls == 1 (emit 3)');
  expect(exact.afterOff === 0, 'exact.after_off == 0');
  report('drain ok');

  expect(exact.calls === 1, 'exact.calls == 1 (final)');
  expect(prefix.calls === 1, 'prefix.calls == 1 (final)');
  expect(wildcard.calls === 3, 'wildcard.calls == 3 (final)');
  expect(exact.afterOff === 0, 'exact.after_off == 0 (final)');
  expect(exact.tokenOk && prefix.tokenOk && wildcard.tokenOk,
         'user_data tokens delivered verbatim to each callback');
  report(`counts ok exact=${exact.calls} prefix=${prefix.calls} wildcard=${wildcard.calls} after-off=${exact.afterOff}`);

  {
    /* Declared-thread accounting: the wildcard ran synchronously on the
     * calling thread at each emit; the exact and prefix subscriptions
     * ran at drain in the UI-thread role. */
    const calling = wildcard.calls;
    const ui = exact.calls + prefix.calls;
    expect(calling === 3, 'calling == 3');
    expect(ui === 2, 'ui == 2');
    report(`threads ok calling=${calling} ui=${ui}`);
  }

  f.appDestroy(app); app = 0n;
  f.runtimeDestroy(rt); rt = 0n;

  report('event bus ok');
}, cleanup);
