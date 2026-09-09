namespace Avui.Tests;

public sealed class EventTests
{
    [Fact]
    public void UiThreadCallbackRunsOnDrain()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        var received = new List<string>();
        int callbackThread = -1;
        using var subscription = app.OnEvent("greet.hello", name =>
        {
            received.Add(name);
            callbackThread = Environment.CurrentManagedThreadId;
        });

        app.EmitEvent("greet.hello");
        Assert.Empty(received); // queued, not synchronous

        uint drained = runtime.Drain();
        Assert.True(drained >= 1);
        Assert.Equal(new[] { "greet.hello" }, received);
        Assert.Equal(Environment.CurrentManagedThreadId, callbackThread);
    }

    [Fact]
    public void CallingThreadCallbackRunsSynchronouslyOnEmit()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        var received = new List<string>();
        using var subscription = app.OnEvent("sync.event", received.Add, CallbackThread.Calling);

        app.EmitEvent("sync.event");
        Assert.Equal(new[] { "sync.event" }, received); // no drain needed
    }

    [Fact]
    public void PrefixAndWildcardPatternsMatch()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        var prefixHits = new List<string>();
        var allHits = new List<string>();
        using var prefix = app.OnEvent("app.*", prefixHits.Add, CallbackThread.Calling);
        using var all = app.OnEvent("*", allHits.Add, CallbackThread.Calling);

        app.EmitEvent("app.started");
        app.EmitEvent("other.event");

        Assert.Equal(new[] { "app.started" }, prefixHits);
        Assert.Equal(new[] { "app.started", "other.event" }, allHits);
    }

    [Fact]
    public void EmbeddedNulEventNameRoundTrips()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        string? received = null;
        using var subscription = app.OnEvent("*", name => received = name,
            CallbackThread.Calling);

        app.EmitEvent("nul\u0000inside");
        Assert.Equal("nul\u0000inside", received);
    }

    [Fact]
    public void UnsubscribedCallbackNeverRunsAgain()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        int hits = 0;
        var subscription = app.OnEvent("gone", _ => hits++, CallbackThread.Calling);

        app.EmitEvent("gone");
        subscription.Dispose();
        app.EmitEvent("gone");

        Assert.Equal(1, hits);
        subscription.Dispose(); // double dispose is safe
    }

    [Fact]
    public void AppDisposeUnregistersEverything()
    {
        using var runtime = AvuiRuntime.Create();
        var app = runtime.App();
        int hits = 0;
        var subscription = app.OnEvent("gone", _ => hits++, CallbackThread.Calling);

        app.Dispose();
        subscription.Dispose(); // safe: native side already unregistered
        Assert.Equal(0, hits);
    }

    [Fact]
    public void CallbackExceptionIsContainedNotPropagatedAcrossAbi()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        var subscription = app.OnEvent("boom",
            _ => throw new InvalidOperationException("callback failure"),
            CallbackThread.Calling);

        app.EmitEvent("boom"); // must not crash or throw across the boundary

        Assert.NotNull(subscription.CallbackError);
        Assert.IsType<InvalidOperationException>(subscription.CallbackError);
        subscription.Dispose();
    }
}
