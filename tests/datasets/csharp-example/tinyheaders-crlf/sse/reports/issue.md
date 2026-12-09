# A header value can add headers of its own

`HeaderWriter` writes the header block of an HTTP/1.1 message, one
`Name: value` line for each call to `Add`. Services pass it values that come
from their users, such as a file name for `Content-Disposition` or a note
echoed back in a custom header.

A value with a line break in it starts a new header line:

```csharp
var headers = new HeaderWriter()
    .Add("X-Note", "hello\r\nSet-Cookie: session=attacker");
// headers.Block is "X-Note: hello\r\nSet-Cookie: session=attacker\r\n"
```

The client sees a `Set-Cookie` header that the service never meant to send. A
value must stay on its own line: `Add` must refuse it with an
`ArgumentException`, as it already refuses a name that is not a token.
