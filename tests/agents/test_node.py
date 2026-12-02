"""On a Node task, the agent works with the task's Node, and an agent's own Node stays out of the way.

The tests use defu-3942bfb from tests/datasets/node-example, whose case image installs Node 22.23.5
and pnpm 10.33.0 on base-generic-node. The first runs a one-command agent in a real sandbox run: as
`model`, it builds and tests the project with the task's Node and pnpm, and its builds leave no
change in the diff, since node_modules and dist are git-ignored. The second builds the Codex agent
image, which brings its own Node, and checks that the task's Node is still the one on PATH. Neither
makes a model call, so they need no proxy and no key.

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


def test_the_agent_builds_and_tests_with_the_task_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench import paths, stack
    from ssebench.agents import Agent
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.runner.layout import run_dir
    from ssebench.tasks import LocalTask

    agents = tmp_path / "agents"
    (agents / "nodecheck").mkdir(parents=True)
    _ = (agents / "nodecheck" / "agent.yaml").write_text("name: nodecheck\n")
    _ = (agents / "nodecheck" / "check.sh").write_text(CHECK)
    _ = (agents / "nodecheck" / "Dockerfile").write_text(
        'FROM ssebench-agent\nCOPY --chmod=755 check.sh /usr/local/bin/nodecheck\nCMD ["nodecheck"]\n'
    )
    monkeypatch.setattr(paths, "agents_dir", lambda: agents)
    monkeypatch.setattr(stack, "run_network", lambda egress: "none")

    task = LocalTask(TASK, DATASET)
    runner = BenchmarkSandboxRunner(NoModel(), Agent("nodecheck", task_name=task.name), task, 600, 2)
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()

    run = run_dir(TASK, "nodecheck", "none", runner.run_id, tmp_path / "results")
    log = (run / "agent.log").read_text()
    seen = log.splitlines()
    for line in (f"node={TASK_NODE}", "pnpm=10.33.0", "built=yes", "tested=yes", "changed=0"):
        assert line in seen, log
    assert (run / "final.patch").read_text() == ""
    grade = json.loads((run / "result.json").read_text())["patch_result"]
    assert (grade["build_success"], grade["pov_passed"], grade["func_test_success"]) == (True, 0, True), grade


def test_codex_brings_its_own_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ssebench.agents import Agent
    from ssebench.models import NoModel
    from ssebench.runner import BenchmarkSandboxRunner
    from ssebench.tasks import LocalTask

    task = LocalTask(TASK, DATASET)
    agent = Agent("codex", task_name=task.name)
    BenchmarkSandboxRunner(NoModel(), agent, task, 600, 2).build()

    # As the entrypoint starts the agent: `su -p` as model.
    script = 'echo "node=$(command -v node) $(node --version)"; codex --version; test -e /usr/bin/node || echo ok'
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "su", agent.image_name]
        + ["-p", "-s", "/bin/sh", "model", "-c", script],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert out == [f"node={TASK_NODE}", "codex-cli 0.159.2", "ok"], out
