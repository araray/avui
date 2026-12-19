program headless_terminal;

{ avui_c embedding example 03 of 05: headless terminal
  * (AVUI-ABI-006; terminal-session lifecycle of AVUI-ABI-002/003).
  *
  * Acquires the deterministic in-memory headless backend at an explicit
  * size with an explicit input-mode bit set, proves the busy-runtime
  * double-acquisition failure (structured "terminal.already_acquired"),
  * then exercises release idempotency, re-acquisition after release
  * (fresh application lifecycle), host-driven resize with the effective
  * size reported back, and the exactly-once session destruction, ending
  * child-before-parent. }

{$mode objfpc}{$H+}

uses
  ctypes, avui_c;

var
  Failures: Integer = 0;

procedure Check(cond: Boolean; const what: AnsiString);
begin
  if not cond then
  begin
    WriteLn(StdErr, 'FAIL headless_terminal: ', what);
    Inc(Failures);
  end;
end;

function BufToStr(p: PAnsiChar; len: csize_t): AnsiString;
begin
  SetLength(Result, PtrInt(len));
  if len > 0 then
    Move(p^, Result[1], PtrInt(len));
end;

const
  APP_ID = 'avui-examples/headless-terminal';
  ALREADY_ACQUIRED_CODE = 'terminal.already_acquired';
  NOT_ACQUIRED_CODE = 'terminal.not_acquired';

var
  opts: TAvuiRuntimeOptions;
  term: TAvuiTerminalOptions;
  err: TAvuiError;
  rt: TAvuiRuntimeHandle;
  session, second: TAvuiSessionHandle;
  cols, rows: cuint32;

begin
  AvuiRuntimeOptionsInit(opts);
  opts.app_id := PAnsiChar(APP_ID);
  opts.app_id_len := csize_t(Length(APP_ID));
  AvuiTerminalOptionsInit(term);
  AvuiErrorInit(err);
  rt := nil;
  session := nil;
  second := nil;

  WriteLn('avui headless terminal');

  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_OK,
    'avui_runtime_create');
  Check(rt <> nil, 'runtime handle non-null');

  term.use_headless_backend := 1;
  term.headless_width := 120;
  term.headless_height := 30;
  term.input_mode_flags := AVUI_INPUT_MODE_BRACKETED_PASTE
    or AVUI_INPUT_MODE_FOCUS_EVENTS or AVUI_INPUT_MODE_MOUSE_SGR1006;
  Check(term.input_mode_flags = 7, 'requested input-mode bits are 7');
  Check(avui_terminal_acquire(rt, @term, session, @err) = AVUI_STATUS_OK,
    'avui_terminal_acquire');
  Check(session <> nil, 'session handle non-null');
  WriteLn('session ok acquired ', term.headless_width, 'x',
    term.headless_height, ' headless');

  WriteLn('flags ok requested=', term.input_mode_flags);

  { A second acquisition on the busy runtime fails structured. }
  Check(avui_terminal_acquire(rt, @term, second, @err) = AVUI_STATUS_ERROR,
    'double acquire fails');
  Check(second = nil, 'no second session handle');
  Check(err.code_string <> nil, 'already_acquired code_string present');
  Check(err.code_string_len = csize_t(Length(ALREADY_ACQUIRED_CODE)),
    'already_acquired code_string length');
  Check(BufToStr(err.code_string, err.code_string_len) = ALREADY_ACQUIRED_CODE,
    'already_acquired code_string value');
  WriteLn('double-acquire ok error=terminal.already_acquired');

  { Release is idempotent and NULL-safe; the handle stays valid for
    avui_session_destroy. }
  Check(session <> nil, 'session still live before release');
  avui_session_release(session);
  WriteLn('release ok');
  avui_session_release(session);
  WriteLn('release ok idempotent');

  { Re-acquisition after release starts a fresh application lifecycle
    (the released lifecycle stays terminated). }
  Check(avui_terminal_acquire(rt, @term, session, @err) = AVUI_STATUS_OK,
    're-acquire after release');
  Check(session <> nil, 're-acquired session handle non-null');
  WriteLn('re-acquire ok after release');

  { Host-driven resize through the session's backend, reported back. }
  cols := 0;
  rows := 0;
  Check(avui_session_resize(session, 100, 30, @cols, @rows, @err)
    = AVUI_STATUS_OK, 'avui_session_resize');
  Check((cols = 100) and (rows = 30), 'resize reported effective size');
  WriteLn('resize ok ', cols, 'x', rows, ' reported');

  Check(avui_session_resize(session, 0, 30, @cols, @rows, @err)
    = AVUI_STATUS_INVALID_ARGUMENT, 'resize zero rejected');
  WriteLn('resize zero rejected invalid-argument');

  avui_session_release(session);
  WriteLn('release ok re-acquired');

  { The released-but-not-destroyed session rejects resize structured. }
  Check(avui_session_resize(session, 100, 30, @cols, @rows, @err)
    = AVUI_STATUS_ERROR, 'resize on released session fails');
  Check(err.code_string <> nil, 'not_acquired code_string present');
  Check(err.code_string_len = csize_t(Length(NOT_ACQUIRED_CODE)),
    'not_acquired code_string length');
  Check(BufToStr(err.code_string, err.code_string_len) = NOT_ACQUIRED_CODE,
    'not_acquired code_string value');
  WriteLn('resize released rejected terminal.not_acquired');
  avui_session_destroy(session);
  WriteLn('destroy ok session re-acquired');

  avui_runtime_destroy(rt);

  if Failures <> 0 then
  begin
    WriteLn(StdErr, Failures, ' headless-terminal check(s) failed');
    Halt(1);
  end;
  WriteLn('headless terminal ok');
  Halt(0);
end.
