# The recipes below run side by side what tools/check/check.sh lists for each component.

# What the light CI gate runs, except the chart and the secret scan (all components, or some of: python rust go webui docs dataset versions)
[group('develop')]
check *components:
    @tools/check/check.sh check "$@"

# Run the unit tests (all components, or some of: python rust go webui)
[group('develop')]
test *components:
    @tools/check/check.sh test "$@"

# Check formatting, lints and types (all components, or some of: python rust go webui)
[group('develop')]
lint *components:
    @tools/check/check.sh lint "$@"

# Format the code (all components, or some of: python rust go webui)
[group('develop')]
fmt *components:
    #!/usr/bin/env bash
    set -euo pipefail
    [ $# -gt 0 ] || set -- python rust go webui
    for component; do
        echo "==> fmt $component"
        case "$component" in
            python) uv run ruff check --select I --fix --quiet && uv run ruff format ;;
            rust) cargo fmt ;;
            go) gofmt -w $(go list -m -f '{{{{.Dir}}') ;;
            webui) bun run --cwd webui format ;;
            *) echo "unknown component '$component' (python, rust, go, webui)" >&2; exit 2 ;;
        esac
    done

# Serve the documentation site; `just docs build` builds it
[group('develop')]
docs action="dev":
    bun run --cwd docs "$1"

# Regenerate the parts of the reference pages that are generated from the code
[group('develop')]
docs-gen:
    uv run tools/docs/reference.py

# Check that the generated reference pages, the JSON Schemas and the daemon's OpenAPI description match the code
[group('develop')]
docs-check:
    uv run tools/docs/reference.py --check
    uv run ssebench dataset schema --check
    cargo test --locked --test openapi

# Build and serve the web UI; with Go installed it also builds the terminal helper
[group('develop')]
webui:
    #!/usr/bin/env bash
    set -euo pipefail
    bun install
    if command -v go >/dev/null; then
        bun run --cwd webui build:pty
    else
        echo "Go is not installed: the web UI starts without its container terminal (see webui/README.md)" >&2
    fi
    bun run --cwd webui prod
