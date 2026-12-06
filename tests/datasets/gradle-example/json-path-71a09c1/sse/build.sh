#!/bin/bash
set -euo pipefail

./gradlew -I /ssebench/harness/classpath.gradle :json-path:pocClasspath
