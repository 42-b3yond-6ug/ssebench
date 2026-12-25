#!/bin/bash
set -euo pipefail

# Python has no build step: check that every module compiles and imports.
export PYTHONPATH="$PWD/src"
python -m compileall -q src
python -c 'import tinynotice'
