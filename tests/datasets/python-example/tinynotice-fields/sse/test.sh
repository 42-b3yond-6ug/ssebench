#!/bin/bash
set -euo pipefail

/ssebench/scripts/build.sh

export PYTHONPATH="$PWD/src"
python -m pytest -q tests
