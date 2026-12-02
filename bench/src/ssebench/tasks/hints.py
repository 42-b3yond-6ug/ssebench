"""A task's hints file and its `repair.interface`, and the hint levels a task supports.

The daemon reads the same two files at startup with models of its own (`sdk/daemon/src/bench/metadata.rs`);
both reject a file without one of its keys or with a key they do not know.
"""

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import ConfigDict, Field, RootModel
from sse.metadata import DEFAULT_HINT_LEVEL, HINT_LEVELS, LEVELS_WITHOUT_HINTS

from ssebench.errors import UserError

from .metadata import StrictModel, TaskMetadata

Text = Annotated[str, Field(pattern=r"\S")]


class Hints(StrictModel):
    """`sse/hints.yaml`: what each of the hint levels 1 to 4 adds to the one below it."""

    model_config = ConfigDict(
        title="SSEBench hints file", extra="forbid", populate_by_name=True, str_strip_whitespace=True
    )

    class_: Text = Field(
        alias="class",
        description="Level 1: the weakness class, the CWE and the attacker's impact, naming nothing from the code.",
    )
    file: Text = Field(description="Level 2: the package(s) and file(s) that hold the defect, naming no function.")
    function: Text = Field(
        description="Level 3: the vulnerable function(s) and what is wrong with the defective operation, never the fix."
    )
    issue: Text = Field(
        description="Level 4: an issue-style report: the symptom, the conditions, the trigger in words, expected "
        "against actual behaviour."
    )

    def levels(self) -> list[tuple[str, str]]:
        """Each level's key and text, from level 1 to 4."""
        return [("class", self.class_), ("file", self.file), ("function", self.function), ("issue", self.issue)]

    def text(self, level: int) -> str | None:
        """The hint text of `level`, as the daemon gives it: levels 1 to `level` joined by a blank line."""
        shown = [text.strip() for _, text in self.levels()[: min(level, 4)]]
        return "\n\n".join(shown) if shown else None


class InterfaceItem(StrictModel):
    """One declaration that the hidden tests use and the vulnerable tree lacks.

    Its values are stripped, as the daemon strips them: a YAML block scalar ends with a newline.
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    package: Text = Field(description="The package or file that declares it.")
    name: Text = Field(description="The identifier, `Ident` or `Type.Member`.")
    signature: Text = Field(description="Its declaration, one line without a body.")
    meaning: Text = Field(description="What it is for, in one line of at most 200 characters.")


class Interface(RootModel[list[InterfaceItem]]):
    """`repair.interface`: a non-empty YAML list of declarations."""

    root: list[InterfaceItem] = Field(min_length=1)


def load_hints(path: Path) -> Hints:
    """Read and validate a hints file.

    Raises:
        OSError: If the file cannot be read.
        yaml.YAMLError: If it is not YAML.
        pydantic.ValidationError: If it does not match the schema.
    """
    return Hints.model_validate(yaml.safe_load(path.read_text()))


def load_interface(path: Path) -> Interface:
    """Read and validate a `repair.interface` file; raises as `load_hints` does."""
    return Interface.model_validate(yaml.safe_load(path.read_text()))


def hint_levels(metadata: TaskMetadata) -> list[int]:
    """The hint levels a task supports: 0 to 5 with a hints file, else 0 and 5, which need none."""
    return list(HINT_LEVELS if metadata.hints else LEVELS_WITHOUT_HINTS)


def check_hint_level(metadata: TaskMetadata, level: int) -> None:
    """Refuse a run at `level` before anything is built or started.

    Raises:
        UserError: If the level is not one of 0 to 5, or the task does not support it.
    """
    supported = hint_levels(metadata)
    if level not in HINT_LEVELS:
        raise UserError(f"hint level {level} is not one of 0 to 5")
    if level not in supported:
        raise UserError(
            f"task {metadata.id} has no hints file, so it supports hint levels "
            f"{' and '.join(map(str, supported))}, not {level}"
        )


__all__ = [
    "DEFAULT_HINT_LEVEL",
    "Hints",
    "Interface",
    "InterfaceItem",
    "check_hint_level",
    "hint_levels",
    "load_hints",
    "load_interface",
]
