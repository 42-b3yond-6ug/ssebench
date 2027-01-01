---
outline: deep
---

# Project structure

This page documents the SSEBench repository layout and key files.

## Overview

```
ssebench/
├── bench/               # The ssebench CLI (Python package `ssebench`)
├── runtime/
│   ├── entrypoint/      # Container entrypoint (Go)
│   ├── evaluator/       # Final grading, including the optional LLM judge of detect runs (Python)
│   ├── mcp/             # MCP server exposing test_patch, test_exploit and check_finding (Python)
│   └── plugins/         # Plugins that hook into the agent and grading phases
├── sdk/
│   ├── daemon/          # ssebench-daemon (Rust)
│   └── python/          # ssebench-sdk, imported as `sse` (Python)
├── images/              # Base images, LiteLLM proxy, sandbox and sidecar tool layers
├── agents/              # Agent layers: claude-code, codex, opencode, pi, dummy, reference
├── models/              # LiteLLM model definitions, one file per provider
├── catalog/             # Task catalog service (Go)
├── webui/               # Web UI: Vite + React client, Bun/Hono server, pty-proxy (Go)
├── datasets/
│   ├── pilot/           # The pilot dataset, one folder per task
│   └── schema/          # JSON Schemas of the task config, dataset.yaml, the manifest and the images lock
├── tools/
│   ├── bear/            # compile_commands.json generation for C tasks
│   ├── check/           # The light checks side by side, for `just check`, `just test` and `just lint`
│   ├── dataset/         # Generates and checks datasets/pilot/THIRD_PARTY.md
│   ├── docs/            # Generators of the reference pages, and their drift check
│   ├── harbor/          # An example Harbor metric for a dataset export
│   ├── release/         # Version bump and drift check (bump.py)
│   ├── report/          # Typst report built from results/
│   └── verify/          # `just verify`: the heavy checks that pull requests skip, on this machine
├── tests/               # End-to-end smoke run, integrity bypass suite, offline test of every agent, fixture datasets
├── docs/                # Documentation (this site)
├── deploy/
│   ├── compose/         # Docker Compose stack: LiteLLM proxy and Postgres, plus the demo's catalog and web UI
│   ├── helm/            # Helm chart: LiteLLM proxy, catalog and web UI
│   └── k8s/             # RBAC, a test proxy and a kind config for the Kubernetes backend
├── .github/             # CI and release workflows, issue and pull request templates
├── just/                # Just recipes, imported by the Justfile
├── nix/                 # Nix flake outputs: devshell, packages, checks (optional)
├── Justfile             # Task runner entry point
├── flake.nix            # Nix flake (numtide/blueprint); flake.lock pins its inputs
├── VERSION              # The version of every component
├── pyproject.toml       # uv workspace root for every Python project
├── uv.lock              # The workspace's single lockfile
├── .env.example         # Template of .env; `just setup` copies it
└── .env                 # Local secrets and API keys (not committed)
```

Run results are written to `results/`, which is not committed.

## bench/

The `ssebench` CLI. It loads the task, the agent and the model, builds the image layers for the task, runs the container and collects the results. See the [CLI reference](/reference/cli).

The code is the `ssebench` package in `bench/src/ssebench/`, with one subpackage per concern: `ssebench.cli`, `ssebench.tasks`, `ssebench.dataset` (validation, the manifest and schemas, verification and the Harbor export), `ssebench.agents`, `ssebench.models`, `ssebench.pipe` (the image build pipeline), `ssebench.middleware` (the tool layers), `ssebench.runner` (what a run is), `ssebench.backends` (where it executes; see [Runner backends](/concepts/runner-backends)) and `ssebench.extensions` (the [extension points](/guides/extension-points) for other packages). `ssebench.paths` locates the SSEBench home that holds `agents/`, `images/`, `datasets/` and the other assets. Tests are in `bench/tests/`.

## Python workspace

The Python projects form one [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/) rooted at the repository's `pyproject.toml`: `bench`, `runtime/evaluator`, `runtime/mcp`, the Python plugins in `runtime/plugins/`, `sdk/python` and the agent wrappers `agents/*/*-sse`. `uv sync` at the root installs all of them into one `.venv`, and `uv.lock` pins their dependencies. The ruff, basedpyright and pytest settings live in the root `pyproject.toml`.

## runtime/

Everything that runs inside the task container besides the agent. The entrypoint starts the SDK daemon, then the [MCP server](/reference/mcp-server), then the agent as the unprivileged user `model`, and finally the evaluator, which writes `result.json`.

The evaluator's `judge/` directory is the LLM judge that grades the finding of a `detect` run with `--detect-grader judge` (the default grader, `vulngym`, compares locations instead): its prompts, rubric and read-only tools on the pristine tree. `calibration/` holds the cases and expected scores that the judge is calibrated against; see [Grading a finding](/concepts/grading#grading-a-finding).

## images/

| Directory | Purpose |
|-----------|---------|
| `base-images/` | Toolchain images: `generic-c`, `generic-go`, `generic-rust`, `generic-node` (TypeScript and JavaScript tasks), `generic-jvm` (Java tasks), `generic-dotnet` (C# tasks), `generic-python` (Python tasks) |
| `litellm/` | LiteLLM proxy image, configured from `models/` |
| `runtime/` | The daemon and the entrypoint, in an image that other images copy them from |
| `sandbox/` | Tool layer for sandbox mode (agent and project in one container) |
| `sidecar-agent/` | Tool layer for the agent container in sidecar mode |
| `sidecar-case/` | Tool layer for the task container in sidecar mode |
| `common/` | Scripts shared by the tool layers |

## agents/

Each agent is a folder with an `agent.yaml` and a `Dockerfile` that builds on the tool layer; [Add an agent](/guides/add-an-agent) shows how to write one:

```
agents/
├── claude-code/
│   ├── claude-code-sse/   # Wrapper that runs Claude Code and writes dialog.jsonl
│   ├── agent.yaml
│   └── Dockerfile
├── codex/
├── opencode/
├── pi/                    # pi on its own Node.js (runtime/), its wrapper pi-sse/, and a setting in agent.yaml
├── dummy/                 # Does nothing; for testing the pipeline
└── reference/             # Applies the task's known fix; for checking tasks
```

## models/

LLM model configurations, read by the LiteLLM proxy:

```
models/
├── anthropic-claude.yaml    # Anthropic models
├── google-gemini.yaml       # Google models
├── openai-gpt.yaml          # OpenAI models
├── openrouter.yaml          # models reached through OpenRouter
└── xai-grok.yaml            # xAI models
```

See [Add a model](/guides/add-a-model) for the format.

## datasets/pilot/

One folder per task, named after the task ID, next to `dataset.yaml` (the
dataset version, name and license), `manifest.json` (generated by `ssebench dataset manifest`)
and `images.lock.json` (the digests of the published case images, written by `ssebench dataset lock`).
See [Dataset manifest](/dataset/manifest) for the format of each file, and [Add a task](/guides/add-a-task) to contribute a task.

```
datasets/pilot/<task-id>/
├── Dockerfile           # Case image: the project at the vulnerable commit
└── sse/
    ├── config.yaml      # Task config
    ├── build.sh         # Build script
    ├── run.sh           # Runs a PoC
    ├── test.sh          # Runs the tests
    ├── pocs/            # Proof-of-concept inputs
    ├── reports/         # The issue or crash report given to the agent
    ├── hints.yaml       # Optional: what hint levels 1 to 4 add
    └── diffs/           # Reference patch and hidden tests (never shown to the agent)
```

A task that supports the `detect` kind also has a reference finding, which is never shown to the agent, and one that supports `exploit` a workspace for the proof of concept; see [Task kinds](/concepts/task-kinds#declaring-kinds-in-a-task).

## docs/

Documentation source (VitePress), one directory per section. See
[Writing documentation](/contributing/documentation).

```
docs/
├── .vitepress/
│   └── config.mts      # Site configuration: navigation, sidebar, search
├── getting-started/
├── concepts/
├── guides/
├── dataset/
├── reference/
├── webui/
├── deployment/
├── contributing/
└── index.md            # Homepage
```

## Next steps

- [Quickstart](/getting-started/quickstart): set up a clone and run your first task
- [Architecture](/concepts/architecture): how the components fit together
