#!/bin/bash
set -euo pipefail

/ssebench/scripts/build.sh

./gradlew :json-path:test
