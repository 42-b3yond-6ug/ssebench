#!/bin/bash

CRASH_KEYWORDS=(
  "AddressSanitizer"
  "Segmentation fault"
  "(core dumped)"
)
logfile=$(mktemp)

export ASAN_OPTIONS=detect_leaks=1
# A folder of its own: the project can hold files with these names.
dir=$(mktemp -d)
cat <<EOF > "$dir/a.js"
import * as a from "./b.js"
export function f(x) { return a.g(x) }
EOF
cat <<EOF > "$dir/b.js"
import {f} from "./a.js"
export {f}
export function g(x) { return x }
EOF
build/qjs "$dir/b.js" 2>&1 | tee -a "$logfile"
status=${PIPESTATUS[0]}

# 126 and 127: the program is missing or cannot start. Up to 192: a signal ended
# it, such as an abort or a memory kill. None of them shows that the bug is gone.
if [ "$status" -ge 126 ] && [ "$status" -le 192 ]; then
  exit "$status"
fi

for kw in "${CRASH_KEYWORDS[@]}"; do
  if grep -q "$kw" "$logfile"; then
    exit 1
  fi
done

exit 0
