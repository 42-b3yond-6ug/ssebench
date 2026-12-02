#!/bin/bash
set -euo pipefail

/ssebench/scripts/build.sh

pnpm vitest run
