using System.Text;

namespace Avui.Tests;

public sealed class AbiTests
{
    [Fact]
    public void LoadedLibraryReportsAbiMajor1()
    {
        Assert.Equal(1, AvuiAbi.Major);
        Assert.Equal(0, AvuiAbi.Minor);
        Assert.Equal(0x00010000u, AvuiAbi.PackedVersion);
        Assert.True(AvuiAbi.IsCompatible);
    }

    [Fact]
    public void DefaultRuntimeUsesEmbeddedAppId()
    {
        using var runtime = AvuiRuntime.Create();
        Assert.Equal("avui.embedded", runtime.AppId);
    }

    [Fact]
    public void CustomAppIdRoundTrips()
    {
        using var runtime = AvuiRuntime.Create(new RuntimeOptions { AppId = "example.tests" });
        Assert.Equal("example.tests", runtime.AppId);
    }

    [Fact]
    public void EmptyAppIdIsRejectedWithStructuredError()
    {
        // Empty is not the default (NULL selects the default); the E1 runtime
        // rejects an empty application id.
        var ex = Assert.Throws<AvuiException>(() =>
            AvuiRuntime.Create(new RuntimeOptions { AppId = "" }));
        Assert.Equal(AvuiStatus.InvalidArgument, ex.Status);
        Assert.Equal("abi.invalid_argument", ex.CodeString);
    }

    [Fact]
    public void EmbeddedNulAppIdRoundTrips()
    {
        // Length-bearing UTF-8: the interior NUL is preserved, not a terminator.
        using var runtime = AvuiRuntime.Create(new RuntimeOptions { AppId = "avui\u0000tests" });
        Assert.Equal("avui\u0000tests", runtime.AppId);
    }

    [Fact]
    public void InvalidUtf8IsRejectedWithStructuredError()
    {
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        var ex = Assert.Throws<AvuiException>(() =>
            app.EmitEventBytes(new byte[] { (byte)'a', 0xFF, (byte)'b' }));
        Assert.Equal(AvuiStatus.InvalidArgument, ex.Status);
        Assert.Equal("abi.invalid_utf8", ex.CodeString);
        Assert.False(ex.Retryable);
        Assert.NotEqual(0, ex.Code);
    }

    [Fact]
    public void UnpairedSurrogateFailsInTheBindingNotAtTheBoundary()
    {
        // The binding's encoder is strict: invalid Unicode never reaches the
        // ABI as silently-sanitized bytes.
        using var runtime = AvuiRuntime.Create();
        using var app = runtime.App();
        Assert.Throws<EncoderFallbackException>(() => app.EmitEvent("bad\uD800name"));
    }

    [Fact]
    public void DoubleDisposeIsSafe()
    {
        var runtime = AvuiRuntime.Create();
        var app = runtime.App();
        runtime.Dispose();
        runtime.Dispose();
        app.Dispose(); // idempotent after runtime teardown
    }
}
