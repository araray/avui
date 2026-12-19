program diagnostics;

{ avui_c embedding example 05 of 05: diagnostics (AVUI-ABI-001..009).
  *
  * Attaches a host log sink at runtime creation and reports the record
  * count the runtime actually emits (this example opens no terminal
  * session, and the runtime logs only terminal acquisition, so the
  * observed count is zero), requests a lane-0 shutdown with a reason,
  * then exercises PARENT-FIRST destruction: the runtime is destroyed
  * while the borrowed app handle is still live, and every later use of
  * that handle fails with the structured abi.handle_detached error. }

{$mode objfpc}{$H+}

uses
  ctypes, avui_c;

type
  PLogState = ^TLogState;
  TLogState = record
    records: cuint32;
  end;

var
  Failures: Integer = 0;

procedure Check(cond: Boolean; const what: AnsiString);
begin
  if not cond then
  begin
    WriteLn(StdErr, 'FAIL diagnostics: ', what);
    Inc(Failures);
  end;
end;

function BufToStr(p: PAnsiChar; len: csize_t): AnsiString;
begin
  SetLength(Result, PtrInt(len));
  if len > 0 then
    Move(p^, Result[1], PtrInt(len));
end;

procedure on_log(user_data: Pointer; level: cint32; message: PAnsiChar;
  message_len: csize_t); cdecl;
var
  state: PLogState;
begin
  state := PLogState(user_data);
  Inc(state^.records);
end;

const
  APP_ID = 'avui-examples/diagnostics';
  SHUTDOWN_REASON = 'demo.complete';
  ORPHAN_EVENT = 'demo.orphan';
  DETACHED_CODE = 'abi.handle_detached';

var
  opts: TAvuiRuntimeOptions;
  err: TAvuiError;
  logs: TLogState;
  rt: TAvuiRuntimeHandle;
  app: TAvuiAppHandle;

begin
  AvuiRuntimeOptionsInit(opts);
  opts.app_id := PAnsiChar(APP_ID);
  opts.app_id_len := csize_t(Length(APP_ID));
  opts.log_sink := @on_log;
  opts.log_user_data := @logs;
  logs.records := 0;
  AvuiErrorInit(err);
  rt := nil;
  app := nil;

  WriteLn('avui diagnostics');

  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_OK,
    'avui_runtime_create');
  Check(rt <> nil, 'runtime handle non-null');
  Check(logs.records = 0, 'fresh runtime logs nothing');
  WriteLn('log ok sink-attached records=', logs.records);

  Check(avui_runtime_request_shutdown(rt, PAnsiChar(SHUTDOWN_REASON),
    csize_t(Length(SHUTDOWN_REASON)), @err) = AVUI_STATUS_OK,
    'avui_runtime_request_shutdown');
  WriteLn('shutdown ok reason=', SHUTDOWN_REASON);

  { Parent-first destruction: the app handle stays live across it. }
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
  WriteLn('runtime ok destroyed parent-first');
  WriteLn('app ok detached error=', DETACHED_CODE);
  avui_app_destroy(app); { safe on the detached handle }

  if Failures <> 0 then
  begin
    WriteLn(StdErr, Failures, ' diagnostics check(s) failed');
    Halt(1);
  end;
  WriteLn('diagnostics ok');
  Halt(0);
end.
