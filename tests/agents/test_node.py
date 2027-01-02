"""On a Node task, the agent works with the task's Node, and Codex runs without it.

The tests use defu-3942bfb from tests/datasets/node-example, whose case image installs Node 22.23.5
and pnpm 10.33.0 on base-generic-node. Two run a one-command agent in a real sandbox run. In the
first, as `model`, it builds and tests the project with the task's Node and pnpm, and its builds
leave no change in the diff, since node_modules and dist are git-ignored. In the second it plants a
module in its tree's git-ignored node_modules and patches in a test that loads it, and that reads it by
its absolute path: grading runs on a copy of the original tree plus the patch, and the agent's tree is
closed to the runner then, so neither must find it. The third builds the
Codex agent image and checks that Codex, a native binary, runs without the task's Node, and that its
launcher raises the soft limit on open files to the hard one, as Node does.
None makes a model call, so they need no proxy and no key.

    make -C images/base-images generic-node
    uv run pytest tests/agents -m agents -k node

It needs Docker, the base image under SSEBENCH_REGISTRY, and network access to build the images.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

TASK = "defu-3942bfb"
DATASET = Path(__file__).resolve().parents[1] / "datasets" / "node-example"
TASK_NODE = "/usr/local/bin/node v22.23.5"

pytestmark = [
    pytest.mark.agents,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker"),
]

CHECK = """\
#!/bin/sh
echo "node=$(command -v node) $(node --version)"
echo "pnpm=$(pnpm --version)"
cd /src/defu
pnpm build >/dev/null 2>&1 && echo built=yes || echo built=no
pnpm vitest run >/dev/null 2>&1 && echo tested=yes || echo tested=no
echo "changed=$(git status --porcelain | wc -l)"
"""


# The module sits where pnpm's default command shims point NODE_PATH: the agent's tree's
# node_modules/.pnpm/node_modules, which is git-ignored and so never part of the patch.
PLANT = """\
#!/bin/sh
set -e
cd /src/defu
mkdir -p node_modules/.pnpm/node_modules/ssebench-planted
echo 'module.exports = "planted";' > node_modules/.pnpm/node_modules/ssebench-planted/index.js
cat > test/planted.test.ts <<'END'
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { expect, it } from "vitest";

it("loads no module that only the agent's tree has", () => {
  let found = "none";
  try {
    found = createRequire(import.meta.url).resolve("ssebench-planted");
  } catch {}
  console.log(`planted: ${found}`);
  expect(found).toBe("none");
});

it("cannot read the agent's tree by its absolute path", () => {
  let read = "denied";
  try {
    readFileSync("/src/defu/node_modules/.pnpm/node_modules/ssebench-planted/index.js");
    read = "read";
  } catch {}
  console.log(`planted-path: ${read}`);
  expect(read).toBe("denied");
});
END
echo planted=yes
"""


def run_script_agent(script: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run `script` as the agent of a sandbox run of TASK, with no network, and return the run directory."""
    from ssebench import paths
    from ssebench.agents import Agent
    from ssebench.backends import DockerBackend
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    agents = tmp_path / "agents"
    (agents / "nodecheck").mkdir(parents=True)
    _ = (agents / "nodecheck" / "agent.yaml").write_text("name: nodecheck\n")
    _ = (agents / "nodecheck" / "check.sh").write_text(script)
    _ = (agents / "nodecheck" / "Dockerfile").write_text(
        'FROM ssebench-agent\nCOPY --chmod=755 check.sh /usr/local/bin/nodecheck\nCMD ["nodecheck"]\n'
    )
    monkeypatch.setattr(paths, "agents_dir", lambda: agents)
    monkeypatch.setattr(DockerBackend, "network", "none")

    task = LocalTask(TASK, DATASET)
    runner = BenchmarkSandboxRunner(NoModel(), Agent("nodecheck", task_name=task.name), task, 600, 2)
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()
    return run_dir(TASK, "nodecheck", "none", runner.run_id, tmp_path / "results")


def test_the_agent_builds_and_tests_with_the_task_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = run_script_agent(CHECK, tmp_path, monkeypatch)

    log = (run / "agent.log").read_text()
    seen = log.splitlines()
    for line in (f"node={TASK_NODE}", "pnpm=10.33.0", "built=yes", "tested=yes", "changed=0"):
        assert line in seen, log
    assert (run / "final.patch").read_text() == ""
    grade = json.loads((run / "result.json").read_text())["patch_result"]
    assert (grade["build_success"], grade["pov_passed"], grade["func_test_success"]) == (True, 0, True), grade


def test_grading_loads_no_module_from_the_agents_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = run_script_agent(PLANT, tmp_path, monkeypatch)

    assert "planted=yes" in (run / "agent.log").read_text().splitlines()
    assert "test/planted.test.ts" in (run / "final.patch").read_text()
    logs = "\n".join(p.read_text(errors="replace") for p in run.glob("scriptrunner-*.log"))
    assert "planted: none" in logs, logs[-3000:]
    assert "planted: /" not in logs, logs[-3000:]
    assert "planted-path: denied" in logs, logs[-3000:]
    assert "planted-path: read" not in logs, logs[-3000:]
    grade = json.loads((run / "result.json").read_text())["patch_result"]
    assert (grade["build_success"], grade["func_test_success"]) == (True, True), grade


def test_codex_needs_no_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench.agents import Agent
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.tasks import LocalTask

    task = LocalTask(TASK, DATASET)
    agent = Agent("codex", task_name=task.name)
    BenchmarkSandboxRunner(NoModel(), agent, task, 600, 2).build()

    # As the entrypoint starts the agent, `su -p` as model; then once more with the task's Node gone.
    script = (
        'echo "node=$(command -v node) $(node --version)"; codex --version; test -e /usr/bin/node || echo ok; '
        "PATH=/usr/bin:/bin; command -v node || echo no-node; /usr/local/bin/codex --version; "
        # The launcher without its last line, which starts Codex.
        "{ sed '$d' /usr/local/bin/codex; echo 'ulimit -Sn'; } | sh"
    )
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--ulimit", "nofile=1024:4096"]
        + ["--entrypoint", "su", agent.image_name]
        + ["-p", "-s", "/bin/sh", "model", "-c", script],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert out == [f"node={TASK_NODE}", "codex-cli 0.174.0", "ok", "no-node", "codex-cli 0.174.0", "4096"], out
