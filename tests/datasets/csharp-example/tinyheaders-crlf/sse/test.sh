#!/bin/bash
set -euo pipefail

/ssebench/scripts/build.sh

dotnet test tests/TinyHeaders.Tests/TinyHeaders.Tests.csproj -nologo -v q
