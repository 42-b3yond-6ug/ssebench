#!/bin/bash

/ssebench/scripts/build.sh

# Skipped while they have the form that they have at this commit.
SKIP='^$'
if grep -qF 'Replace("{{foo}}"' util/template/replace_test.go; then
    SKIP='^(Test_Replace|TestNestedReplaceString|TestReplaceStringWithWhiteSpace)$'
fi

# The tests of what the build script builds.
go test github.com/argoproj/argo-workflows/v3/util/template/... -v -short -mod=vendor -skip "$SKIP"
