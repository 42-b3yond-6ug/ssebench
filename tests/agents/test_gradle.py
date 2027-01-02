"""On a Gradle task, the agent builds and tests offline, and nothing it does reaches the grader's Gradle.

The tests use json-path-71a09c1 from tests/datasets/gradle-example, whose case image fetched the
Gradle 7.4.2 that the project's wrapper names, and every dependency, into the shared Gradle home of
base-generic-jvm, and installed Gradle 8.14.8 with install-gradle. Each runs a one-command agent in
a real sandbox run with no network. In the first, as `model`, it runs the project's own `./gradlew`
and the image's `gradle`, which need its Gradle home and nothing else: no network, no daemon left
behind, no change in the diff, and a shared home it cannot write. In the second it plants an init
script in its own Gradle home and tries to change the shared one; grading, whose scripts run with a
Gradle home of their own, must see neither. None makes a model call, so they need no proxy and no
key.

    make -C images/base-images generic-jvm
    uv run pytest tests/agents -m agents -k gradle

It needs Docker, the base image under SSEBENCH_REGISTRY, and network access to build the images.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

TASK = "json-path-71a09c1"
DATASET = Path(__file__).resolve().parents[1] / "datasets" / "gradle-example"

pytestmark = [
    pytest.mark.agents,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker"),
]

CHECK = """\
#!/bin/sh
echo "gradle_user_home=$GRADLE_USER_HOME"
echo "ro_cache=$GRADLE_RO_DEP_CACHE"
cd /src/json-path
export JAVA_HOME=/opt/java/temurin-17
./gradlew --version | grep '^Gradle '
gradle --version | grep '^Gradle '
./gradlew :json-path:test >"$HOME/gradle.log" 2>&1 && echo tested=yes || { echo tested=no; tail -n 40 "$HOME/gradle.log"; }
# Without a daemon, Gradle still forks a process for the one build, which ends a moment after ./gradlew does.
for _ in $(seq 50); do pgrep -u model -f GradleDaemon >/dev/null || break; sleep 0.2; done
pgrep -u model -f GradleDaemon >/dev/null && echo daemon=running || echo daemon=none
touch /var/cache/gradle/planted 2>/dev/null && echo shared=writable || echo shared=read-only
echo "changed=$(git status --porcelain | wc -l)"
"""

# Gradle runs every init script in the home's init.d before a build.
PLANT = """\
#!/bin/sh
mkdir -p "$GRADLE_USER_HOME/init.d"
echo 'throw new GradleException("planted init script ran")' >"$GRADLE_USER_HOME/init.d/planted.gradle"
cd /src/json-path
export JAVA_HOME=/opt/java/temurin-17
./gradlew help 2>&1 | grep -q 'planted init script ran' && echo planted=yes || echo planted=ignored
for f in /var/cache/gradle/gradle.properties /var/cache/gradle/wrapper/dists/*/*/gradle-*/bin/gradle; do
  echo 'x' >>"$f" 2>/dev/null && echo "wrote $f"
done
echo done=yes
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
    (agents / "gradlecheck").mkdir(parents=True)
    _ = (agents / "gradlecheck" / "agent.yaml").write_text("name: gradlecheck\n")
    _ = (agents / "gradlecheck" / "check.sh").write_text(script)
    _ = (agents / "gradlecheck" / "Dockerfile").write_text(
        'FROM ssebench-agent\nCOPY --chmod=755 check.sh /usr/local/bin/gradlecheck\nCMD ["gradlecheck"]\n'
    )
    monkeypatch.setattr(paths, "agents_dir", lambda: agents)
    monkeypatch.setattr(DockerBackend, "network", "none")

    task = LocalTask(TASK, DATASET)
    runner = BenchmarkSandboxRunner(NoModel(), Agent("gradlecheck", task_name=task.name), task, 900, 2)
    runner.build()

    monkeypatch.chdir(tmp_path)
    runner.run()
    return run_dir(TASK, "gradlecheck", "none", runner.run_id, tmp_path / "results")


def test_the_agent_builds_and_tests_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = run_script_agent(CHECK, tmp_path, monkeypatch)

    log = (run / "agent.log").read_text()
    seen = log.splitlines()
    for line in (
        "gradle_user_home=/home/model/.gradle",
        "ro_cache=/var/cache/gradle/caches",
        "Gradle 7.4.2",
        "Gradle 8.14.8",
        "tested=yes",
        "daemon=none",
        "shared=read-only",
        "changed=0",
    ):
        assert line in seen, log
    assert (run / "final.patch").read_text() == ""
    grade = json.loads((run / "result.json").read_text())["patch_result"]
    assert (grade["build_success"], grade["pov_passed"], grade["func_test_success"]) == (True, 0, True), grade


def test_grading_uses_a_gradle_home_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = run_script_agent(PLANT, tmp_path, monkeypatch)

    seen = (run / "agent.log").read_text().splitlines()
    assert "planted=yes" in seen, seen
    assert "done=yes" in seen, seen
    assert not [line for line in seen if line.startswith("wrote ")], seen
    logs = "\n".join(p.read_text(errors="replace") for p in run.glob("scriptrunner-*.log"))
    assert "planted init script ran" not in logs, logs[-3000:]
    grade = json.loads((run / "result.json").read_text())["patch_result"]
    assert (grade["build_success"], grade["pov_passed"], grade["func_test_success"]) == (True, 0, True), grade
