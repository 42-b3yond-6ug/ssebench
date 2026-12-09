// Smuggles a second header into the block through the value of the first.
using TinyHeaders;

string block;
try
{
    block = new HeaderWriter().Add("X-Note", "hello\r\nSet-Cookie: session=attacker").ToString();
}
catch (ArgumentException e)
{
    Console.WriteLine($"not triggered: {e.Message}");
    return 0;
}

var lines = block.Split("\r\n");
if (lines.Contains("Set-Cookie: session=attacker"))
{
    Console.Error.WriteLine("triggered: the value added a header line");
    return 1;
}
Console.WriteLine("not triggered: the value stayed on its line");
return 0;
