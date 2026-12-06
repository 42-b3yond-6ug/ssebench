#!/bin/bash
set -euo pipefail

./gradlew -I /ssebench/harness/runtime.gradle :json-path:stageRuntime
