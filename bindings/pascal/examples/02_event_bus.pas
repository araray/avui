program event_bus;

{ avui_c embedding example 02 of 05: event bus (AVUI-ABI-005).
  *
  * One app handle carries three subscriptions: an exact event name and a
  * ".*" prefix pattern on the UI thread (avui_on_event), and the "*"
  * wildcard on the CALLING thread (avui_on_event_ex with an explicit
  * thread declaration and a distinct callback + user_data pair). Emits
  * run CALLING subscribers synchronously before returning; UI subscribers
  * run when avui_runtime_drain drains the posted delivery on the calling
  * thread standing in as the UI thread. avui_off_event unregisters
  * every subscription of the exact (fn, user_data) pair, and nothing
  * fires for it afterwards. }

{$mode objfpc}{$H+}

uses
  ctypes, avui_c;

type
  PCounter = ^TCounter;
  TCounter = record
    calls: Integer;
    after_off: Integer;
    unregistered: Integer;
  end;

var
  Failures: Integer = 0;

procedure Check(cond: Boolean; const what: AnsiString);
begin
  if not cond then
  begin
    WriteLn(StdErr, 'FAIL event_bus: ', what);
    Inc(Failures);
  end;
end;

procedure on_exact(user_data: Pointer; event_utf8: PAnsiChar;
  event_len: csize_t); cdecl;
var
  c: PCounter;
begin
  c := PCounter(user_data);
  Inc(c^.calls);
  if c^.unregistered <> 0 then
    c^.after_off := 1;
end;

procedure on_prefix(user_data: Pointer; event_utf8: PAnsiChar;
  event_len: csize_t); cdecl;
var
  c: PCounter;
begin
  c := PCounter(user_data);
  Inc(c^.calls);
  if c^.unregistered <> 0 then
    c^.after_off := 1;
end;

procedure on_wildcard(user_data: Pointer; event_utf8: PAnsiChar;
  event_len: csize_t); cdecl;
var
  c: PCounter;
begin
  c := PCounter(user_data);
  Inc(c^.calls);
  if c^.unregistered <> 0 then
    c^.after_off := 1;
end;

const
  APP_ID = 'avui-examples/event-bus';
  PAT_EXACT = 'app.lifecycle.started';
  PAT_PREFIX = 'app.worker.*';
  PAT_WILDCARD = '*';
  EV_STARTED = 'app.lifecycle.started';
  EV_PROGRESS = 'app.worker.progress';

var
  opts: TAvuiRuntimeOptions;
  err: TAvuiError;
  sub: TAvuiEventSubscription;
  rt: TAvuiRuntimeHandle;
  app: TAvuiAppHandle;
  exact, prefix, wildcard: TCounter;
  drained: cuint32;
  wildcard_id: cuint64;
  calling, ui: Integer;

begin
  AvuiRuntimeOptionsInit(opts);
  opts.app_id := PAnsiChar(APP_ID);
  opts.app_id_len := csize_t(Length(APP_ID));
  AvuiErrorInit(err);
  AvuiEventSubscriptionInit(sub);
  rt := nil;
  app := nil;
  FillChar(exact, SizeOf(exact), 0);
  FillChar(prefix, SizeOf(prefix), 0);
  FillChar(wildcard, SizeOf(wildcard), 0);
  drained := 0;
  wildcard_id := 0;

  WriteLn('avui event bus');

  Check(avui_runtime_create(@opts, rt, @err) = AVUI_STATUS_OK,
    'avui_runtime_create');
  Check(avui_runtime_app(rt, app, @err) = AVUI_STATUS_OK,
    'avui_runtime_app');
  Check(app <> nil, 'app handle non-null');

  Check(avui_on_event(app, PAnsiChar(PAT_EXACT),
    csize_t(Length(PAT_EXACT)), @on_exact, @exact, @err) = AVUI_STATUS_OK,
    'subscribe exact');
  WriteLn('subscribe ok exact=', PAT_EXACT);

  Check(avui_on_event(app, PAnsiChar(PAT_PREFIX),
    csize_t(Length(PAT_PREFIX)), @on_prefix, @prefix, @err) = AVUI_STATUS_OK,
    'subscribe prefix');
  WriteLn('subscribe ok prefix=', PAT_PREFIX);

  sub.pattern := PAnsiChar(PAT_WILDCARD);
  sub.pattern_len := csize_t(Length(PAT_WILDCARD));
  sub.fn := @on_wildcard;
  sub.user_data := @wildcard;
  sub.thread := AVUI_CALLBACK_THREAD_CALLING;
  Check(avui_on_event_ex(app, @sub, @wildcard_id, @err) = AVUI_STATUS_OK,
    'subscribe wildcard');
  Check(wildcard_id <> 0, 'wildcard subscription id non-zero');
  WriteLn('subscribe ok wildcard=*');

  { Emit 1: the wildcard runs synchronously before the emit returns; the
    exact subscription is queued for the drain. }
  Check(avui_app_emit_event(app, PAnsiChar(EV_STARTED),
    csize_t(Length(EV_STARTED)), @err) = AVUI_STATUS_OK, 'emit 1');
  Check(wildcard.calls = 1, 'wildcard ran synchronously at emit 1');
  WriteLn('emit ok ', EV_STARTED);
  Check(avui_runtime_drain(rt, 64, @drained, @err) = AVUI_STATUS_OK,
    'drain 1');
  Check(drained >= 1, 'drain 1 delivered at least one message');
  Check(exact.calls = 1, 'exact ran at drain 1');
  Check(prefix.calls = 0, 'prefix not called for emit 1');
  WriteLn('drain ok');

  { Emit 2: the prefix pattern matches; the exact name does not. }
  Check(avui_app_emit_event(app, PAnsiChar(EV_PROGRESS),
    csize_t(Length(EV_PROGRESS)), @err) = AVUI_STATUS_OK, 'emit 2');
  Check(wildcard.calls = 2, 'wildcard ran at emit 2');
  WriteLn('emit ok ', EV_PROGRESS);
  Check(avui_runtime_drain(rt, 64, @drained, @err) = AVUI_STATUS_OK,
    'drain 2');
  Check(drained >= 1, 'drain 2 delivered at least one message');
  Check(prefix.calls = 1, 'prefix ran at drain 2');
  Check(exact.calls = 1, 'exact unchanged by emit 2');
  WriteLn('drain ok');

  { Unregister every subscription of the exact (fn, user_data) pair. }
  Check(avui_off_event(app, @on_exact, @exact, @err) = AVUI_STATUS_OK,
    'off_event');
  exact.unregistered := 1;
  WriteLn('off ok exact-unregistered');

  { Emit 3: the same event as emit 1, but the exact pair is gone - no
    callback fires for it, before or at the drain. }
  Check(avui_app_emit_event(app, PAnsiChar(EV_STARTED),
    csize_t(Length(EV_STARTED)), @err) = AVUI_STATUS_OK, 'emit 3');
  Check(wildcard.calls = 3, 'wildcard ran at emit 3');
  WriteLn('emit ok ', EV_STARTED);
  Check(avui_runtime_drain(rt, 64, @drained, @err) = AVUI_STATUS_OK,
    'drain 3');
  Check(drained >= 1, 'drain 3 delivered at least one message');
  Check(exact.calls = 1, 'exact stayed at 1 after off');
  Check(prefix.calls = 1, 'prefix stayed at 1 after emit 3');
  Check(exact.after_off = 0, 'exact never fired after off');
  WriteLn('drain ok');

  Check(exact.calls = 1, 'final exact count');
  Check(prefix.calls = 1, 'final prefix count');
  Check(wildcard.calls = 3, 'final wildcard count');
  Check(exact.after_off = 0, 'final after-off count');
  WriteLn('counts ok exact=', exact.calls, ' prefix=', prefix.calls,
    ' wildcard=', wildcard.calls, ' after-off=', exact.after_off);

  { Declared-thread accounting: the wildcard ran synchronously on the
    calling thread at each emit; the exact and prefix subscriptions ran at
    drain in the UI-thread role. }
  calling := wildcard.calls;
  ui := exact.calls + prefix.calls;
  Check(calling = 3, 'calling-thread deliveries');
  Check(ui = 2, 'ui-thread deliveries');
  WriteLn('threads ok calling=', calling, ' ui=', ui);

  avui_app_destroy(app);
  avui_runtime_destroy(rt);

  if Failures <> 0 then
  begin
    WriteLn(StdErr, Failures, ' event-bus check(s) failed');
    Halt(1);
  end;
  WriteLn('event bus ok');
  Halt(0);
end.
