# Testing and CI

Pull requests get a light CI gate that finishes in a few minutes. The heavy
checks, the ones that build images, start containers or a cluster, run on your
machine before you ask for review, and in CI every week, on release tags and on
demand. GitHub runners are slow and the Actions budget is limited; a 48-core
workstation with Docker is faster than either.

## What a pull request runs

The CI workflow (`.github/workflows/ci.yml`) runs only the jobs whose paths
your change touches, and `ci-ok` aggregates them. It is the one required check.

| Job | Checks |
|---|---|
| Secret scan | gitleaks over the new commits |
| Version pins | every component carries `VERSION`; the Rust images match `rust-toolchain.toml` |
| Python | ruff, basedpyright and pytest |
| Rust | `cargo fmt`, clippy and `cargo test` |
| Go | gofmt, `go vet` and `go test` |
| Web UI | `tsc` and Vite build, `bun test`, Prettier and ESLint |
| Docs | the generated reference pages are current, and the VitePress build passes |
| Dataset | task configs, `manifest.json`, `images.lock.json`, the JSON Schemas and `THIRD_PARTY.md` |
| Helm chart | `helm lint`, `kubeconform` on every values variant, and `helm package` |
| Reference docs | the tests in `tools/docs`, which scan the sources of every language for environment variables; only when the Python job, which includes them, doesn't run |
| Nix hashes | the dependency hashes in `nix/` match `go.sum` and `bun.lock` |

## Verify before review

`just verify` runs the heavy checks on your machine and mirrors the CI jobs that
pull requests skip. It needs Docker with buildx, uv, Go and jq; the parts that
need more say so, and a part whose tools are missing is skipped with a message
rather than failing. `kind`, `kubectl`, `helm`, `jq` and `go` come from nixpkgs
when you have Nix and they are not on your `PATH`.

```sh
just verify                  # every part, four at a time
just verify e2e kind         # only these parts
just verify --since origin/main dataset
just verify -j 2 --prune     # fewer at once; remove the images when done
just verify --list
```

| Part | What it does | CI job it mirrors |
|---|---|---|
| `e2e` | The `dummy` agent on a pilot task in sandbox and in sidecar mode, with the graded result checked; `exploit` runs of the example task `tests/datasets/example/gjson-196-bf4efcb-example`, the `reference` agent in sandbox mode and the `dummy` agent in sidecar mode; the integrity bypass tests against both modes; what a run's proxy key opens in LiteLLM (`tests/integrity/test_run_key.py`); an image build next to what an agent can leave in a run's archive (`tests/integrity/test_build_context.py`); whole runs that end without a grade, because of the patch or for another reason (`tests/integrity/test_ungraded.py`); the `reference` agent on the Java example task, every check passing; and `ssebench dataset verify` on the C# and Python example tasks, which grades repair, exploit and detect with the `reference` and `dummy` agents | Verify: end-to-end smoke run |
| `sdk` | The Python SDK against the daemon, in a container | Verify: SDK integration |
| `kind` | `helm lint`, then the chart on a kind cluster with Calico and a pilot task with the `reference` agent, from `ssebench run` and from the web UI, and the web UI's assistant in a run's pod (`tests/helm/smoke.sh`) | Helm: install on kind |
| `nix` | `nix flake check` | Verify: Nix flake check |
| `agents` | Every bundled agent runs offline against a stub model, in both modes; the built-in tools of Claude Code, Codex, OpenCode and pi search, read, write and edit offline; no agent has a web search; OpenCode asks the user no question; on the Node example task the agent works with the task's Node.js; and on the Gradle example task the agent builds and tests offline, and grading uses a Gradle home of its own (`uv run pytest tests/agents -m agents`) | none |
| `images` | The base, runtime, LiteLLM, catalog and web UI images, for linux/amd64 | Images |
| `binaries` | The daemon, entrypoint, catalog and pty-proxy for linux/amd64 and linux/arm64, and their versions | Binaries |
| `dataset` | `ssebench dataset verify --changed-since <rev>`: the tasks your branch changes, and the tasks whose base image it changes; `--since` or `VERIFY_SINCE` sets the revision, `origin/main` by default | Dataset |

The integrity bypass tests start every container with 4 GiB of memory and at
most 8 CPUs, or the host's CPU count when that is lower, as Docker refuses a
limit above it. They run up to four checks at once, each in containers of its
own; `--jobs 1` runs them one after the other. They and the `e2e` and `agents`
parts use the fixture datasets in
[`tests/datasets/`](https://github.com/42-b3yond-6ug/ssebench/tree/main/tests/datasets),
which are not benchmark datasets: `example/` has a task of every task kind,
`node-example/` a TypeScript task, `java-example/` a Java task built with Maven,
`gradle-example/` one built with Gradle, `csharp-example/` a C# task and
`python-example/` a Python task.

The bypass tests of a task [exported to Harbor](/guides/harbor) are in
`tests/integrity/harbor/`, outside `just verify`, since they need Harbor. They
export the example task, attack it from the agent's container in Harbor trials,
and check that Harbor's `oracle` agent scores 1 and its `nop` agent 0. Build the
example's tool image, install Harbor, and point the tests at it; the `detect`
trials graded by the judge also need `SSEBENCH_JUDGE_API_KEY`:

```sh
uv run ssebench dataset export tests/datasets/example --format harbor --out /tmp/harbor-example --build
uv tool install harbor==0.28.0
SSEBENCH_INTEGRITY_HARBOR=$(command -v harbor) uv run pytest tests/integrity/harbor -m integrity
```

Run the parts that cover what you changed, or everything for a change to the
runtime, the images, the chart or the build. A change to a task needs `dataset`.

Every part is isolated, so `just verify` can run next to other work on the same
Docker daemon. A part has its own image prefix (`ssebench-dev/verify-<id>/<part>`),
Compose project, LiteLLM port (a free one from 4100 to 4999), kind cluster and
kubeconfig, and its own generated proxy keys; the provider keys are fake, and no
part calls a model. `<id>` comes from the path of the checkout; set `VERIFY_ID`
to run two verifications in one checkout. A part removes the containers,
networks, volumes and cluster it created. Its images stay as a build cache, so
the next run is faster; `--prune` or `just verify-clean` removes them.

Logs are in `.verify/<time>/<part>.log` (`.verify/latest` points at the newest,
and the directory is ignored by git). The run ends with a summary of each part's
result, duration and log. `e2e` runs five lanes side by side, `sandbox`,
`sidecar`, `java`, `csharp` and `python`, each with its own log,
`e2e.<lane>.log`. `agents` splits its tests the same way, by agent and by file:

```text
PART       RESULT     TIME  LOG
kind       PASS      9m41s  .verify/20260930-151526/kind.log
...
verify: passed
```

The exit status is 0 only when no part failed. Environment variables:
`VERIFY_JOBS` (parts at a time, 4), `VERIFY_BUILD_JOBS` (image builds at a time
in `images`, 4), `VERIFY_E2E_JOBS` and `VERIFY_AGENTS_JOBS` (lanes of `e2e` and
of `agents` at a time, 3), `VERIFY_DATASET_JOBS` (runs at a time, 2),
`VERIFY_SINCE`, `VERIFY_ID` and `VERIFY_PRUNE=1`.

State what you ran in the pull request, on the "Verified locally" line of the
template: the parts and their result, for example `just verify e2e kind: pass`.
A reviewer may ask for a part that your change touches and you skipped.

## What runs in CI besides the gate

Apart from the CI gate, none of these workflows runs for pull requests.

| Workflow and job | Main push | Weekly | Release tag | Manual |
|---|---|---|---|---|
| CI (the gate) | yes | no | no | no |
| Verify: end-to-end smoke run, SDK integration, Nix flake check | no | yes | yes | yes |
| Helm: install on kind and run a task | no | yes | yes | yes |
| Dataset: verify every task | no | yes | yes, and publishes the case images | yes, and publishes with `publish` |
| Images: build | no | yes, every image, nothing pushed | yes, every image, and pushes | yes, nothing pushed |
| Images: publish | the images whose inputs changed | no | yes | no |
| Binaries | no | yes | yes, from the Release workflow | yes |
| Release | no | no | yes | dry run |
| Docs: deploy | when `docs/` changed | no | yes, from the Release workflow | yes |

The weekly runs are on Monday mornings (UTC), on `main`. Start any of them by
hand, on a branch or on `main`:

```sh
gh workflow run verify.yml --ref my-branch
gh workflow run helm.yml --ref my-branch
gh workflow run dataset.yml --ref my-branch -f tasks="gjson-196-bf4efcb"
gh workflow run images.yml --ref my-branch -f platforms=linux/amd64,linux/arm64
gh workflow run binaries.yml --ref my-branch
gh run list --limit 10
gh run watch
```

A failing weekly run means `main` drifted since the last one, for example an
upstream base image or download changed. Read the failed job's log
(`gh run view <id> --log-failed`) and fix it in a pull request. None of these
workflows blocks a release: check that the runs of the release commit are green
before you tag it (`gh run list --branch main`, or run `just verify` on it).

## Why the split

The last measured day of CI spent more than a third of its minutes on the kind
install, a quarter on the end-to-end smoke run, and most of the rest on Nix, the
binaries and the image builds. Lint, unit tests and the docs build were under a
tenth. The light gate keeps the feedback fast and cheap, and the checks that
need Docker run where Docker is fast.
