using TinyHeaders;
using Xunit;

namespace TinyHeaders.Tests;

public class HeaderWriterTests
{
    [Fact]
    public void WritesHeadersInOrder()
    {
        var headers = new HeaderWriter()
            .Add("Content-Type", "text/plain")
            .Add("X-Request-Id", "42");

        Assert.Equal("Content-Type: text/plain\r\nX-Request-Id: 42\r\n\r\n", headers.ToString());
    }

    [Fact]
    public void TrimsValues()
    {
        Assert.Equal("Accept: */*\r\n", new HeaderWriter().Add("Accept", "  */*  ").Block);
    }

    [Theory]
    [InlineData("")]
    [InlineData("Bad Name")]
    [InlineData("Bad:Name")]
    public void RejectsNamesThatAreNotTokens(string name)
    {
        Assert.Throws<ArgumentException>(() => new HeaderWriter().Add(name, "v"));
    }
}
