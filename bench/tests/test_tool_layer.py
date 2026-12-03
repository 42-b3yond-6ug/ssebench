import re
import subprocess
from pathlib import Path

import pytest

from ssebench import paths, settings
from ssebench.middleware import tools
from ssebench.middleware.tools import (
    RUNTIME_IMAGE_ENV,
    SandboxToolLayer,
    SidecarToolLayerAgentRuntime,
    SidecarToolLayerEnvironment,
    ToolLayer,
    ToolLayerContext,
    runtime_build_args,
    runtime_image,
)
from ssebench.pipe import REGISTRY, TAG

CHECKOUT = Path(__file__).resolve().parents[2]
LAYERS = [
    (SandboxToolLayer, "case:1"),
    (SidecarToolLayerAgentRuntime, None),
    (SidecarToolLayerEnvironment, "case:1"),
]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(paths.HOME_ENV, str(CHECKOUT))
    monkeypatch.setattr(settings, "dotenv", dict)
    monkeypatch.delenv(RUNTIME_IMAGE_ENV, raising=False)
    monkeypatch.setattr(tools, "runtime_takes_agent_settings", lambda image: True)


def test_a_checkout_compiles_the_runtime_by_default() -> None:
    assert runtime_build_args(CHECKOUT) == []


def test_an_image_can_stand_in_for_the_runtime_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(RUNTIME_IMAGE_ENV, "registry.test/ssebench/runtime:1.0.0")

    assert runtime_build_args(CHECKOUT) == [
        "--build-context",
        "runtime=docker-image://registry.test/ssebench/runtime:1.0.0",
    ]


def test_a_runtime_image_from_before_agent_settings_makes_a_tool_layer_without_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RUNTIME_IMAGE_ENV, "registry.test/ssebench/runtime:1.0.0")
    monkeypatch.setattr(tools, "runtime_takes_agent_settings", lambda image: False)

    # The tool layer's label then says its entrypoint ignores settings, and the CLI refuses them.
    assert runtime_build_args(CHECKOUT) == [
        "--build-context",
        "runtime=docker-image://registry.test/ssebench/runtime:1.0.0",
        "--build-arg",
        "AGENT_SETTINGS=0",
    ]


def test_the_configured_image_wins_over_the_published_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert runtime_build_args(tmp_path) == ["--build-context", f"runtime=docker-image://{runtime_image()}"]

    monkeypatch.setenv(RUNTIME_IMAGE_ENV, "registry.test/ssebench/runtime:1.0.0")

    assert runtime_build_args(tmp_path)[1] == "runtime=docker-image://registry.test/ssebench/runtime:1.0.0"


@pytest.mark.parametrize(("layer", "base"), LAYERS)
def test_every_tool_layer_uses_the_configured_image(
    monkeypatch: pytest.MonkeyPatch, layer: type[ToolLayer], base: str | None
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0)
    )
    monkeypatch.setenv(RUNTIME_IMAGE_ENV, "registry.test/ssebench/runtime:1.0.0")

    _ = layer(ToolLayerContext(task_name="gjson-196-bf4efcb", source_dir="/src/gjson")).docker_image(base)

    [command] = commands
    contexts = [command[i + 1] for i, arg in enumerate(command) if arg == "--build-context"]
    assert "runtime=docker-image://registry.test/ssebench/runtime:1.0.0" in contexts


@pytest.mark.parametrize(("layer", "base"), LAYERS)
def test_every_tool_layer_builds_for_the_run_platform(
    monkeypatch: pytest.MonkeyPatch, layer: type[ToolLayer], base: str | None
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0)
    )

    for platform in ("linux/arm64", None):
        context = ToolLayerContext(task_name="gjson-196-bf4efcb", source_dir="/src/gjson", platform=platform)
        _ = layer(context).docker_image(base)

    with_platform, without = commands
    assert [with_platform[i + 1] for i, arg in enumerate(with_platform) if arg == "--platform"] == ["linux/arm64"]
    assert "--platform" not in without


@pytest.mark.parametrize("layer", [SandboxToolLayer, SidecarToolLayerEnvironment])
def test_the_task_layers_pass_the_language_to_the_build(
    monkeypatch: pytest.MonkeyPatch, layer: type[ToolLayer]
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0)
    )

    context = ToolLayerContext(task_name="defu-3942bfb", source_dir="/src/defu", language="typescript")
    _ = layer(context).docker_image("case:1")

    [command] = commands
    assert "LANGUAGE=typescript" in [command[i + 1] for i, arg in enumerate(command) if arg == "--build-arg"]


def just_images() -> dict[str, str]:
    """The image name that `just runtime-images` gives each Dockerfile it builds, with the variables filled in."""
    text = (CHECKOUT / "just" / "infra.just").read_text().replace("\\\n", " ")
    recipe = text[text.index("\nruntime-images:") :].split("\n\n")[0]
    images: dict[str, str] = {}
    for line in recipe.splitlines():
        if "docker buildx build" not in line:
            continue
        dockerfile = re.search(r"-f (\S+)", line)
        tag = re.search(r'-t "([^"]+)"', line)
        assert dockerfile and tag, line
        images[dockerfile.group(1)] = tag.group(1).replace("{{registry}}", REGISTRY).replace("{{version}}", TAG)
    return images


def test_the_recipe_names_the_runtime_image_after_the_image_that_holds_the_daemon() -> None:
    assert just_images()["images/runtime/Dockerfile"] == runtime_image()


def test_the_recipe_names_the_sidecar_agent_image_as_a_run_does(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or subprocess.CompletedProcess(cmd, 0)
    )

    built = SidecarToolLayerAgentRuntime(ToolLayerContext(task_name="t", source_dir="/src")).docker_image(None)

    assert just_images()["images/sidecar-agent/Dockerfile"] == built
    assert built != runtime_image()
