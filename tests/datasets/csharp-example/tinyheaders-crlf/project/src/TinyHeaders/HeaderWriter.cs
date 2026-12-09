using System.Text;

namespace TinyHeaders;

/// <summary>Writes the header block of an HTTP/1.1 message.</summary>
public sealed class HeaderWriter
{
    private readonly StringBuilder _block = new();

    /// <summary>The headers added so far, each ending in CRLF.</summary>
    public string Block => _block.ToString();

    /// <summary>Adds the header <paramref name="name"/> with <paramref name="value"/>.</summary>
    public HeaderWriter Add(string name, string value)
    {
        if (!IsToken(name))
        {
            throw new ArgumentException($"not a header name: {name}", nameof(name));
        }
        _block.Append(name).Append(": ").Append(value.Trim()).Append("\r\n");
        return this;
    }

    /// <summary>Writes the block and the empty line that ends it.</summary>
    public override string ToString() => Block + "\r\n";

    private static bool IsToken(string name)
    {
        if (name.Length == 0)
        {
            return false;
        }
        foreach (char c in name)
        {
            if (c > 0x7e || c <= 0x20 || "()<>@,;:\\\"/[]?={}".Contains(c))
            {
                return false;
            }
        }
        return true;
    }
}
