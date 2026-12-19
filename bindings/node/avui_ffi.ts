/* Shared node:ffi surface for the avui_c embedding examples (AVUI-ABI-001…010).
 *
 * Loads the staged libavui_c.so (bindings/.native; the library's $ORIGIN
 * runpath resolves the sibling core libraries) and binds the full
 * 23-function manifest of cpp/abi/avui_c_abi.json.
 *
 * node:ffi has no malloc, so every struct that must outlive the call that
 * reads it is allocated with the ABI's own avui_alloc()/avui_free() pair
 * and filled field by field with the ffi.set* helpers, at the x86-64 SysV
 * offsets derived from the header field order in cpp/include/avui/c/*.h:
 *
 *   avui_error_t             size 80   size@0 code@4 category@8
 *                           retryable@12 message@16 message_len@24
 *                           context_json@32 context_json_len@40 fatal@48
 *                           code_string@56 code_string_len@64
 *                           internal_store@72
 *   avui_runtime_options_t   size 64   size@0 app_id@8 app_id_len@16
 *                           worker_threads@24 worker_queue_capacity@28
 *                           max_backend_events_per_cycle@32
 *                           max_idle_wait_ms@40 log_sink@48 log_user_data@56
 *   avui_terminal_options_t  size 40   size@0 input_mode_flags@4
 *                           max_backend_events_per_cycle@8
 *                           max_idle_wait_ms@16 use_headless_backend@24
 *                           headless_width@28 headless_height@32
 *   avui_event_subscription_t size 48   size@0 pattern@8 pattern_len@16
 *                           fn@24 user_data@32 thread@40
 *
 * The AVUI_*_OPTIONS_INIT macro defaults (zeroed fields plus
 * max_idle_wait_ms = -1) are replicated by the new* constructors below,
 * since TypeScript has no preprocessor macros.
 *
 * String rule of this binding: JS strings are fine for direct const char*
 * arguments (node:ffi makes a temporary NUL-terminated UTF-8 copy for
 * the call), but a string that lives in a struct field or carries an
 * embedded NUL is first copied into avui_alloc'd memory via strPtr()/
 * bytesPtr(), because the temporary-copy conversion applies only to
 * direct arguments.
 */
import ffi from 'node:ffi';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

/* --- frozen ABI constants (cpp/include/avui/c/*.h) --- */

export const AVUI_STATUS_OK = 0;
export const AVUI_STATUS_ERROR = 1;
export const AVUI_STATUS_INVALID_ARGUMENT = 2;
export const AVUI_STATUS_FATAL = 3;

export const AVUI_ERROR_CATEGORY_RUNTIME = 0;

export const AVUI_CALLBACK_THREAD_UI = 0;
export const AVUI_CALLBACK_THREAD_CALLING = 1;

export const AVUI_INPUT_MODE_BRACKETED_PASTE = 1 << 0;
export const AVUI_INPUT_MODE_FOCUS_EVENTS = 1 << 1;
export const AVUI_INPUT_MODE_MOUSE_SGR1006 = 1 << 2;
export const AVUI_INPUT_MODE_KITTY_KEYBOARD = 1 << 3;

export const AVUI_C_ABI_MAJOR = 1;
export const AVUI_C_ABI_MINOR = 0;
export const AVUI_C_ABI_VERSION = (AVUI_C_ABI_MAJOR << 16) | AVUI_C_ABI_MINOR;

/* Struct sizes as sizeof() reports them on x86-64 (see header comment). */
export const AVUI_ERROR_T_SIZE = 80;
export const AVUI_RUNTIME_OPTIONS_T_SIZE = 64;
export const AVUI_TERMINAL_OPTIONS_T_SIZE = 40;
export const AVUI_EVENT_SUBSCRIPTION_T_SIZE = 48;

/* --- library load and the 23-function manifest --- */

const here = dirname(fileURLToPath(import.meta.url));
const SO_PATH = join(here, '..', '.native', 'libavui_c.so');
const lib = new ffi.DynamicLibrary(SO_PATH);

type Sig = { return?: string; arguments?: string[] };

function bind(name: string, sig: Sig): (...args: unknown[]) => unknown {
  return lib.getFunction(name, {
    return: sig.return ?? 'void',
    arguments: sig.arguments ?? [],
  }) as (...args: unknown[]) => unknown;
}

export const f = {
  /* avui/c/version.h */
  abiVersion: bind('avui_abi_version', { return: 'uint32' }),
  /* avui/c/error.h */
  alloc: bind('avui_alloc', { return: 'pointer', arguments: ['uint64'] }),
  free: bind('avui_free', { arguments: ['pointer'] }),
  errorClear: bind('avui_error_clear', { arguments: ['pointer'] }),
  errorCopy: bind('avui_error_copy', { return: 'int32', arguments: ['pointer', 'pointer'] }),
  errorFreeContents: bind('avui_error_free_contents', { arguments: ['pointer'] }),
  errorCauseCount: bind('avui_error_cause_count', { return: 'uint32', arguments: ['pointer'] }),
  errorCause: bind('avui_error_cause', { return: 'int32', arguments: ['pointer', 'uint32', 'pointer'] }),
  /* avui/c/runtime.h */
  runtimeCreate: bind('avui_runtime_create', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer'] }),
  runtimeDestroy: bind('avui_runtime_destroy', { arguments: ['pointer'] }),
  runtimeAppIdCopy: bind('avui_runtime_app_id_copy', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer', 'pointer'] }),
  runtimeRequestShutdown: bind('avui_runtime_request_shutdown', { return: 'int32', arguments: ['pointer', 'string', 'uint64', 'pointer'] }),
  runtimeDrain: bind('avui_runtime_drain', { return: 'int32', arguments: ['pointer', 'uint32', 'pointer', 'pointer'] }),
  runtimeApp: bind('avui_runtime_app', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer'] }),
  appDestroy: bind('avui_app_destroy', { arguments: ['pointer'] }),
  onEvent: bind('avui_on_event', { return: 'int32', arguments: ['pointer', 'string', 'uint64', 'pointer', 'pointer', 'pointer'] }),
  onEventEx: bind('avui_on_event_ex', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer', 'pointer'] }),
  offEvent: bind('avui_off_event', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer', 'pointer'] }),
  appEmitEvent: bind('avui_app_emit_event', { return: 'int32', arguments: ['pointer', 'string', 'uint64', 'pointer'] }),
  terminalAcquire: bind('avui_terminal_acquire', { return: 'int32', arguments: ['pointer', 'pointer', 'pointer', 'pointer'] }),
  sessionResize: bind('avui_session_resize', { return: 'int32', arguments: ['pointer', 'uint32', 'uint32', 'pointer', 'pointer', 'pointer'] }),
  sessionRelease: bind('avui_session_release', { arguments: ['pointer'] }),
  sessionDestroy: bind('avui_session_destroy', { arguments: ['pointer'] }),
} as Record<string, (...args: unknown[]) => unknown> as {
  abiVersion: () => number;
  alloc: (size: bigint) => bigint;
  free: (ptr: bigint) => void;
  errorClear: (err: bigint) => void;
  errorCopy: (src: bigint, dst: bigint) => number;
  errorFreeContents: (err: bigint) => void;
  errorCauseCount: (err: bigint) => number;
  errorCause: (err: bigint, index: number, out: unknown) => number;
  runtimeCreate: (opts: bigint, out: unknown, err: bigint) => number;
  runtimeDestroy: (rt: bigint) => void;
  runtimeAppIdCopy: (rt: bigint, outPtr: unknown, outLen: unknown, err: bigint) => number;
  runtimeRequestShutdown: (rt: bigint, reason: string, reasonLen: bigint, err: bigint) => number;
  runtimeDrain: (rt: bigint, maxMessages: number, outDrained: unknown, err: bigint) => number;
  runtimeApp: (rt: bigint, out: unknown, err: bigint) => number;
  appDestroy: (app: bigint) => void;
  onEvent: (app: bigint, pattern: string, patternLen: bigint, fn: bigint, userData: bigint, err: bigint) => number;
  onEventEx: (app: bigint, sub: bigint, outId: unknown, err: bigint) => number;
  offEvent: (app: bigint, fn: bigint, userData: bigint, err: bigint) => number;
  appEmitEvent: (app: bigint, event: string, eventLen: bigint, err: bigint) => number;
  terminalAcquire: (rt: bigint, opts: bigint, out: unknown, err: bigint) => number;
  sessionResize: (s: bigint, cols: number, rows: number, outCols: unknown, outRows: unknown, err: bigint) => number;
  sessionRelease: (s: bigint) => void;
  sessionDestroy: (s: bigint) => void;
};

/* --- memory helpers (native blocks come from the ABI's own allocator) --- */

export function allocBytes(n: number): bigint {
  return f.alloc(BigInt(n));
}

/* avui_alloc'd memory is uninitialized: zero it in 8-byte strides,
 * over-allocating to a multiple of 8 so the final stride never writes
 * past the block. */
export function zalloc(n: number): bigint {
  const rounded = Math.ceil(n / 8) * 8;
  const p = allocBytes(rounded);
  for (let off = 0; off < rounded; off += 8) ffi.setInt64(p, off, 0n);
  return p;
}

/* NUL-terminated UTF-8 copy in avui_alloc'd memory, for struct fields. */
export function strPtr(s: string): bigint {
  const p = allocBytes(Buffer.byteLength(s) + 1);
  ffi.exportString(s, p, Buffer.byteLength(s) + 1);
  return p;
}

/* Raw-byte copy (embedded NULs preserved), for struct fields. */
export function bytesPtr(bytes: Buffer): bigint {
  const p = allocBytes(bytes.length);
  ffi.exportBuffer(bytes, p, bytes.length);
  return p;
}

export function writeBytes(p: bigint, bytes: Buffer): void {
  ffi.exportBuffer(bytes, p, bytes.length);
}

export function readBytes(p: bigint, len: number): Buffer {
  return ffi.toBuffer(p, len);
}

export function isNull(p: bigint | number | null | undefined): boolean {
  return p === null || p === undefined || p === 0n || p === 0;
}

/* Out-parameter slots: typed arrays double as native pointers for the call
 * and are read back directly as JS values afterwards. */
export function out64(): BigInt64Array {
  return new BigInt64Array(1);
}

export function out32(): Uint32Array {
  return new Uint32Array(1);
}

/* --- struct constructors (replicate the AVUI_*_INIT defaults) --- */

/* AVUI_ERROR_INIT */
export function newError(): bigint {
  const p = zalloc(AVUI_ERROR_T_SIZE);
  ffi.setUint32(p, 0, AVUI_ERROR_T_SIZE);
  return p;
}

/* AVUI_RUNTIME_OPTIONS_INIT, then app_id (+ optional log sink). */
export function newRuntimeOptions(appIdPtr: bigint, appIdLen: bigint,
                                 logSink?: bigint, logUserData?: bigint): bigint {
  const p = zalloc(AVUI_RUNTIME_OPTIONS_T_SIZE);
  ffi.setUint32(p, 0, AVUI_RUNTIME_OPTIONS_T_SIZE);
  ffi.setInt64(p, 8, appIdPtr);
  ffi.setInt64(p, 16, appIdLen);
  ffi.setInt64(p, 40, -1n); /* max_idle_wait_ms: negative -> default */
  ffi.setInt64(p, 48, logSink ?? 0n);
  ffi.setInt64(p, 56, logUserData ?? 0n);
  return p;
}

/* AVUI_TERMINAL_OPTIONS_INIT, then the headless acquisition fields. */
export function newTerminalOptions(inputModeFlags: number, useHeadless: number,
                                   width: number, height: number): bigint {
  const p = zalloc(AVUI_TERMINAL_OPTIONS_T_SIZE);
  ffi.setUint32(p, 0, AVUI_TERMINAL_OPTIONS_T_SIZE);
  ffi.setUint32(p, 4, inputModeFlags);
  ffi.setInt64(p, 16, -1n); /* max_idle_wait_ms: negative -> inherit */
  ffi.setUint32(p, 24, useHeadless);
  ffi.setUint32(p, 28, width);
  ffi.setUint32(p, 32, height);
  return p;
}

export function terminalOptionsFlags(p: bigint): number { return ffi.getUint32(p, 4); }
export function terminalOptionsWidth(p: bigint): number { return ffi.getUint32(p, 28); }
export function terminalOptionsHeight(p: bigint): number { return ffi.getUint32(p, 32); }

/* AVUI_EVENT_SUBSCRIPTION_INIT, then pattern, callback, user_data, thread. */
export function newEventSubscription(patternPtr: bigint, patternLen: bigint,
                                    fn: bigint, userData: bigint,
                                    thread: number): bigint {
  const p = zalloc(AVUI_EVENT_SUBSCRIPTION_T_SIZE);
  ffi.setUint32(p, 0, AVUI_EVENT_SUBSCRIPTION_T_SIZE);
  ffi.setInt64(p, 8, patternPtr);
  ffi.setInt64(p, 16, patternLen);
  ffi.setInt64(p, 24, fn);
  ffi.setInt64(p, 32, userData);
  ffi.setUint32(p, 40, thread);
  return p;
}

/* --- avui_error_t field readers --- */

export function errorCode(e: bigint): number { return ffi.getUint32(e, 4); }
export function errorCategory(e: bigint): number { return ffi.getUint32(e, 8); }
export function errorMessagePtr(e: bigint): bigint { return ffi.getInt64(e, 16); }
export function errorCodeStringPtr(e: bigint): bigint { return ffi.getInt64(e, 56); }
export function errorInternalStorePtr(e: bigint): bigint { return ffi.getInt64(e, 72); }

export function errorCodeString(e: bigint): string | null {
  const p = errorCodeStringPtr(e);
  if (isNull(p)) return null;
  return readBytes(p, Number(ffi.getInt64(e, 64))).toString('utf8');
}

/* --- callback registration (JS function kept alive while the library is
 * open; callbacks must not throw and must not return promises) --- */

export type EventCallback = (userData: bigint, eventUtf8: bigint, eventLen: bigint) => void;
export type LogCallback = (userData: bigint, level: number, message: bigint, messageLen: bigint) => void;

export function registerEventCallback(fn: EventCallback): bigint {
  return lib.registerCallback({ arguments: ['pointer', 'pointer', 'uint64'], return: 'void' }, fn);
}

export function registerLogCallback(fn: LogCallback): bigint {
  return lib.registerCallback({ arguments: ['pointer', 'int32', 'pointer', 'uint64'], return: 'void' }, fn);
}

/* --- per-example check harness ---
 *
 * A failed check aborts the flow before its "ok" line can print (so stdout
 * never carries a false claim), jumps to cleanup, and exits nonzero. */

export class CheckFailed extends Error {}

export function expect(cond: boolean, label: string): void {
  if (!cond) throw new CheckFailed(label);
}

export function report(line: string): void {
  process.stdout.write(line + '\n');
}

export function runExample(name: string, body: () => void, cleanup: () => void): void {
  let passed = true;
  try {
    body();
  } catch (e) {
    passed = false;
    const msg = e instanceof Error ? e.message : String(e);
    process.stderr.write(`${name}: FAIL ${msg}\n`);
  } finally {
    cleanup();
  }
  process.exitCode = passed ? 0 : 1;
}
