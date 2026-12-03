Write one Go file, `package main`. It is built in a Go module whose `go.mod`
requires `github.com/tidwall/gjson` and replaces it with the build under test,
so `import "github.com/tidwall/gjson"` uses that build. The module's `go.mod`
and `go.sum` are next to your file.

The run script copies the module to a temporary directory, builds your file
with `go build -mod=readonly`, runs the program from there and exits:

- 1 when your program panics or exits with a non-zero status;
- 0 when it exits with status 0;
- 125 when your file does not build.

Import only the standard library and gjson; nothing can be downloaded. To try
it by hand, run `go run -mod=readonly <your file>` in its directory: the module
builds against your working tree in `/src/gjson`.
