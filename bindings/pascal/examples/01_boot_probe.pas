program boot_probe;

{ avui_c embedding example 01 of 05: boot probe (AVUI-ABI-001..009).
  *
  * Probes the boot path a binding touches first: the packed ABI version and
  * header/library compatibility, runtime creation with an explicit
  * application id, the owned app-id round trip (extra NUL terminator,
  * byte equality over the length), the fresh runtime's empty-queue
  * drain, and parent-first destruction - the live app handle is verified
  * to detach before the destroy line is claimed.
  *
  * Pascal notes: every "ok" line is assert-backed by Check() against
  * real return values; string arguments cross the ABI as pointer+length
  * (Length() of an AnsiString is its byte length); output is fixed
  * ASCII with no locale- or time-dependent formatting. }

{$mode objfpc}{$H+}

uses
  ctypes, avui_c;

var
  Failures: Integer = 0;

procedure Check(cond: Boolean; const what: AnsiString);
begin
  if not cond then
  begin
    WriteLn(StdErr, 'FAIL boot_probe: ', what);
    Inc(Failures);
  end;
end;

{ Bytes-to-string over an explicit length: embedded NULs would be preserved,
  * so this never relies on null-terminated conventions. }
function BufToStr(p: PAnsiChar; len: csize_t): AnsiString;
begin
  SetLength(Result, PtrInt(len));
  if len > 0 then
    Move(p^, Result[1], PtrInt(len));
end;

function BytesEqual(p1, p2: PAnsiChar; len: csize_t): Boolean;
var
  i: PtrInt;
begin
  Result := True;
  for i := 0 to PtrInt(len) - 1 do
    if (p1 + i)^ <> (p2 + i)^ then
      Exit(False);
end;

const
  APP_ID = 'avui-examples/boot-probe';
  ORPHAN_EVENT = 'boot.orphan';
  DETACHED_CODE = 'abi.handle_detached';

var
  opts: TAvuiRuntimeOptions;
  err: TAvuiError;
  rt: TAvuiRuntimeHandle;
  app: TAvuiAppHandle;
  id: PAnsiChar;
  id_len: csize_t;
  drained: cuint32;
  packed_version: cuint32;
  major, minor: cuint32;

begin
  AvuiRuntimeOptionsInit(opts);
  opts.app_id := PAnsiChar(APP_ID);
  opts.app_id_len := csize_t(Length(APP_ID));
  AvuiErrorInit(err);
  rt := nil;
  app := nil;
  id := nil;
  id_len := 0;
  drained := 0;
  packed_version := avui_abi_version;
  major := packed_version shr 16;
  minor := packed_version and $FFFF;

  WriteLn('avui boot probe');

  Check(packed_version = AVUI_C_ABI_VERSION, 'packed version matches header');
  Check(packed_version = 65536, 'packed version is 65536');
  Check(major = AVUI_C_ABI_MAJOR, 'major matches header');
  Check(minor = AVUI_C_ABI_MINOR, 'minor matches header');
  WriteLn('abi ok packed=', packed_version, ' major=', major, ' minor=', minor);

  { The loaded library reports the same major/minor as the unit this
    consumer compiled against, so the two are binary-compatible. }
  WriteLn('compatibility ok runtime=', major, '.', minor);

  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_OK,
    'avui_runtime_create');
  Check(rt <> nil, 'runtime handle non-null');
  WriteLn('runtime ok created');

  Check(avui_runtime_app_id_copy(rt, id, id_len, @err) = AVUI_STATUS_OK,
    'avui_runtime_app_id_copy');
  Check(id <> nil, 'owned id buffer non-null');
  Check(id_len = csize_t(Length(APP_ID)), 'id length roundtrip');
  Check(BytesEqual(id, PAnsiChar(APP_ID), id_len), 'id bytes roundtrip');
  Check((id + PtrInt(id_len))^ = #0, 'extra NUL terminator, not in len');
  WriteLn('app-id ok roundtrip ', BufToStr(id, id_len));
  avui_free(id);

  Check(avui_runtime_drain(rt, 64, @drained, @err) = AVUI_STATUS_OK,
    'avui_runtime_drain');
  Check(drained = 0, 'fresh runtime drains zero messages');
  WriteLn('drain ok messages=', drained);

  { Parent-first destruction: borrow the app handle while the runtime is
    live, destroy the runtime, then verify (silently) that every use of
    the orphaned handle fails with the structured detach error. }
  Check(avui_runtime_app(rt, app, @err) = AVUI_STATUS_OK,
    'avui_runtime_app');
  Check(app <> nil, 'app handle non-null');
  avui_runtime_destroy(rt);
  Check(avui_app_emit_event(app, PAnsiChar(ORPHAN_EVENT),
    csize_t(Length(ORPHAN_EVENT)), @err) = AVUI_STATUS_ERROR,
    'emit on orphaned handle fails');
  Check(err.code_string <> nil, 'detach code_string present');
  Check(err.code_string_len = csize_t(Length(DETACHED_CODE)),
    'detach code_string length');
  Check(BufToStr(err.code_string, err.code_string_len) = DETACHED_CODE,
    'detach code_string value');
  WriteLn('runtime ok destroyed');
  avui_app_destroy(app);

  if Failures <> 0 then
  begin
    WriteLn(StdErr, Failures, ' boot-probe check(s) failed');
    Halt(1);
  end;
  WriteLn('boot probe ok');
  Halt(0);
end.
