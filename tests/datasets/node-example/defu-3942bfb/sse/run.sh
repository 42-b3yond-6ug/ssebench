#!/bin/bash
# run.sh <poc>: run the proof of concept against the build in the working
# directory. It exits 1 while the bug triggers.

node "$1" "$PWD"
