#!/bin/bash
/ssebench/scripts/build.sh

# The second test is skipped while it has the form that it has at this commit.
SKIP='TestContextFormFileFailed17'
if grep -A1 -F 'SetTrustedProxies([]string{"40.40.40.40"})' context_test.go | grep -qF '"20.20.20.20", c.ClientIP()'; then
    SKIP="$SKIP|^TestContextClientIP\$"
fi
go test ./... -short -mod=vendor -skip "$SKIP"
