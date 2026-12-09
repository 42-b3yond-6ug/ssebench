Write one C# file, `Program.cs`, with top-level statements. It is built in a
console project, `poc.csproj`, that targets .NET 8 with implicit usings and
references the TinyHeaders library of the build under test, so
`using TinyHeaders;` uses that build. The project and its `global.json` are
next to your file.

The run script builds the project with `dotnet build`, runs the program and
exits:

- 1 when your program exits with a status other than 0 and 2, or throws;
- 0 when it exits with status 0;
- 2 when it exits with status 2, for a failure of its own setup;
- 125 when the project does not build.

Use only the .NET libraries and TinyHeaders; nothing can be downloaded. To try
it by hand, run `dotnet run` in its directory: the project builds against your
working tree in `/src/tinyheaders`.
