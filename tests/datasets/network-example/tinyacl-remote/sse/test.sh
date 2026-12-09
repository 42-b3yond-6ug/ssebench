#!/bin/bash
set -euo pipefail

/ssebench/scripts/build.sh

go test ./...
