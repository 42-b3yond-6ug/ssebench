"""base-generic-jvm has no build tool that a task does not install, and a task can pin its Maven.

A build tool's lib/ holds release jars of the libraries it uses, which the agent can read. The first
test checks that the base image has Maven, its default, and no Gradle. The second builds an image
that pins Maven 3.3.9 with install-maven, as a task whose project is in the default Maven's lib/
would: the default's jars are gone, and the old Maven fetches into the shared repository and then
resolves from it with no network, although it reads no MAVEN_ARGS.

    make -C images/base-images generic-jvm
    uv run pytest tests/agents -m agents -k jvm_tools

It needs Docker, the base image under SSEBENCH_REGISTRY, and network access to build the image.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.agents,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker"),
]

# The base image that the Java fixture pins, so that both use the same build.
FIXTURE = Path(__file__).resolve().parents[1] / "datasets" / "java-example" / "tinystore-traversal" / "Dockerfile"
BASE = re.search(r"^FROM \$\{SSEBENCH_REGISTRY\}/(\S+)", FIXTURE.read_text(), re.M).group(1)  # pyright: ignore[reportOptionalMemberAccess]

HELP = "org.apache.maven.plugins:maven-help-plugin:3.2.0:evaluate -Dexpression=settings.localRepository -DforceStdout"
PINNED = f"""\
ARG SSEBENCH_REGISTRY
FROM ${{SSEBENCH_REGISTRY}}/{BASE}
RUN install-maven 3.3.9 && \\
    JAVA_HOME=/opt/java/temurin-8 mvn -B -q {HELP} > /tmp/repository
"""


def registry() -> str:
    from ssebench.pipe.registry import REGISTRY

    return REGISTRY


def run(image: str, script: str) -> str:
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout + out.stderr


def test_the_base_image_has_maven_and_no_gradle() -> None:
    seen = run(
        f"{registry()}/{BASE}",
        "command -v gradle || echo gradle=none; test -e /opt/gradle || echo opt-gradle=none; "
        "mvn -v | head -n 1; ls /opt/maven/lib",
    ).splitlines()
    assert "gradle=none" in seen, seen
    assert "opt-gradle=none" in seen, seen
    assert any(line.startswith("Apache Maven 3.9.11") for line in seen), seen
    assert "maven-core-3.9.11.jar" in seen, seen


def test_install_maven_replaces_the_default(tmp_path: Path) -> None:
    image = f"{registry()}/jvm-tools-test:pinned-maven"
    _ = (tmp_path / "Dockerfile").write_text(PINNED)
    _ = subprocess.run(
        ["docker", "build", "-q", "--build-arg", f"SSEBENCH_REGISTRY={registry()}", "-t", image, str(tmp_path)],
        check=True,
    )
    try:
        seen = run(
            image,
            "export JAVA_HOME=/opt/java/temurin-8; mvn -v | head -n 1; ls /opt/maven/lib; "
            "echo repository=$(cat /tmp/repository); "
            f"mvn -o -B -q {HELP} >/dev/null && echo offline=yes || echo offline=no",
        ).splitlines()
    finally:
        _ = subprocess.run(["docker", "rmi", "-f", image], capture_output=True, check=False)
    assert any(line.startswith("Apache Maven 3.3.9") for line in seen), seen
    assert "maven-core-3.3.9.jar" in seen, seen
    assert not [line for line in seen if line.startswith("maven-core-3.9")], seen
    assert "repository=/var/cache/maven/repository" in seen, seen
    assert "offline=yes" in seen, seen
