"""Schema of a dataset's `manifest.json`, of the `dataset.yaml` it is generated with, and of its `images.lock.json`.

`ssebench dataset manifest` writes the manifest and `ssebench dataset lock` the images lock;
`datasets/schema/` is exported from these models. Image names in the manifest carry no registry:
clients prepend `$SSEBENCH_REGISTRY/`. A published case image is tagged with the dataset's version.
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer
from sse.metadata import LEVELS_WITHOUT_HINTS
from sse.verdict import DEFAULT_TASK_KIND, TaskKind

from ssebench.arch import Arch

from .metadata import LENIENT, TASK_ID_PATTERN, StrictModel, TaskMetadata

Check = Literal["build", "poc", "function_test", "intent_test"]

VERSION_PATTERN = r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$"
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]

DATASET_INFO = "dataset.yaml"
IMAGES_LOCK = "images.lock.json"


# How a manifest is read: ignoring the keys that a later version added.
READ_CONTEXT = {LENIENT: True}


class _Model(StrictModel):
    pass


class DatasetInfo(_Model):
    """A dataset's `dataset.yaml`, next to its task folders."""

    model_config = ConfigDict(title="SSEBench dataset info")

    version: str = Field(pattern=VERSION_PATTERN, description="Dataset version, such as pilot-v3.")
    name: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the dataset in THIRD_PARTY.md; the name of its folder when absent.",
    )
    license: str | None = Field(
        default=None,
        min_length=1,
        description="SPDX license of the material written for the dataset, such as CC-BY-4.0. THIRD_PARTY.md has "
        "no section on how the dataset is licensed when absent.",
    )


class ManifestTask(_Model):
    """One task of the dataset."""

    id: str = Field(pattern=TASK_ID_PATTERN, max_length=128, description="Task ID, the name of the task's folder.")
    language: str = Field(description="Language of the project, from the task config.")
    project: str = Field(description="Upstream project, from the task config.")
    repository: str = Field(description="URL of the upstream repository, from the task config.")
    base: str = Field(
        min_length=1,
        description="Base image of the case image, relative to the registry, with its pinned version: the last "
        "FROM of the task's Dockerfile without ${SSEBENCH_REGISTRY}/, such as base-generic-go:1.0.0.",
    )
    image: str = Field(
        min_length=1,
        description="Case image, relative to the registry: case/<dataset>/<id>, lowercase. The published image "
        "is tagged with the dataset version.",
    )
    arch: list[Arch] = Field(min_length=1, description="Platforms the task runs on.")
    checks: list[Check] = Field(
        description="Checks the grader can run for the task, in the order it runs them: build (scripts.build), "
        "poc (scripts.run with files.poc, the security check), function_test (scripts.test), and intent_test "
        "(scripts.test with files.future_test applied)."
    )
    files: dict[str, Sha256] | None = Field(
        default=None,
        description="SHA-256 of every file in the task folder, by path relative to the folder, sorted by path.",
    )
    kinds: list[TaskKind] = Field(
        default=[DEFAULT_TASK_KIND],
        min_length=1,
        description="The task kinds the task supports, from the task config. Left out when it is [repair].",
    )
    hint_levels: list[Annotated[int, Field(ge=0, le=5)]] = Field(
        default=list(LEVELS_WITHOUT_HINTS),
        min_length=1,
        description="The hint levels the task supports: 0 to 5 with a hints file, else 0 and 5. Left out when it is "
        "[0, 5].",
    )
    metadata: TaskMetadata = Field(
        description="The task config, validated, with every key present but the task-kind and hint keys that hold "
        "their defaults."
    )

    @model_serializer(mode="wrap")
    def _omit_new_defaults(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return self._without_defaults(handler(self), ("kinds", "hint_levels"))


class Manifest(_Model):
    """The machine-readable list of a dataset's tasks."""

    model_config = ConfigDict(title="SSEBench dataset manifest")

    dataset: str = Field(pattern=TASK_ID_PATTERN, description="Dataset name, the name of its folder.")
    version: str = Field(pattern=VERSION_PATTERN, description="Dataset version, from dataset.yaml.")
    generated_from: str | None = Field(
        default=None, description="Commit of the SSEBench repository the manifest was generated from, if recorded."
    )
    tasks: list[ManifestTask] = Field(description="The tasks, sorted by id.")


def task_files(task_dir: Path) -> dict[str, str]:
    """The `files` of a task's manifest entry: the SHA-256 of every file in its folder, sorted by path."""
    paths = sorted((p.relative_to(task_dir).as_posix(), p) for p in task_dir.rglob("*") if p.is_file())
    return {name: hashlib.sha256(p.read_bytes()).hexdigest() for name, p in paths}


def case_image_name(dataset: str, task_id: str) -> str:
    """The case image of a task, relative to the registry."""
    return f"case/{dataset}/{task_id}".lower()


def files_digest(files: Mapping[str, str]) -> str:
    """One SHA-256 for the `files` of a manifest entry, which says which task files an image was built from.

    The images lock records it, and the Go catalog computes it the same way; a case image carries it as a
    label (see `task_files_digest`). Changing it invalidates every lock.
    """
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def task_files_digest(task_dir: Path) -> str:
    """`files_digest` of the files in a task folder as they are now, to compare with what an image was built from."""
    return files_digest(task_files(task_dir))


class LockedImage(_Model):
    """A published case image."""

    digest: Digest = Field(description="Digest of the image in the registry, to pull it as <image>@<digest>.")
    files_sha256: Sha256 = Field(
        description="SHA-256 of the task's `files` in the manifest that the image was built from. The lock does not "
        "apply to the task once its files change."
    )
    revision: Commit = Field(description="Commit of the SSEBench repository that the image was built and verified at.")


class ImagesLock(_Model):
    """The published case images of a dataset version, by digest."""

    model_config = ConfigDict(title="SSEBench dataset images lock")

    dataset: str = Field(pattern=TASK_ID_PATTERN, description="Dataset name, as in the manifest.")
    version: str = Field(pattern=VERSION_PATTERN, description="Dataset version, as in the manifest.")
    images: dict[str, LockedImage] = Field(
        description="The published image of each task that has one, by task ID, sorted by ID."
    )
