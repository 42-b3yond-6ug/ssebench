#!/bin/bash
set -euo pipefail

export GOPATH="/go"
export PATH="$GOPATH/bin:/usr/local/go/bin:$PATH"

# Not the whole project, which needs generated files such as the UI assets.
go build -mod=vendor github.com/argoproj/argo-workflows/v3/util/template/...