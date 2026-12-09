# A client on the private network reaches a local-only handler

`tinyacl.LocalOnly` wraps a handler that only clients on the same host may
reach, such as an admin endpoint, and answers 403 Forbidden to every other
client. It decides by the request's remote address with `IsLocal`.

`IsLocal` accepts any private address, not only loopback:

```go
tinyacl.IsLocal("10.0.0.8:51234") // true
```

A service that listens on a private network address therefore serves its
local-only handlers to every other host of that network. Only a loopback
client must get through.
