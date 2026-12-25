"""Schema of a task's `sse/config.yaml`.

`datasets/schema/task.schema.json` is exported from these models (`ssebench dataset schema`). Unknown
keys are rejected: the daemon reads the same file with a model that ignores them, so a misspelt key
would otherwise go unnoticed.

A summary and a manifest carry the config too. They are read with `read_leniently`, which ignores keys
a later version added, and written without the keys of task kinds that hold their defaults, so a
`repair`-only task looks to an older version as it always did.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    model_serializer,
    model_validator,
)
from sse.verdict import DEFAULT_TASK_KIND, TaskKind

# Case image names are `case/<dataset>/<id>` lowercased, so an ID must be a valid image path component.
TASK_ID_PATTERN = r"^[A-Za-z0-9]+(?:(?:[._]|__|-+)[A-Za-z0-9]+)*$"

ImagePath = Annotated[str, Field(min_length=1, pattern=r"^[^/]")]


# The characters a task-kind path or a files.poc entry may use, in non-empty segments; the daemon's
# `plain_path_error` in sdk/daemon/src/bench/metadata.rs checks the same set.
PLAIN_PATH = re.compile(r"[A-Za-z0-9._@+-]+(/[A-Za-z0-9._@+-]+)*")


def plain_path_error(path: str) -> str | None:
    """Why a path is not a plain relative path in the allowed characters, or None when it is."""
    if not path:
        return "must not be empty"
    if not PLAIN_PATH.fullmatch(path):
        return "must be a relative path of letters, digits and . _ @ + -"
    return None


def canonical_path_error(path: str) -> str | None:
    """Why a task-kind path is not in the one form both config readers accept, or None when it is.

    The path is used as written: a plain path (`plain_path_error`) without `.` or `..` segments, so the CLI
    and the daemon compare and open the same spelling. `check_task_kinds` in sdk/daemon/src/bench/metadata.rs
    applies the same rule.
    """
    if error := plain_path_error(path):
        return error
    if any(segment in (".", "..") for segment in path.split("/")):
        return "must not have . or .. segments"
    return None


def _checked(rule: Callable[[str], str | None]) -> Callable[[Any], Any]:
    # Runs before pydantic coerces or strips the value, which would hide from it what the daemon's reader sees.
    def check(value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("must be a plain string")
        if error := rule(value):
            raise ValueError(error)
        return value

    return check


TaskKindPath = Annotated[ImagePath, BeforeValidator(_checked(canonical_path_error))]
PocPath = Annotated[ImagePath, BeforeValidator(_checked(plain_path_error))]
Text = Annotated[str, Field(pattern=r"\S")]

Language = Literal["c", "csharp", "go", "java", "python", "rust", "typescript", "javascript"]
BASE_IMAGES: dict[str, str] = {
    "c": "base-generic-c",
    "csharp": "base-generic-dotnet",
    "go": "base-generic-go",
    "java": "base-generic-jvm",
    "python": "base-generic-python",
    "rust": "base-generic-rust",
    "typescript": "base-generic-node",
    "javascript": "base-generic-node",
}
"""The base image that a case image of each language builds on, without the registry and the version."""


LENIENT = "lenient"
"""Validation context key: when true, keys that the models do not know are dropped instead of rejected."""


class StrictModel(BaseModel):
    """A model that rejects unknown keys, unless it is validated with the context `{LENIENT: True}`."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_unknown_keys(cls, data: Any, info: ValidationInfo) -> Any:
        if isinstance(data, dict) and isinstance(info.context, dict) and info.context.get(LENIENT):
            return {k: v for k, v in data.items() if k in cls.model_fields}  # pyright: ignore[reportUnknownVariableType]
        return data

    def _without_defaults(self, data: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
        """`data` without those of `keys` whose field holds its default."""
        fields = type(self).model_fields
        return {k: v for k, v in data.items() if k not in keys or getattr(self, k) != fields[k].get_default()}


class _Config(StrictModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class TaskDescription(_Config):
    """What the agent is told about the vulnerability. At least one field must be set."""

    model_config = ConfigDict(
        json_schema_extra={
            "anyOf": [
                {"required": ["issue"], "properties": {"issue": {"type": "string", "pattern": r"\S"}}},
                {"required": ["crash_report"], "properties": {"crash_report": {"type": "array", "minItems": 1}}},
                {
                    "required": ["bug_description"],
                    "properties": {"bug_description": {"type": "string", "pattern": r"\S"}},
                },
            ]
        }
    )

    issue: str | None = Field(default=None, description="Issue text given to the agent.")
    crash_report: list[ImagePath] | None = Field(
        default=None, description="Report files given to the agent, such as the upstream issue or a sanitizer log."
    )
    bug_description: str | None = Field(default=None, description="Short description of the bug given to the agent.")

    @model_validator(mode="after")
    def at_least_one_filled(self) -> Self:
        if not (self.issue or self.crash_report or self.bug_description):
            raise ValueError("at least one of issue, crash_report and bug_description must be set")
        return self


class Scripts(_Config):
    """Scripts that the grader and the agent's test_patch tool run."""

    build: ImagePath | None = Field(default=None, description="Builds the project in the source directory.")
    run: ImagePath | None = Field(default=None, description="Runs the proof of concept given as its argument.")
    test: ImagePath | None = Field(default=None, description="Runs the project's tests.")


class Files(_Config):
    """Reference material. None of it is shown to the agent."""

    patch: ImagePath | None = Field(
        default=None, description="The upstream fix, as a diff against the source directory."
    )
    future_test: ImagePath | None = Field(
        default=None,
        description="Hidden tests of the fix, usually those added upstream, as a diff. The intent test applies it "
        "and runs scripts.test.",
    )
    security_test: ImagePath | None = Field(
        default=None,
        description="Regression test for the vulnerability, as a diff. Kept for reference: the grader does not "
        "apply it, and its security check runs the proofs of concept instead.",
    )
    intent_test: ImagePath | None = Field(
        default=None,
        description="Tests of the intended behaviour, as a diff. Kept for reference: the intent test uses future_test.",
    )
    poc: list[PocPath] | None = Field(default=None, description="Proof-of-concept inputs, each run with scripts.run.")
    upstream_test: TaskKindPath | None = Field(
        default=None,
        description="Upstream's tests of the fix, as a diff, when the task's own future_test replaces them. Kept "
        "for reference; nothing runs it.",
    )

    @model_serializer(mode="wrap")
    def _omit_new_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return self._without_defaults(handler(self), ("upstream_test",))


class RepairConfig(_Config):
    """What a `repair` run needs beyond the checks."""

    interface: TaskKindPath | None = Field(
        default=None,
        description="API that the hidden tests need and the vulnerable tree lacks, as a YAML list. Shown in repair "
        "prompts at every hint level.",
    )


class ExploitConfig(_Config):
    """What an `exploit` run needs: the reference PoC the agent's file stands in for, and how it is run."""

    poc: TaskKindPath | None = Field(
        default=None,
        description="The reference PoC that the agent's file stands in for: its name and place. One of files.poc; "
        "default: the first.",
    )
    workspace: TaskKindPath | None = Field(
        default=None,
        description="A directory below the task directory, not the task directory itself, that holds exploit.poc "
        "and the support files a PoC needs, such as a Go module. The agent gets a copy without the files in files.poc.",
    )
    interface: TaskKindPath = Field(
        description="Markdown that tells the agent how scripts.run runs its file: the language, the command, the "
        "working directory and what it provides. Shown in exploit prompts at every hint level."
    )
    timeout: int = Field(default=300, gt=0, description="Seconds that one run of scripts.run may take.")


class DetectConfig(_Config):
    """What a `detect` run needs: the hidden ground truth that the judge compares a finding with."""

    reference: TaskKindPath = Field(description="The reference finding, a YAML file. Never shown to the agent.")


# The keys that task kinds and hint levels added, left out of a summary or a manifest while they hold their
# defaults.
TASK_KIND_KEYS = ("kinds", "hints", "repair", "exploit", "detect", "notes")


class TaskMetadata(_Config):
    """A task's configuration, `sse/config.yaml` in the task folder.

    Paths are relative to /ssebench in the case image, which the task's Dockerfile fills from `sse/`.
    """

    model_config = ConfigDict(title="SSEBench task config")

    id: str = Field(pattern=TASK_ID_PATTERN, max_length=128, description="Task ID, equal to the task's folder name.")
    project: Text = Field(description="Name of the upstream project.")
    repository: str = Field(pattern=r"^https://\S+$", description="URL of the upstream repository.")
    language: Language = Field(
        description="Language of the project. The case image builds on the base image of that language: "
        "base-generic-c, base-generic-dotnet for csharp, base-generic-go, base-generic-jvm for java, "
        "base-generic-python, base-generic-rust, or base-generic-node for typescript and javascript."
    )
    source: str = Field(pattern=r"^/\S*$", description="Absolute path of the project's source tree in the case image.")
    task_description: TaskDescription
    scripts: Scripts
    files: Files

    sanitizer: str | None = Field(default=None, description="Sanitizer the build enables, such as address.")
    type: str | None = Field(default=None, description="Class of the bug, such as Heap Buffer Overflow or a CWE.")
    binary: str | None = Field(default=None, description="Program or harness that the proofs of concept exercise.")
    trigger_commit: str | None = Field(default=None, description="Upstream revision that the case image builds.")
    patch_commit: str | None = Field(default=None, description="Upstream commits that fix the bug, comma-separated.")
    reference: list[str] | None = Field(default=None, description="Links to the advisory, the report and the fix.")
    originality: Literal["public", "crafted"] | None = Field(
        default=None,
        description="Origin of the proofs of concept: public when they come from the public report or advisory, "
        "possibly adapted; crafted when they were written for the task because the report has no reproducer.",
    )

    hints: TaskKindPath | None = Field(
        default=None,
        description="The hints file, a YAML file with what each of the hint levels 1 to 4 adds: class, file, "
        "function and issue. Without it the task supports hint levels 0 and 5 only. Never shown to the agent as a "
        "file.",
    )
    kinds: list[TaskKind] = Field(
        default=[DEFAULT_TASK_KIND],
        min_length=1,
        description="The task kinds the task supports: repair (fix the vulnerability), exploit (write a proof of "
        "concept) and detect (find and explain it).",
    )
    repair: RepairConfig | None = Field(default=None, description="Settings of repair runs.")
    exploit: ExploitConfig | None = Field(default=None, description="Settings of exploit runs; required with exploit.")
    detect: DetectConfig | None = Field(default=None, description="Settings of detect runs; required with detect.")
    notes: str | None = Field(
        default=None, description="Free text for maintainers and reviewers. Never shown to the agent."
    )

    @model_validator(mode="after")
    def kinds_have_what_they_need(self) -> Self:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("kinds: lists a kind more than once")
        sections = {"repair": self.repair, "exploit": self.exploit, "detect": self.detect}
        for kind, section in sections.items():
            if section is not None and kind not in self.kinds:
                raise ValueError(f"{kind}: the task does not list {kind} in kinds")
        if "exploit" in self.kinds:
            missing = [
                name
                for name, value in (
                    ("scripts.build", self.scripts.build),
                    ("scripts.run", self.scripts.run),
                    ("files.poc", self.files.poc),
                    ("files.patch", self.files.patch),
                    ("exploit.interface", self.exploit),
                )
                if not value
            ]
            if missing:
                raise ValueError(f"kinds: exploit needs {', '.join(missing)}")
        if "detect" in self.kinds and self.detect is None:
            raise ValueError("kinds: detect needs detect.reference")
        if self.exploit is not None and self.files.poc:
            poc = self.exploit_poc()
            if error := canonical_path_error(poc):
                raise ValueError(f"exploit.poc: {poc} {error}")
            if poc not in self.files.poc:
                raise ValueError(f"exploit.poc: {poc} is not one of files.poc")
            workspace = self.exploit.workspace
            if workspace is not None and not poc.startswith(workspace + "/"):
                raise ValueError(f"exploit.poc: {poc} is not inside exploit.workspace {workspace}")
        return self

    def exploit_poc(self) -> str:
        """The reference PoC that an exploit run's file stands in for: `exploit.poc`, else the first of `files.poc`."""
        if self.exploit is not None and self.exploit.poc is not None:
            return self.exploit.poc
        if not self.files.poc:
            raise ValueError(f"task {self.id} has no proof of concept")
        return self.files.poc[0]

    @model_serializer(mode="wrap")
    def _omit_new_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return self._without_defaults(handler(self), TASK_KIND_KEYS)


def read_leniently(value: Any) -> Any:
    """Validate a task config from a summary or a manifest, ignoring the keys that this version does not know."""
    return value if isinstance(value, TaskMetadata) else TaskMetadata.model_validate(value, context={LENIENT: True})


# YAML that gives a scalar another value than the text it shows. serde_yaml, the daemon's reader, drops the
# core !!binary tag and keeps the encoded text, while PyYAML decodes it; `check_plain_strings` in
# sdk/daemon/src/bench/metadata.rs refuses the same text.
UNREADABLE_YAML = re.compile(r"!!binary|!<|^%TAG", re.MULTILINE)


def parse_task_metadata(text: str) -> TaskMetadata:
    """Validate the text of a task config.

    Raises:
        yaml.YAMLError: If it is not YAML, or uses the !!binary tag, a verbatim tag or a %TAG directive.
        pydantic.ValidationError: If it does not match the schema.
    """
    if UNREADABLE_YAML.search(text):
        raise yaml.YAMLError("a task config must not use the !!binary tag, verbatim tags or %TAG directives")
    return TaskMetadata.model_validate(yaml.safe_load(text))


def load_task_metadata(path: Path) -> TaskMetadata:
    """Read and validate a task config.

    Raises:
        OSError: If the file cannot be read.
        yaml.YAMLError: If it is not YAML, or uses YAML that the daemon would read otherwise.
        pydantic.ValidationError: If it does not match the schema.
    """
    return parse_task_metadata(path.read_text())
