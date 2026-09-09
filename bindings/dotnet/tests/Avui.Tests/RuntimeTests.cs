namespace Avui.Tests;

public sealed class RuntimeTests
{
    [Fact]
    public void CreateWithLogSinkAndCustomPoolSucceeds()
    {
        var logs = new List<(AvuiLogLevel, string)>();
        using var runtime = AvuiRuntime.Create(new RuntimeOptions
        {
            AppId = "example.logging",
            WorkerThreads = 1,
            WorkerQueueCapacity = 64,
            MaxBackendEventsPerCycle = 8,
            MaxIdleWaitMs = 5,
            LogSink = (level, message) => logs.Add((level, message)),
        });
        runtime.RequestShutdown("test done");
        runtime.Drain();
        // Log emission itself is implementation-defined; creation with a live
        // sink and a full option set must simply work.
    }

    [Fact]
    public void DrainWithNoWorkDrainsZero()
    {
        using var runtime = AvuiRuntime.Create();
        Assert.Equal(0u, runtime.Drain(16));
    }

    [Fact]
    public void RequestShutdownAcceptsNullReason()
    {
        using var runtime = AvuiRuntime.Create();
        runtime.RequestShutdown();
    }

    [Fact]
    public void CallsOnDisposedRuntimeThrowObjectDisposed()
    {
        var runtime = AvuiRuntime.Create();
        runtime.Dispose();
        Assert.Throws<ObjectDisposedException>(() => runtime.Drain());
    }
}
