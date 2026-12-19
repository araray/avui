/* avui_c embedding example 03 of 05: headless terminal
 * (AVUI-ABI-006; terminal-session lifecycle of AVUI-ABI-002/003).
 *
 * TypeScript port of bindings/c/examples/03_headless_terminal.c against
 * the same staged libavui_c.so via node:ffi. Acquires the deterministic
 * in-memory headless backend at an explicit size with an explicit
 * input-mode bit set, proves the busy-runtime double-acquisition
 * failure (structured "terminal.already_acquired"), then exercises
 * release idempotency, re-acquisition after release (fresh
 * application lifecycle), host-driven resize with the effective size
 * reported back, and the exactly-once session destruction, ending
 * child-before-parent.
 */
import {
  AVUI_INPUT_MODE_BRACKETED_PASTE, AVUI_INPUT_MODE_FOCUS_EVENTS,
  AVUI_INPUT_MODE_MOUSE_SGR1006, AVUI_STATUS_ERROR,
  AVUI_STATUS_INVALID_ARGUMENT, AVUI_STATUS_OK,
  errorCodeString, expect, f, isNull, newError, newRuntimeOptions,
  newTerminalOptions, out32, out64, report, runExample, strPtr,
  terminalOptionsFlags, terminalOptionsHeight, terminalOptionsWidth,
} from '../avui_ffi.ts';

const APP_ID = 'avui-examples/headless-terminal';

let err = 0n;
let opts = 0n;
let appId = 0n;
let term = 0n;
let rt = 0n;
let session = 0n;

function cleanup(): void {
  f.sessionDestroy(session); session = 0n; /* NULL-safe release+destroy */
  f.runtimeDestroy(rt); rt = 0n;
  f.free(term); term = 0n;
  f.free(appId); appId = 0n;
  f.free(opts); opts = 0n;
  f.free(err); err = 0n;
}

runExample('03_headless_terminal', (): void => {
  report('avui headless terminal');

  err = newError();
  appId = strPtr(APP_ID);
  opts = newRuntimeOptions(appId, BigInt(Buffer.byteLength(APP_ID)));
  const rtOut = out64();
  expect(f.runtimeCreate(opts, rtOut, err) === AVUI_STATUS_OK,
         'avui_runtime_create(&opts, &rt, &err) == AVUI_STATUS_OK');
  rt = rtOut[0];
  expect(!isNull(rt), 'rt != NULL');

  const flags = AVUI_INPUT_MODE_BRACKETED_PASTE
             | AVUI_INPUT_MODE_FOCUS_EVENTS
             | AVUI_INPUT_MODE_MOUSE_SGR1006;
  expect(flags === 7, 'term.input_mode_flags == 7u');
  term = newTerminalOptions(flags, 1, 120, 30);
  const sOut = out64();
  expect(f.terminalAcquire(rt, term, sOut, err) === AVUI_STATUS_OK,
         'avui_terminal_acquire(rt, &term, &session, &err) == AVUI_STATUS_OK');
  session = sOut[0];
  expect(!isNull(session), 'session != NULL');
  const width = terminalOptionsWidth(term);
  const height = terminalOptionsHeight(term);
  expect(width === 120 && height === 30, 'headless size fields read back');
  report(`session ok acquired ${width}x${height} headless`);

  const requested = terminalOptionsFlags(term);
  expect(requested === 7, 'flags field reads back as requested');
  report(`flags ok requested=${requested}`);

  /* A second acquisition on the busy runtime fails structured. */
  const second = out64();
  expect(f.terminalAcquire(rt, term, second, err) === AVUI_STATUS_ERROR,
         'second avui_terminal_acquire == AVUI_STATUS_ERROR');
  expect(isNull(second[0]), 'second == NULL');
  expect(errorCodeString(err) === 'terminal.already_acquired',
         'err.code_string == "terminal.already_acquired"');
  report('double-acquire ok error=terminal.already_acquired');

  /* Release is idempotent and NULL-safe; the handle stays valid for
   * avui_session_destroy. */
  expect(!isNull(session), 'session != NULL before release');
  f.sessionRelease(session);
  report('release ok');
  f.sessionRelease(session);
  report('release ok idempotent');

  /* Re-acquisition after release starts a fresh application lifecycle
   * (the released lifecycle stays terminated). */
  const again = out64();
  expect(f.terminalAcquire(rt, term, again, err) === AVUI_STATUS_OK,
         'avui_terminal_acquire(rt, &term, &session, &err) == AVUI_STATUS_OK');
  session = again[0];
  expect(!isNull(session), 'session != NULL');
  report('re-acquire ok after release');

  /* Host-driven resize through the session's backend, reported back. */
  const cols = out32();
  const rows = out32();
  expect(f.sessionResize(session, 100, 30, cols, rows, err) === AVUI_STATUS_OK,
         'avui_session_resize(session, 100, 30, &cols, &rows, &err) == AVUI_STATUS_OK');
  expect(cols[0] === 100 && rows[0] === 30, 'cols == 100u && rows == 30u');
  report(`resize ok ${cols[0]}x${rows[0]} reported`);

  expect(f.sessionResize(session, 0, 30, cols, rows, err)
         === AVUI_STATUS_INVALID_ARGUMENT,
         'avui_session_resize(session, 0, 30, &cols, &rows, &err) == AVUI_STATUS_INVALID_ARGUMENT');
  report('resize zero rejected invalid-argument');

  f.sessionRelease(session);
  report('release ok re-acquired');

  expect(f.sessionResize(session, 100, 30, cols, rows, err) === AVUI_STATUS_ERROR,
         'avui_session_resize(session, 100, 30, &cols, &rows, &err) == AVUI_STATUS_ERROR');
  expect(errorCodeString(err) === 'terminal.not_acquired',
         'err.code_string == "terminal.not_acquired"');
  report('resize released rejected terminal.not_acquired');

  f.sessionDestroy(session); session = 0n;
  report('destroy ok session re-acquired');

  f.runtimeDestroy(rt); rt = 0n;

  report('headless terminal ok');
}, cleanup);
