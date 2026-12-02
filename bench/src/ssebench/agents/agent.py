import difflib
import math
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, Literal, final, override

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ssebench import paths
from ssebench.arch import platform_args
from ssebench.errors import UserError
from ssebench.pipe import REGISTRY, TAG, DockerLayerMixin


class AgentError(UserError):
    """The agent is unknown, or its `agent.yaml` is missing or invalid."""


# Settings become environment variables of the agent's process, so they live in a namespace of their own:
# capitals, digits and underscores with at least one underscore, starting with the agent's name (PI_ for pi),
# and never a variable that a loader, a language runtime, git, the shell or SSEBench reads. The entrypoint
# checks the pattern and the prefixes again.
SETTING_NAME = re.compile(r"[A-Z][A-Z0-9]*_[A-Z0-9_]+")
DENIED_PREFIXES = (
    "LD_",
    "DYLD_",
    "SSE_",
    "GIT_",
    "BASH",
    "NODE_",
    "NPM_",
    "PYTHON",
    "PERL",
    "RUBY",
    "JAVA_",
    "CARGO_",
    "RUST",
    "LC_",
    "XDG_",
)
INTEGER = re.compile(r"[0-9]+")
NUMBER = re.compile(r"([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?")
# JavaScript's Number.MAX_SAFE_INTEGER: agents written in JavaScript read integers as doubles.
MAX_SAFE_INTEGER = 2**53 - 1

SettingValue = int | float


class AgentSetting(BaseModel):
    """A setting the agent accepts from `ssebench run --agent-setting`."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    name: str = Field(description="The environment variable the agent reads it from.")
    type: Literal["integer", "number"] = Field(description="`integer`, or `number` (a finite decimal).")
    description: str = Field(default="", description="What the setting does.")
    minimum: float | None = Field(default=None, description="The smallest value allowed.")
    exclusive_minimum: float | None = Field(default=None, description="The value must be greater than this.")
    maximum: float | None = Field(default=None, description="The largest value allowed.")

    @field_validator("name")
    @classmethod
    def name_is_a_setting(cls, v: str) -> str:
        if not SETTING_NAME.fullmatch(v) or v.startswith(DENIED_PREFIXES):
            raise ValueError(
                f"{v!r} is not a name a setting can have: capitals, digits and underscores, such as PI_MAX_CALLS, "
                f"and no name that starts with {', '.join(DENIED_PREFIXES)}"
            )
        return v

    def parse(self, text: str) -> SettingValue:
        """The value of `text`, in its canonical type.

        Raises:
            ValueError: `text` is not a plain decimal of the setting's type within its bounds.
        """
        value: SettingValue
        if self.type == "integer":
            if not INTEGER.fullmatch(text) or int(text) > MAX_SAFE_INTEGER:
                raise ValueError(f"{self.name} must be a whole number up to {MAX_SAFE_INTEGER}, not {text!r}")
            value = int(text)
        else:
            if not NUMBER.fullmatch(text) or not math.isfinite(float(text)):
                raise ValueError(f"{self.name} must be a finite decimal number, not {text!r}")
            value = float(text)
        if self.minimum is not None and value < self.minimum:
            raise ValueError(f"{self.name} must be at least {self.minimum:g}, not {text}")
        if self.exclusive_minimum is not None and value <= self.exclusive_minimum:
            raise ValueError(f"{self.name} must be greater than {self.exclusive_minimum:g}, not {text}")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"{self.name} must be at most {self.maximum:g}, not {text}")
        return value


class AgentConfig(BaseModel):
    """An agent's `agent.yaml`, next to its Dockerfile in `agents/<agent>/`."""

    # Forbid extra / unknown keys from YAML
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", title="SSEBench agent config")

    # Agent Config Fields
    name: str = Field(description="Name of the agent, used in the names of its images.")
    # A factory keeps the release version out of the JSON Schema, which documents this file.
    version: str = Field(
        default_factory=lambda: TAG, description="Tag of the agent image; the SSEBench version when it is not set."
    )
    settings: list[AgentSetting] = Field(
        default_factory=list,
        description="The settings the agent accepts from `ssebench run --agent-setting`, each with `name`, `type` "
        "(`integer` or `number`), `description` and the bounds `minimum`, `exclusive_minimum` and `maximum`.",
    )

    # Validators
    @field_validator("name")
    @classmethod
    def name_non_empty(cls, v: str):
        if not v or not v.strip():
            raise ValueError("Name must be a non-empty string.")
        return v.strip()

    @model_validator(mode="after")
    def settings_carry_the_agent_name(self) -> "AgentConfig":
        prefix = setting_prefix(self.name)
        for setting in self.settings:
            if not setting.name.startswith(prefix):
                raise ValueError(f"setting {setting.name!r} must start with the agent's prefix {prefix!r}")
        return self


def setting_prefix(agent: str) -> str:
    """The prefix of an agent's settings: its name in capitals, other characters as `_`, then `_`."""
    return re.sub(r"[^A-Z0-9]", "_", agent.upper()) + "_"


def available_agents() -> list[str]:
    """The agents under `agents/`: the folders with an `agent.yaml`."""
    return sorted(p.parent.name for p in paths.agents_dir().glob("*/agent.yaml"))


def get_agent_path(name: str) -> Path:
    """The folder of the agent called `name`.

    Raises:
        AgentError: If there is no such agent. The message lists the agents there are.
    """
    agents_dir = paths.agents_dir()
    folders = {p.name for p in agents_dir.iterdir() if p.is_dir()} if agents_dir.is_dir() else set()
    if name not in folders:
        message = f"Unknown agent {name!r}"
        if close := difflib.get_close_matches(name, available_agents(), n=1):
            message += f" (did you mean {close[0]!r}?)"
        raise AgentError(f"{message}. Available agents: {', '.join(available_agents())}.")
    return agents_dir / name


def parse_setting_arg(value: str) -> tuple[str, str]:
    """`NAME=VALUE`, as `ssebench run --agent-setting` takes it.

    Raises:
        ValueError: Not `NAME=VALUE`.
    """
    name, sep, setting = value.partition("=")
    if not sep or not name:
        raise ValueError(f"{value!r} is not NAME=VALUE")
    return name, setting


def load_agent_config(config_path: Path) -> AgentConfig:
    """Read and validate an `agent.yaml`.

    Raises:
        AgentError: If the file is missing, is not YAML or does not match `AgentConfig`.
    """
    try:
        data = yaml.safe_load(config_path.read_text())
    except FileNotFoundError:
        raise AgentError(f"{config_path} does not exist; an agent folder needs an agent.yaml") from None
    except OSError as e:
        raise AgentError(f"Cannot read {config_path}: {e}") from e
    except yaml.YAMLError as e:
        detail = str(e)
        if isinstance(e, yaml.MarkedYAMLError) and e.problem and e.problem_mark:
            detail = f"{e.problem} (line {e.problem_mark.line + 1})"
        raise AgentError(f"{config_path} is not valid YAML: {' '.join(detail.split())}") from e
    try:
        return AgentConfig.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'the file'}: {error['msg']}" for error in e.errors()
        )
        raise AgentError(f"{config_path} is not a valid agent config: {problems}") from e


@final
class Agent(DockerLayerMixin):
    """An agent's image, built on the image of the layer below it.

    `platform` (`linux/<arch>`) must be the platform of that image; None builds for the Docker host's own.
    `settings` are values for the settings that `agent.yaml` declares, from `ssebench run --agent-setting`.

    Raises:
        AgentError: The agent is unknown, its `agent.yaml` is invalid, or a setting is undeclared or out of bounds.
    """

    def __init__(
        self,
        name: str,
        task_name: str | None = None,
        platform: str | None = None,
        settings: Mapping[str, str] | None = None,
    ):
        agent_path = get_agent_path(name)
        agent_config = load_agent_config(agent_path / "agent.yaml")

        self.agent_name = name
        self.agent_path = agent_path
        self.agent_config = agent_config
        self.task_name = task_name or "any"
        self.platform = platform
        self.settings = self._parse_settings(settings or {})

    def _parse_settings(self, given: Mapping[str, str]) -> dict[str, SettingValue]:
        declared = {s.name: s for s in self.agent_config.settings}
        values: dict[str, SettingValue] = {}
        for name, text in given.items():
            if name not in declared:
                takes = ", ".join(declared) or "none"
                raise AgentError(f"Agent {self.agent_name!r} has no setting {name!r}; its settings: {takes}")
            try:
                values[name] = declared[name].parse(text)
            except ValueError as e:
                raise AgentError(f"Agent {self.agent_name!r}: {e}") from None
        return values

    def settings_text(self) -> dict[str, str]:
        """The settings as the agent's process gets them: canonical decimal text."""
        return {name: str(value) for name, value in self.settings.items()}

    @override
    def describe(self) -> str:
        return f"image of agent {self.agent_name!r}"

    @property
    def image_name(self) -> str:
        """The name of the agent image: `agent-<agent>/<task>:<version>` under the registry, lowercase.

        `<task>` is the task ID in sandbox mode and `sidecar` in sidecar mode, where every task shares the image.
        """
        return f"{REGISTRY}/agent-{self.agent_config.name}/{self.task_name}:{self.agent_config.version}".lower()

    @override
    def docker_image(self, base: str | None) -> str:
        if base is None:
            raise RuntimeError("Agent layer requires a base image")

        docker_image_name = self.image_name

        subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                *platform_args(self.platform),
                "--build-context",
                f"ssebench-agent=docker-image://{base}",
                # In-repo agent wrappers are uv workspace members and install from the workspace root.
                "--build-context",
                f"workspace={paths.home()}",
                "-t",
                docker_image_name,
                "--load",
                ".",
            ],
            cwd=self.agent_path,
            check=True,
        )
        return docker_image_name
