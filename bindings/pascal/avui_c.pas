unit avui_c;

{ Free Pascal binding of the avui_c C ABI facade (AVUI-ABI-001..010):
  * headers: cpp/include/avui/c/ - avui_c.h, error.h, export.h,
  *   runtime.h, version.h
  * symbol manifest: cpp/abi/avui_c_abi.json (23 functions, pure C surface)
  *
  * The C headers are the source of truth; every record below is a packed
  * record with explicit padding bytes so the field offsets match the C
  * structs exactly on LP64 (offsets verified against the headers with a
  * gcc offsetof probe; every pointer-sized field sits at an 8-byte
  * boundary, exactly where the C ABI puts it).
  *
  * The C headers export every function with default visibility and an empty
  * calling convention on 64-bit targets, so every binding here is cdecl.
  * FPC uppercases identifiers when it emits external symbols, so each
  * declaration carries an explicit `name '<c symbol>'` clause pinning the
  * exact lowercase C symbol. The `external 'avui_c'` library clause makes
  * the linker search for libavui_c.so on the -Fl path at link time; the
  * fpc-linked binary carries no rpath, so hosts must provide the staged
  * directory through LD_LIBRARY_PATH at run time.
  *
  * String contract (AVUI-ABI-004): every string crossing the ABI is a
  * pointer+length UTF-8 buffer; embedded NUL bytes are preserved, so
  * callers must never rely on null-terminated conventions. }

{$mode objfpc}{$H+}

interface

uses
  ctypes;

const
  { version.h: packed ABI version, major << 16 | minor }
  AVUI_C_ABI_MAJOR = 1;
  AVUI_C_ABI_MINOR = 0;
  AVUI_C_ABI_VERSION = (AVUI_C_ABI_MAJOR shl 16) or AVUI_C_ABI_MINOR;

  { error.h: avui_status }
  AVUI_STATUS_OK = 0;
  AVUI_STATUS_ERROR = 1;
  AVUI_STATUS_INVALID_ARGUMENT = 2;
  AVUI_STATUS_FATAL = 3;

  { error.h: avui_error_category ordinals }
  AVUI_ERROR_CATEGORY_RUNTIME = 0;
  AVUI_ERROR_CATEGORY_CONFIG = 1;
  AVUI_ERROR_CATEGORY_PROTOCOL = 2;
  AVUI_ERROR_CATEGORY_IO = 3;
  AVUI_ERROR_CATEGORY_CAPABILITY = 4;

  { runtime.h: input-mode bits negotiated at terminal acquisition }
  AVUI_INPUT_MODE_BRACKETED_PASTE = 1;
  AVUI_INPUT_MODE_FOCUS_EVENTS = 2;
  AVUI_INPUT_MODE_MOUSE_SGR1006 = 4;
  AVUI_INPUT_MODE_KITTY_KEYBOARD = 8;

  { runtime.h: avui_callback_thread ordinals }
  AVUI_CALLBACK_THREAD_UI = 0;
  AVUI_CALLBACK_THREAD_CALLING = 1;

  { Declared struct sizes on LP64, mirroring the C sizeof values; the
   * caller-visible `size` field gates which fields the callee touches. }
  AVUI_SIZEOF_ERROR = 80;
  AVUI_SIZEOF_RUNTIME_OPTIONS = 64;
  AVUI_SIZEOF_TERMINAL_OPTIONS = 40;
  AVUI_SIZEOF_EVENT_SUBSCRIPTION = 48;
  AVUI_SIZEOF_ERROR_CAUSE = 40;

type
  TAvuiStatus = cint32;

  { Opaque handles: pointers to incomplete C types. }
  TAvuiRuntimeHandle = type Pointer;
  TAvuiAppHandle = type Pointer;
  TAvuiSessionHandle = type Pointer;

  { Out-param pointer aliases for entry points whose C contract allows NULL. }
  PCuInt32 = ^cuint32;
  PCuInt64 = ^cuint64;

  { Callback trampolines (runtime.h); the library invokes them with the C
   * calling convention and borrowed length-bearing UTF-8 buffers. }
  TAvuiEventFn = procedure(user_data: Pointer; event_utf8: PAnsiChar;
    event_len: csize_t); cdecl;
  TAvuiLogFn = procedure(user_data: Pointer; level: cint32;
    message: PAnsiChar; message_len: csize_t); cdecl;

  { error.h: avui_error_t, sizeof = 80 }
  PAvuiError = ^TAvuiError;
  TAvuiError = packed record
    size: cuint32;             {  0 }
    code: cint32;               {  4 }
    category: cint32;            {  8 }
    retryable: cint32;           { 12 }
    message: PAnsiChar;          { 16 }
    message_len: csize_t;        { 24 }
    context_json: PAnsiChar;     { 32 }
    context_json_len: csize_t;   { 40 }
    fatal: cint32;               { 48 }
    pad0: array[0..3] of Byte;   { 52: aligns code_string to 56 }
    code_string: PAnsiChar;      { 56 }
    code_string_len: csize_t;    { 64 }
    internal_store: Pointer;     { 72: callee bookkeeping, never touch }
  end;

  { error.h: avui_error_cause_t, sizeof = 40 }
  PAvuiErrorCause = ^TAvuiErrorCause;
  TAvuiErrorCause = packed record
    size: cuint32;             {  0 }
    pad0: array[0..3] of Byte;   {  4: aligns cause_type to 8 }
    cause_type: PAnsiChar;       {  8 }
    type_len: csize_t;           { 16 }
    message: PAnsiChar;          { 24 }
    message_len: csize_t;        { 32 }
  end;

  { runtime.h: avui_runtime_options_t, sizeof = 64 }
  PAvuiRuntimeOptions = ^TAvuiRuntimeOptions;
  TAvuiRuntimeOptions = packed record
    size: cuint32;                    {  0 }
    pad0: array[0..3] of Byte;         {  4: aligns app_id to 8 }
    app_id: PAnsiChar;                  {  8: borrowed UTF-8 }
    app_id_len: csize_t;                { 16 }
    worker_threads: cuint32;            { 24 }
    worker_queue_capacity: cuint32;     { 28 }
    max_backend_events_per_cycle: cuint32; { 32 }
    pad1: array[0..3] of Byte;         { 36: aligns max_idle_wait_ms to 40 }
    max_idle_wait_ms: cint64;           { 40 }
    log_sink: TAvuiLogFn;                { 48 }
    log_user_data: Pointer;              { 56 }
  end;

  { runtime.h: avui_terminal_options_t, sizeof = 40 }
  PAvuiTerminalOptions = ^TAvuiTerminalOptions;
  TAvuiTerminalOptions = packed record
    size: cuint32;                       {  0 }
    input_mode_flags: cuint32;             {  4 }
    max_backend_events_per_cycle: cuint32; {  8 }
    pad0: array[0..3] of Byte;            { 12: aligns max_idle_wait_ms to 16 }
    max_idle_wait_ms: cint64;              { 16 }
    use_headless_backend: cuint32;         { 24 }
    headless_width: cuint32;               { 28 }
    headless_height: cuint32;              { 32 }
    pad1: array[0..3] of Byte;             { 36: C sizeof rounds up to 40 }
  end;

  { runtime.h: avui_event_subscription_t, sizeof = 48 }
  PAvuiEventSubscription = ^TAvuiEventSubscription;
  TAvuiEventSubscription = packed record
    size: cuint32;              {  0 }
    pad0: array[0..3] of Byte;   {  4: aligns pattern to 8 }
    pattern: PAnsiChar;           {  8: borrowed UTF-8 }
    pattern_len: csize_t;         { 16 }
    fn: TAvuiEventFn;             { 24 }
    user_data: Pointer;            { 32 }
    thread: cint32;               { 40: avui_callback_thread }
    pad1: array[0..3] of Byte;   { 44: C sizeof rounds up to 48 }
  end;

{ --- version.h --- }

function avui_abi_version: cuint32; cdecl;
  external 'avui_c' name 'avui_abi_version';

{ --- error.h --- }

function avui_alloc(size: csize_t): Pointer; cdecl;
  external 'avui_c' name 'avui_alloc';
procedure avui_free(ptr: Pointer); cdecl;
  external 'avui_c' name 'avui_free';
procedure avui_error_clear(err: PAvuiError); cdecl;
  external 'avui_c' name 'avui_error_clear';
function avui_error_copy(src: PAvuiError; dst: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_error_copy';
procedure avui_error_free_contents(err: PAvuiError); cdecl;
  external 'avui_c' name 'avui_error_free_contents';
function avui_error_cause_count(err: PAvuiError): cuint32; cdecl;
  external 'avui_c' name 'avui_error_cause_count';
function avui_error_cause(err: PAvuiError; index: cuint32;
  cause: PAvuiErrorCause): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_error_cause';

{ --- runtime.h: runtime lifecycle --- }

function avui_runtime_create(opts: PAvuiRuntimeOptions;
  var rt: TAvuiRuntimeHandle; err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_runtime_create';
procedure avui_runtime_destroy(rt: TAvuiRuntimeHandle); cdecl;
  external 'avui_c' name 'avui_runtime_destroy';
function avui_runtime_app_id_copy(rt: TAvuiRuntimeHandle;
  var out_ptr: PAnsiChar; var out_len: csize_t;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_runtime_app_id_copy';
function avui_runtime_request_shutdown(rt: TAvuiRuntimeHandle;
  reason: PAnsiChar; reason_len: csize_t;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_runtime_request_shutdown';
function avui_runtime_drain(rt: TAvuiRuntimeHandle; max_messages: cuint32;
  out_drained: PCuInt32; err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_runtime_drain';

{ --- runtime.h: application handle --- }

function avui_runtime_app(rt: TAvuiRuntimeHandle;
  var app: TAvuiAppHandle; err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_runtime_app';
procedure avui_app_destroy(app: TAvuiAppHandle); cdecl;
  external 'avui_c' name 'avui_app_destroy';

{ --- runtime.h: event subscriptions --- }

function avui_on_event(app: TAvuiAppHandle; pattern: PAnsiChar;
  pattern_len: csize_t; fn: TAvuiEventFn; user_data: Pointer;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_on_event';
function avui_on_event_ex(app: TAvuiAppHandle;
  subscription: PAvuiEventSubscription; out_id: PCuInt64;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_on_event_ex';
function avui_off_event(app: TAvuiAppHandle; fn: TAvuiEventFn;
  user_data: Pointer; err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_off_event';
function avui_app_emit_event(app: TAvuiAppHandle; event_utf8: PAnsiChar;
  event_len: csize_t; err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_app_emit_event';

{ --- runtime.h: terminal session --- }

function avui_terminal_acquire(rt: TAvuiRuntimeHandle;
  opts: PAvuiTerminalOptions; var session: TAvuiSessionHandle;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_terminal_acquire';
function avui_session_resize(s: TAvuiSessionHandle; cols: cuint32;
  rows: cuint32; out_cols: PCuInt32; out_rows: PCuInt32;
  err: PAvuiError): TAvuiStatus; cdecl;
  external 'avui_c' name 'avui_session_resize';
procedure avui_session_release(s: TAvuiSessionHandle); cdecl;
  external 'avui_c' name 'avui_session_release';
procedure avui_session_destroy(s: TAvuiSessionHandle); cdecl;
  external 'avui_c' name 'avui_session_destroy';

{ Pascal has no initializer macros; these replicate the AVUI_*_INIT
  * defaults from runtime.h and error.h exactly: zero/NULL everywhere
  * except `size` (the caller's sizeof) and max_idle_wait_ms = -1
  * (negative selects the documented default) on the two options structs. }

procedure AvuiErrorInit(var err: TAvuiError);
procedure AvuiErrorCauseInit(var cause: TAvuiErrorCause);
procedure AvuiRuntimeOptionsInit(var opts: TAvuiRuntimeOptions);
procedure AvuiTerminalOptionsInit(var opts: TAvuiTerminalOptions);
procedure AvuiEventSubscriptionInit(var sub: TAvuiEventSubscription);

implementation

procedure AvuiErrorInit(var err: TAvuiError);
begin
  FillChar(err, SizeOf(err), 0);
  err.size := SizeOf(err);
end;

procedure AvuiErrorCauseInit(var cause: TAvuiErrorCause);
begin
  FillChar(cause, SizeOf(cause), 0);
  cause.size := SizeOf(cause);
end;

procedure AvuiRuntimeOptionsInit(var opts: TAvuiRuntimeOptions);
begin
  FillChar(opts, SizeOf(opts), 0);
  opts.size := SizeOf(opts);
  opts.max_idle_wait_ms := -1;
end;

procedure AvuiTerminalOptionsInit(var opts: TAvuiTerminalOptions);
begin
  FillChar(opts, SizeOf(opts), 0);
  opts.size := SizeOf(opts);
  opts.max_idle_wait_ms := -1;
end;

procedure AvuiEventSubscriptionInit(var sub: TAvuiEventSubscription);
begin
  FillChar(sub, SizeOf(sub), 0);
  sub.size := SizeOf(sub);
end;

end.
