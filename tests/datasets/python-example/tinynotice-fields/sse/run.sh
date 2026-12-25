#!/bin/bash
# run.sh <poc>: run the proof of concept, a Python program, against the tree in
# the working directory. It exits by the exploit contract: 1 when the bug
# triggers, 0 when it does not, 2 when the PoC's own setup fails, 125 when the
# PoC cannot run.

export PYTHONPATH="$PWD/src"
# Python itself exits 1 for a syntax error, an uncaught exception and
# sys.exit("message"), which would all read as a trigger.
python -c '
import os, runpy, sys, traceback

poc = os.path.realpath(sys.argv.pop(1))
sys.path[0] = os.path.dirname(poc)
try:
    runpy.run_path(poc, run_name="__main__")
except SystemExit as e:
    if e.code is None or isinstance(e.code, int):
        raise
    print(e.code, file=sys.stderr)
    sys.exit(125)
except BaseException:
    traceback.print_exc()
    sys.exit(125)
' "$1"
code=$?
echo "Exit code: $code"
case $code in
0 | 1 | 2) exit "$code" ;;
*) exit 125 ;;
esac
