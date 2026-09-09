// Headless minimal app over the AVUI C# binding: no TTY required. Creates a
// runtime, subscribes to an event, emits it, dispatches the queue on the
// calling thread, acquires the deterministic headless backend, and shuts
// down with deterministic dispose.
using Avui;

if (!AvuiAbi.IsCompatible)
{
    Console.Error.WriteLine(
        $"incompatible avui_c ABI: {AvuiAbi.Major}.{AvuiAbi.Minor} (need major {AvuiAbi.ExpectedMajor})");
    return 1;
}

Console.WriteLine($"avui_c ABI {AvuiAbi.Major}.{AvuiAbi.Minor} (packed 0x{AvuiAbi.PackedVersion:X6})");

using var runtime = AvuiRuntime.Create(new RuntimeOptions
{
    AppId = "avui.example.headless",
    LogSink = (level, message) => Console.Error.WriteLine($"[avui:{level}] {message}"),
});
Console.WriteLine($"runtime app id: {runtime.AppId}");

using var app = runtime.App();
using var subscription = app.OnEvent("example.greet", name =>
    Console.WriteLine($"event callback on UI thread: {name}"));

app.EmitEvent("example.greet");
uint drained = runtime.Drain();
Console.WriteLine($"drained {drained} queued message(s)");

using (var session = runtime.AcquireTerminal(TerminalOptions.Headless(80, 24)))
{
    Console.WriteLine("headless terminal acquired (80x24)");
    session.Release();
    Console.WriteLine("terminal released");
}

runtime.RequestShutdown("example finished");
runtime.Drain();
Console.WriteLine("shutdown requested; exiting cleanly");
return 0;
