# Try SSEBench: start the stack, run the known fix on a pilot task and open it in the web UI; no key needed
[group('run')]
demo *args:
    uv run ssebench demo up "$@"

# Stop the demo and remove what it created: its stack, its database volume and its kept run containers
[group('run')]
demo-down:
    uv run ssebench demo down

# Run one agent x model x task: `just run --task <id> --agent <agent> --model <model>`
[group('run')]
run *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ $# -eq 0 ]; then
        if [ -t 0 ] && command -v fzf >/dev/null; then exec just pick; fi
        echo "usage: just run --task <task-id> --agent <agent> --model <model> [ssebench run options]" >&2
        exit 2
    fi
    # The pilot dataset is the task source unless the arguments or SSEBENCH_CATALOG name another.
    case " $* " in
        *" --local"* | *" --catalog"*) ;;
        *) [ -n "${SSEBENCH_CATALOG:-}" ] || set -- --local datasets/pilot "$@" ;;
    esac
    exec uv run ssebench run "$@"

# Run one agent x model on every pilot task: `just run-all --agent <agent> --model <model> [--skip-graded] [--keep-going]`
[group('run')]
run-all *args:
    #!/usr/bin/env bash
    set -uo pipefail
    if [ $# -eq 0 ]; then
        echo "usage: just run-all --agent <agent> --model <model> [--keep-going] [ssebench run options]" >&2
        exit 2
    fi
    # Runs in a row without a valid result after which the rest would most likely end the same way.
    limit=3
    options=()
    for arg in "$@"; do
        if [ "$arg" = --keep-going ]; then limit=0; else options+=("$arg"); fi
    done
    set -- "${options[@]}"
    # Only the tasks that declare the run's task kind and support its hint level; the others are skipped.
    kind=repair
    level=5
    previous=
    for arg in "$@"; do
        case "$previous" in --task-kind) kind=$arg ;; --hint-level) level=$arg ;; esac
        case "$arg" in --task-kind=*) kind=${arg#*=} ;; --hint-level=*) level=${arg#*=} ;; esac
        previous=$arg
    done
    uv run python -c 'import sys; from ssebench.tasks.kinds import GRADED_KINDS
    sys.exit(None if sys.argv[1] in GRADED_KINDS else f"task kind {sys.argv[1]} is not implemented in this build")' "$kind" || exit 1
    listed=$(uv run ssebench tasks list --local datasets/pilot --task-kind "$kind" --hint-level "$level") || exit 1
    tasks=($(tail -n +2 <<<"$listed" | awk '{print $1}'))
    if [ ${#tasks[@]} -eq 0 ]; then
        echo "No pilot task supports task kind $kind at hint level $level" >&2
        exit 1
    fi
    all=(datasets/pilot/*/)
    skipped=$((${#all[@]} - ${#tasks[@]}))
    if [ "$skipped" -gt 0 ]; then
        echo "Skipping $skipped tasks that do not support task kind $kind at hint level $level" >&2
    fi
    failed=()
    grades=
    ran=0
    graded=0
    in_a_row=0
    unmet=0
    output=$(mktemp)
    trap 'rm -f "$output"' EXIT
    # Ctrl+C ends the run in progress, which still records its results and can exit with 0.
    trap 'echo "Interrupted; the remaining tasks are not run" >&2; exit 130' INT TERM
    for task in "${tasks[@]}"; do
        if [ "$limit" -gt 0 ] && [ "$in_a_row" -eq "$limit" ]; then break; fi
        echo ">>> $task"
        uv run ssebench run --local datasets/pilot --task "$task" "$@" | tee -i "$output"
        status=${PIPESTATUS[0]}
        # A run prints more than this one line, whatever its agent prints.
        if [ "$(wc -l <"$output")" -eq 1 ] && grep -q '^Skipped: already graded ' "$output"; then
            graded=$((graded + 1))
            # With --require-pass, a task whose earlier run failed.
            if [ "$status" -ne 0 ]; then unmet=1; fi
            continue
        fi
        ran=$((ran + 1))
        # A run that was graded `error` says nothing about the model, yet the command exits with 0.
        grade=$(sed -n 's/^Grade: \([a-z]*\).*/\1/p' "$output" | tail -n 1)
        grade=${grade:-not recorded}
        grades+="$grade"$'\n'
        if [ "$status" -ne 0 ] || [ "$grade" = error ]; then failed+=("$task"); fi
        # With --require-pass, a run that was graded failed ends with status 1 too.
        case "$grade" in passed | failed) in_a_row=0 ;; *) in_a_row=$((in_a_row + 1)) ;; esac
    done
    counts=
    for grade in passed failed error "not recorded"; do
        count=$(grep -cx "$grade" <<<"$grades")
        if [ "$count" -gt 0 ]; then counts+=", $count $grade"; fi
    done
    left=$((${#tasks[@]} - ran - graded))
    if [ "$left" -gt 0 ]; then
        echo "Stopped after $limit runs in a row without a valid result; $left tasks are not run." >&2
        echo "Check the provider's credit, Docker and the free disk space, then run the same command with --skip-graded to continue." >&2
        echo "If only these tasks fail, for example because their images do not build, add --keep-going." >&2
    fi
    if [ "$graded" -gt 0 ]; then echo "Skipped $graded tasks that already have a grade"; fi
    echo "Ran $ran tasks${counts:+: ${counts#, }}"
    if [ ${#failed[@]} -gt 0 ]; then
        echo "No valid result: ${failed[*]}" >&2
    fi
    if [ ${#failed[@]} -gt 0 ] || [ "$left" -gt 0 ]; then exit 1; fi
    exit "$unmet"

# Start the LiteLLM proxy; its image is rebuilt first when models/ changed
[group('run')]
launch:
    uv run ssebench proxy up

# Stop the LiteLLM proxy; its database volume is kept (--force: also while runs use it)
[group('run')]
stop *args:
    uv run ssebench proxy down {{args}}

# Build the PDF report from results/ (presets: default, anonymous; runs: latest, all; version: latest, all, a dataset version)
[group('run')]
report preset="default" runs="latest" version="latest":
    uv run tools/report/collect.py --runs {{runs}} --dataset-version {{version}} --output tools/report/result.json
    cd tools/report && typst compile main.typ --input preset={{preset}}

# Choose a task, model, agent and mode with fzf and run them; `just pick remote` uses the catalog
[group('pickers')]
pick source="local":
    #!/usr/bin/env bash
    set -euo pipefail
    if ! command -v fzf >/dev/null; then
        echo "just pick needs fzf; without it, pass the choices to just run" >&2
        exit 1
    fi
    case "$1" in
        local)
            task=$(for dir in datasets/pilot/*/; do basename "$dir"; done | fzf --prompt="Select Task> ")
            source_args=(--local datasets/pilot)
            ;;
        remote)
            # SSEBENCH_CATALOG, or the bundled pilot manifest when it is unset
            task=$(uv run ssebench tasks list --json | jq -r '.[].id' | fzf --prompt="Select Task> ")
            source_args=()
            ;;
        *)
            echo "unknown task source '$1' (local or remote)" >&2
            exit 2
            ;;
    esac
    model=$(sed -n 's/^- model_name:[[:space:]]*//p' models/*.yaml | sort -u | fzf --prompt="Select LLM> ")
    agent=$(for file in agents/*/agent.yaml; do basename "$(dirname "$file")"; done | fzf --prompt="Select Agent> ")
    mode=$(printf "sandbox\nsidecar\n" | fzf --prompt="Select Mode> ")
    echo "Task: $task, model: $model, agent: $agent, mode: $mode"
    uv run ssebench run "${source_args[@]}" --task "$task" --model "$model" --agent "$agent" --mode "$mode"
