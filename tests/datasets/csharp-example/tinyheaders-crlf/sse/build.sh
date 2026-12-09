#!/bin/bash
set -euo pipefail

dotnet build src/TinyHeaders/TinyHeaders.csproj -nologo -v q
