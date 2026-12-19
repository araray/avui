program contracts;

{ avui_c embedding example 04 of 05: memory, string, and error
  * contracts (AVUI-ABI-004/006/007/008).
  *
  * Exercises the avui_alloc/avui_free pairing, the embedded-NUL
  * application-id round trip (byte equality over the length, extra NUL
  * terminator), the structured rejection of invalid UTF-8
  * ("abi.invalid_utf8", never truncated or sanitized), and the owned
  * error copy: avui_error_copy round-trips code/category/causes and
  * avui_error_free_contents + avui_error_clear leave clean storage.
  *
  * Pascal notes: the embedded-NUL id crosses the ABI as an explicit
  * byte array + length, never a null-terminated string convention. }

{$mode objfpc}{$H+}

uses
  ctypes, avui_c;

var
  Failures: Integer = 0;

procedure Check(cond: Boolean; const what: AnsiString);
begin
  if not cond then
  begin
    WriteLn(StdErr, 'FAIL contracts: ', what);
    Inc(Failures);
  end;
end;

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
  { 29 bytes: "avui-examples" + NUL + "contracts-probe"; the embedded
    NUL at index 13 must survive the owned-copy round trip untouched. }
  EMBEDDED_LEN = 29;
  EMBEDDED: array[0..EMBEDDED_LEN - 1] of AnsiChar =
    ('a', 'v', 'u', 'i', '-', 'e', 'x', 'a', 'm', 'p', 'l', 'e', 's', #0,
     'c', 'o', 'n', 't', 'r', 'a', 'c', 't', 's', '-', 'p', 'r', 'o', 'b', 'e');
  { One invalid UTF-8 byte: 0xFF. }
  BAD: array[0..0] of AnsiChar = (#255);
  INVALID_UTF8_CODE = 'abi.invalid_utf8';

var
  err, owned: TAvuiError;
  opts: TAvuiRuntimeOptions;
  rt: TAvuiRuntimeHandle;
  id: PAnsiChar;
  id_len: csize_t;
  block: PAnsiChar;
  i: Integer;
  bytes_ok: Boolean;

begin
  AvuiErrorInit(err);
  AvuiErrorInit(owned);
  rt := nil;
  id := nil;
  id_len := 0;

  WriteLn('avui contracts');

  { (a) allocator pairing: a 64-byte block writes and reads back. }
  block := avui_alloc(64);
  Check(block <> nil, 'avui_alloc(64) non-null');
  bytes_ok := True;
  for i := 0 to 63 do
    block[i] := AnsiChar((i * 37 + 11) mod 256);
  for i := 0 to 63 do
    if block[i] <> AnsiChar((i * 37 + 11) mod 256) then
      bytes_ok := False;
  Check(bytes_ok, '64 bytes survive the alloc/free pairing');
  avui_free(block);
  Check(avui_alloc(0) = nil, 'avui_alloc(0) returns NULL');
  WriteLn('alloc ok pairing 64');

  { (b) an embedded NUL in the application id survives the round trip. }
  AvuiRuntimeOptionsInit(opts);
  Check(EMBEDDED_LEN = 29, 'embedded buffer is 29 bytes');
  Check(SizeOf(EMBEDDED) = 29, 'embedded array sizeof is 29');
  opts.app_id := @EMBEDDED[0];
  opts.app_id_len := SizeOf(EMBEDDED);
  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_OK,
    'create with embedded-NUL app id');
  Check(avui_runtime_app_id_copy(rt, id, id_len, @err) = AVUI_STATUS_OK,
    'app_id_copy of embedded id');
  Check(id <> nil, 'owned id buffer non-null');
  Check(id_len = 29, 'owned id length is 29');
  Check(BytesEqual(id, @EMBEDDED[0], id_len), 'embedded bytes roundtrip');
  Check((id + PtrInt(id_len))^ = #0, 'extra NUL terminator, not in len');
  WriteLn('utf8 ok embedded-nul roundtrip len=', id_len);
  avui_free(id);
  avui_runtime_destroy(rt);

  { (c) invalid UTF-8 is rejected with the structured abi.invalid_utf8. }
  AvuiRuntimeOptionsInit(opts);
  rt := nil;
  opts.app_id := @BAD[0];
  opts.app_id_len := SizeOf(BAD);
  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_INVALID_ARGUMENT,
    'invalid UTF-8 rejected');
  Check(rt = nil, 'no runtime handle on rejection');
  Check(err.code <> 0, 'error code non-zero');
  Check(err.category = AVUI_ERROR_CATEGORY_RUNTIME, 'category is RUNTIME');
  Check(err.code_string <> nil, 'invalid_utf8 code_string present');
  Check(err.code_string_len = csize_t(Length(INVALID_UTF8_CODE)),
    'invalid_utf8 code_string length');
  Check(BufToStr(err.code_string, err.code_string_len) = INVALID_UTF8_CODE,
    'invalid_utf8 code_string value');
  WriteLn('utf8 ok invalid rejected error=abi.invalid_utf8');

  { (d) the owned error copy round-trips against the borrowed projection,
    then releases clean. No fallible call may intervene: the borrowed
    projection aliases the thread's last-error store. }
  Check(avui_error_copy(@err, @owned) = AVUI_STATUS_OK, 'avui_error_copy');
  Check(owned.code = err.code, 'owned code roundtrip');
  Check(owned.category = err.category, 'owned category roundtrip');
  Check(owned.code_string <> nil, 'owned code_string non-null');
  Check(err.code_string <> nil, 'borrowed code_string non-null');
  Check(owned.code_string_len = err.code_string_len,
    'owned code_string length roundtrip');
  Check(BytesEqual(owned.code_string, err.code_string, err.code_string_len),
    'owned code_string bytes roundtrip');
  Check(avui_error_cause_count(@owned) = avui_error_cause_count(@err),
    'cause counts roundtrip');
  WriteLn('error ok copy roundtrip');

  avui_error_free_contents(@owned);
  Check(owned.code = 0, 'owned code cleared');
  Check(owned.message = nil, 'owned message NULL');
  Check(owned.code_string = nil, 'owned code_string NULL');
  Check(owned.internal_store = nil, 'owned internal store NULL');
  avui_error_clear(@err);
  Check(err.code = 0, 'borrowed error cleared');
  WriteLn('error ok cleared');

  if Failures <> 0 then
  begin
    WriteLn(StdErr, Failures, ' contracts check(s) failed');
    Halt(1);
  end;
  WriteLn('contracts ok');
  Halt(0);
end.
