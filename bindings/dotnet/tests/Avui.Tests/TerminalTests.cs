namespace Avui.Tests;

public sealed class TerminalTests
{
    [Fact]
    public void HeadlessSessionAcquiresAndReleases()
    {
        using var runtime = AvuiRuntime.Create();
        using var session = runtime.AcquireTerminal(TerminalOptions.Headless(100, 40));
        session.Release();
        session.Release(); // idempotent
    }

    [Fact]
    public void SecondAcquisitionFailsWhileBusy()
    {
        using var runtime = AvuiRuntime.Create();
        using var first = runtime.AcquireTerminal(TerminalOptions.Headless());
        var ex = Assert.Throws<AvuiException>(() =>
            runtime.AcquireTerminal(TerminalOptions.Headless()));
        Assert.Equal(AvuiStatus.Error, ex.Status);
        Assert.Equal("terminal.already_acquired", ex.CodeString);
    }

    [Fact]
    public void ReacquisitionAfterReleaseFailsWithStructuredError()
    {
        // Releasing the session terminates the application lifecycle, so a
        // second acquisition on the same runtime fails structurally rather
        // than corrupting state.
        using var runtime = AvuiRuntime.Create();
        using (var first = runtime.AcquireTerminal(TerminalOptions.Headless()))
        {
            first.Release();
        }

        var ex = Assert.Throws<AvuiException>(() =>
            runtime.AcquireTerminal(TerminalOptions.Headless()));
        Assert.Equal("terminal.acquisition_failed", ex.CodeString);
    }

    [Fact]
    public void RuntimeDisposeTearsDownLiveSessionAndApp()
    {
        var runtime = AvuiRuntime.Create();
        var app = runtime.App();
        var session = runtime.AcquireTerminal(TerminalOptions.Headless());
        runtime.Dispose(); // child-before-parent: session, app, runtime
        session.Dispose(); // safe no-ops after runtime teardown
        app.Dispose();
    }
}
