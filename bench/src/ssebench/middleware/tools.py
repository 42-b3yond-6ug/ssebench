import logging
import subprocess
from abc import ABC
from dataclasses import dataclass, field
from pathlib import Path
from typing import final, override

from ssebench import paths, settings
from ssebench.arch import platform_args
from ssebench.pipe import REGISTRY, TAG, TASK_IMAGES, DockerLayerMixin
from ssebench.version import VERSION

DOCKER_IMAGE_PREFIX_SANDBOX = f"{TASK_IMAGES}/tool"
DOCKER_IMAGE_PREFIX_SIDECAR_AGENTRT = f"{TASK_IMAGES}/tool-sidecar-agent"
DOCKER_IMAGE_PREFIX_SIDECAR_ENVIRON = f"{TASK_IMAGES}/tool-sidecar"

RUNTIME_IMAGE_ENV = "SSEBENCH_RUNTIME_IMAGE"

AGENT_SETTINGS_LABEL = "ssebench.agent-settings"
"""Set to `1` on a runtime image and a tool layer whose entrypoint gives the agent its settings."""


def sandbox_image_name(task_name: str) -> str:
    """The tool image of a sandbox run: the case image with the runtime, before the agent is added."""
    return f"{DOCKER_IMAGE_PREFIX_SANDBOX}/{task_name.lower()}:{TAG}"


def sidecar_environment_image_name(task_name: str) -> str:
    """The environment image of a sidecar run: the case image with the daemon."""
    return f"{DOCKER_IMAGE_PREFIX_SIDECAR_ENVIRON}/{task_name.lower()}:{TAG}"


logger = logging.getLogger(__name__)


def runtime_image() -> str:
    """The published image of this version that holds the daemon and the entrypoint."""
    return f"{REGISTRY}/runtime:{TAG}"


def runtime_build_args(build_root: Path) -> list[str]:
    """`docker buildx build` arguments that take the daemon and the entrypoint from a runtime image.

    The Dockerfiles of the tool layers build both from source unless a `runtime` build context replaces
    that stage. A home without their sources, as in an installation without a checkout, cannot build them
    and uses the published image of this version. `SSEBENCH_RUNTIME_IMAGE` names another image to use in
    either case, which also saves compiling in a checkout.
    """
    image = settings.get(RUNTIME_IMAGE_ENV)
    if not image:
        if (build_root / "sdk" / "daemon").is_dir() and (build_root / "runtime" / "entrypoint").is_dir():
            return []
        image = runtime_image()
    args = ["--build-context", f"runtime=docker-image://{image}"]
    if not runtime_takes_agent_settings(image):
        # The tool layer labels itself as giving the agent its settings; an older entrypoint does not.
        args += ["--build-arg", "AGENT_SETTINGS=0"]
    return args


def runtime_takes_agent_settings(image: str) -> bool:
    """Whether the entrypoint of a runtime image gives the agent its settings: the image has the label."""

    def label() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                f'{{{{ index .Config.Labels "{AGENT_SETTINGS_LABEL}" }}}}',
                image,
            ],
            capture_output=True,
            text=True,
        )

    found = label()
    if found.returncode != 0:
        # The build would pull it anyway.
        _ = subprocess.run(["docker", "pull", "--quiet", image], capture_output=True, text=True)
        found = label()
    return found.returncode == 0 and found.stdout.strip() == "1"


@dataclass(frozen=True, kw_only=True)
class ToolLayerContext:
    """What a tool layer is told about the run it builds an image for."""

    task_name: str
    """The task ID, for example `gjson-196-bf4efcb`."""
    source_dir: str
    """Absolute path of the project source inside the case image."""
    language: str = ""
    """The task's language from its validated config, such as `typescript`; empty when unknown."""
    build_root: Path = field(default_factory=paths.home)
    """The SSEBench home, which holds `images/`, `runtime/` and `sdk/`; the built-in layers use it as build context."""
    plugins: tuple[str, ...] = ()
    """Plugins to install into the tool layer, by folder name; empty installs none."""
    platform: str | None = None
    """The `linux/<arch>` platform of the run, that of the case image; None builds for the Docker host's own."""


class ToolLayer(DockerLayerMixin, ABC):
    """The layer that adds the SSEBench runtime to an image.

    In sandbox mode it sits between the case image and the agent image: `docker_image` receives
    the case image as `base` and returns the image the agent layer is built on.
    """

    def __init__(self, context: ToolLayerContext):
        self.context = context

    @override
    def describe(self) -> str:
        return f"SSEBench tool layer image of task {self.context.task_name}"


@final
class SandboxToolLayer(ToolLayer):
    @override
    def docker_image(self, base: str | None) -> str:
        if base is None:
            raise RuntimeError("SandboxToolLayer requires a case image as base")

        docker_image_name = sandbox_image_name(self.context.task_name)

        logger.info(f"Building sandbox image {docker_image_name}...")
        docker_file = self.context.build_root / "images/sandbox/Dockerfile"
        if not docker_file.exists():
            raise FileNotFoundError(f"Sandbox Dockerfile not found at {docker_file}")
        subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                *platform_args(self.context.platform),
                "--build-context",
                f"case-image=docker-image://{base}",
                *runtime_build_args(self.context.build_root),
                "--build-arg",
                f"SOURCE_DIR={self.context.source_dir}",
                "--build-arg",
                f"LANGUAGE={self.context.language}",
                "--build-arg",
                f"VERSION={VERSION}",
                "--build-arg",
                f"PLUGINS={' '.join(self.context.plugins)}",
                "-t",
                docker_image_name,
                "-f",
                str(docker_file),
                "--load",
                str(self.context.build_root),
            ],
            check=True,
        )
        logger.info(f"Successfully built sandbox image {docker_image_name}.")
        return docker_image_name


@final
class SidecarToolLayerAgentRuntime(ToolLayer):
    @override
    def docker_image(self, base: str | None) -> str:
        if base is not None:
            raise RuntimeError("SidecarToolLayerAgentRuntime does not accept a base image")

        docker_image_name = f"{DOCKER_IMAGE_PREFIX_SIDECAR_AGENTRT}:{TAG}"

        logger.info(f"Building sidecar agent runtime image {docker_image_name}...")
        docker_file = self.context.build_root / "images/sidecar-agent/Dockerfile"
        if not docker_file.exists():
            raise FileNotFoundError(f"Sidecar agent Dockerfile not found at {docker_file}")
        subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                *platform_args(self.context.platform),
                *runtime_build_args(self.context.build_root),
                "--build-arg",
                f"VERSION={VERSION}",
                "-t",
                docker_image_name,
                "-f",
                str(docker_file),
                "--load",
                str(self.context.build_root),
            ],
            check=True,
        )
        logger.info(f"Successfully built sidecar agent runtime image {docker_image_name}.")
        return docker_image_name


@final
class SidecarToolLayerEnvironment(ToolLayer):
    @override
    def docker_image(self, base: str | None) -> str:
        if base is None:
            raise RuntimeError("SidecarToolLayerEnvironment requires a case image as base")

        docker_image_name = sidecar_environment_image_name(self.context.task_name)

        logger.info(f"Building sidecar environment image {docker_image_name}...")
        docker_file = self.context.build_root / "images/sidecar-case/Dockerfile"
        if not docker_file.exists():
            raise FileNotFoundError(f"Sidecar environment Dockerfile not found at {docker_file}")
        subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                *platform_args(self.context.platform),
                "--build-context",
                f"case-image=docker-image://{base}",
                *runtime_build_args(self.context.build_root),
                "--build-arg",
                f"SOURCE_DIR={self.context.source_dir}",
                "--build-arg",
                f"LANGUAGE={self.context.language}",
                "-t",
                docker_image_name,
                "-f",
                str(docker_file),
                "--load",
                str(self.context.build_root),
            ],
            check=True,
        )
        logger.info(f"Successfully built sidecar environment image {docker_image_name}.")
        return docker_image_name
