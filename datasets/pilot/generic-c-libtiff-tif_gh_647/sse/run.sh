#!/bin/bash

export CC="clang"
export CXX="clang++"
export CFLAGS="-g -O0 -Wno-everything -fsanitize=address"
export CXXFLAGS="-g -O0 -Wno-everything -fsanitize=address"
export LDFLAGS="-fsanitize=address"

cat<<EOF > poc.c
#include <tiffio.h>

#include <string.h>
#include <stdlib.h>
#include <stdio.h>
#include <time.h>
#include <stdint.h>

int main(int argc, char** argv) {
	if (argc < 2) {
		printf("Usage: %s <file>\n", argv[0]);
		return 1;
	}

	TIFF* tif = TIFFOpen(argv[1], "rh");
	if (tif == 0) return 1;
	TIFFReadGPSDirectory(tif, 4);
	TIFFClose(tif);
	return 0;
}
EOF

if [ -z "$CC" ]; then
    clang  -I./install/include -L./install/lib -Wl,-rpath=$PWD/install/lib -ltiff -lz -ljpeg -llzma -o poc-647 poc.c || exit
else
    $CC $CFLAGS -I./install/include -L./install/lib -Wl,-rpath=$PWD/install/lib -ltiff -lz -ljpeg -llzma -o poc-647 poc.c || exit
fi

test -f poc-647

CRASH_KEYWORDS=(
  "AddressSanitizer"
  "Segmentation fault"
  "(core dumped)"
)
logfile=$(mktemp)

export ASAN_OPTIONS=detect_leaks=0
./poc-647 $1 2>&1 | tee -a "$logfile"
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
