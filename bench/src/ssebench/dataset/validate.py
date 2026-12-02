"""Check that the folders of a dataset are well-formed tasks."""

import posixpath
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError
from pydantic_core import ErrorDetails

from ssebench.tasks.hints import load_hints, load_interface
from ssebench.tasks.manifest import DatasetInfo
from ssebench.tasks.metadata import BASE_IMAGES, TaskMetadata, load_task_metadata
from ssebench.tasks.reference_finding import ReferenceFinding

from .dockerfile import REGISTRY_ARG, REGISTRY_PREFIX, Dockerfile, DockerfileError
from .leaks import hint_leaks, interface_errors, read_text, reference_of, text_leaks

CONFIG = "sse/config.yaml"
DATASET_INFO = "dataset.yaml"
IMAGE_ROOT = "/ssebench"


@dataclass
class TaskReport:
    """A task folder, with its validated config and Dockerfile when they are valid."""

    path: Path
    metadata: TaskMetadata | None = None
    dockerfile: Dockerfile | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.path.name

    @property
    def base(self) -> str:
        """The base image, relative to the registry."""
        assert self.dockerfile is not None
        return self.dockerfile.base.removeprefix(REGISTRY_PREFIX)


@dataclass
class DatasetReport:
    path: Path
    info: DatasetInfo | None = None
    tasks: list[TaskReport] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(not t.errors for t in self.tasks)

    def format_errors(self) -> str:
        lines = [f"{self.path}: {e}" for e in self.errors]
        for task in self.tasks:
            if task.errors:
                lines.append(f"{task.id}:")
                lines += [f"  {e}" for e in task.errors]
        return "\n".join(lines)


def task_dirs(dataset: Path) -> list[Path]:
    """Every subdirectory of a dataset is a task, except hidden ones."""
    return sorted(p for p in dataset.iterdir() if p.is_dir() and not p.name.startswith("."))


def validate_dataset(dataset: Path) -> DatasetReport:
    report = DatasetReport(dataset)
    if not dataset.is_dir():
        report.errors.append("not a directory")
        return report

    try:
        with (dataset / DATASET_INFO).open() as f:
            report.info = DatasetInfo.model_validate(yaml.safe_load(f))
    except FileNotFoundError:
        report.errors.append(f"{DATASET_INFO}: missing")
    except (OSError, yaml.YAMLError) as e:
        report.errors.append(f"{DATASET_INFO}: cannot read: {e}")
    except ValidationError as e:
        report.errors += [f"{DATASET_INFO}: {_describe(err)}" for err in e.errors()]

    report.tasks = [validate_task(d) for d in task_dirs(dataset)]
    if not report.tasks:
        report.errors.append("no task folders")

    seen: dict[str, str] = {}
    for task in report.tasks:
        other = seen.setdefault(task.id.lower(), task.id)
        if other != task.id:
            report.errors.append(f"tasks {other} and {task.id} would share the image name case/.../{task.id.lower()}")
    return report


def validate_task(path: Path) -> TaskReport:
    report = TaskReport(path)
    errors = report.errors

    config = path / CONFIG
    try:
        report.metadata = load_task_metadata(config)
    except FileNotFoundError:
        errors.append(f"{CONFIG}: missing")
    except (OSError, yaml.YAMLError) as e:
        errors.append(f"{CONFIG}: cannot read: {e}")
    except ValidationError as e:
        errors += [f"{CONFIG}: {_describe(err)}" for err in e.errors()]

    if report.metadata is not None and report.metadata.id != report.id:
        errors.append(f"{CONFIG}: id: {report.metadata.id!r} must equal the folder name")
    # A repair run without a check grades nothing. The model accepts such a config, as 1.1 did.
    if report.metadata is not None and "repair" in report.metadata.kinds and not has_check(report.metadata):
        errors.append(
            f"{CONFIG}: kinds: repair needs at least one check: scripts.build, scripts.test, or scripts.run with "
            "files.poc"
        )

    try:
        report.dockerfile = Dockerfile.read(path / "Dockerfile")
    except FileNotFoundError:
        errors.append("Dockerfile: missing")
    except (OSError, DockerfileError) as e:
        errors.append(f"Dockerfile: {e}")
    if report.dockerfile is None:
        return report

    dockerfile = report.dockerfile
    if not dockerfile.base.startswith(REGISTRY_PREFIX):
        errors.append(f"Dockerfile: the last FROM must be {REGISTRY_PREFIX}<base image>, not {dockerfile.base}")
    elif not dockerfile.registry_declared:
        errors.append(f"Dockerfile: FROM uses {REGISTRY_ARG}, but no ARG {REGISTRY_ARG} precedes it")
    elif not pinned(report.base):
        errors.append(f"Dockerfile: the base image must have a version tag or a digest, not {report.base}")
    if report.metadata is not None and dockerfile.base.startswith(REGISTRY_PREFIX):
        name = report.base.partition("@")[0].partition(":")[0]
        expected = BASE_IMAGES[report.metadata.language]
        if name != expected:
            errors.append(f"Dockerfile: a {report.metadata.language} task builds on {expected}, not {name}")
    for copy in dockerfile.copies:
        if not (path / copy.source).exists():
            errors.append(f"Dockerfile: copies {copy.source}, which does not exist")
    if dockerfile.resolve(path, f"{IMAGE_ROOT}/config.yaml") != path / CONFIG:
        errors.append(f"Dockerfile: must copy {CONFIG} to {IMAGE_ROOT}/config.yaml")

    if report.metadata is not None:
        directories = _image_directories(report.metadata)
        for name, value in _image_paths(report.metadata) + directories:
            image_path = posixpath.normpath(posixpath.join(IMAGE_ROOT, value))
            is_dir = (name, value) in directories
            if not image_path.startswith(IMAGE_ROOT + "/"):
                errors.append(f"{CONFIG}: {name}: {value} is outside {IMAGE_ROOT}")
            elif dockerfile.resolve(path, image_path, directory=is_dir) is None:
                what = "directory" if is_dir else "file"
                errors.append(f"{CONFIG}: {name}: the Dockerfile puts no {what} of the task folder at {image_path}")
        errors += hint_material_errors(path, dockerfile, report.metadata)
        if report.metadata.detect is not None:
            errors += _reference_finding_errors(path, dockerfile, report.metadata.detect.reference)
    return report


def hint_material_errors(task_dir: Path, dockerfile: Dockerfile, m: TaskMetadata) -> list[str]:
    """The hints file, `repair.interface` and `exploit.interface`, checked against the reference material.

    A file the Dockerfile does not place is left to the path checks.
    """

    def host_path(config_path: str) -> Path | None:
        return dockerfile.resolve(task_dir, posixpath.normpath(posixpath.join(IMAGE_ROOT, config_path)))

    def shown(p: Path) -> str:
        return p.relative_to(task_dir).as_posix() if p.is_relative_to(task_dir) else str(p)

    ref = reference_of(m, lambda p: read_text(host_path(p)))
    errors: list[str] = []
    if m.hints and (hints_file := host_path(m.hints)) is not None:
        try:
            hints = load_hints(hints_file)
        except (OSError, yaml.YAMLError) as e:
            errors.append(f"{shown(hints_file)}: cannot read: {e}")
        except ValidationError as e:
            errors += [f"{shown(hints_file)}: {_describe(err)}" for err in e.errors()]
        else:
            errors += [f"{shown(hints_file)}: {e}" for e in hint_leaks(hints, ref)]
    interface = m.repair.interface if m.repair else None
    if interface and (interface_file := host_path(interface)) is not None:
        try:
            items = load_interface(interface_file).root
        except (OSError, yaml.YAMLError) as e:
            errors.append(f"{shown(interface_file)}: cannot read: {e}")
        except ValidationError as e:
            errors += [f"{shown(interface_file)}: {_describe(err)}" for err in e.errors()]
        else:
            errors += [f"{shown(interface_file)}: {e}" for e in interface_errors(items, ref)]
    if m.exploit and (exploit_file := host_path(m.exploit.interface)) is not None:
        text = read_text(exploit_file) or ""
        errors += [f"{shown(exploit_file)}: {e}" for e in text_leaks(text, ref, "exploit.interface")]
    return errors


def reference_finding_file(path: Path, dockerfile: Dockerfile, reference: str) -> Path | None:
    """The task folder's file that the Dockerfile puts at `detect.reference`, or None."""
    return dockerfile.resolve(path, posixpath.normpath(posixpath.join(IMAGE_ROOT, reference)))


def _reference_finding_errors(path: Path, dockerfile: Dockerfile, reference: str) -> list[str]:
    source = reference_finding_file(path, dockerfile, reference)
    if source is None:
        return []
    where = source.relative_to(path).as_posix() if source.is_relative_to(path) else str(source)
    try:
        _ = ReferenceFinding.read(source)
    except (OSError, yaml.YAMLError) as e:
        return [f"{where}: cannot read: {e}"]
    except ValidationError as e:
        return [f"{where}: {_describe(err)}" for err in e.errors()]
    return []


def has_check(m: TaskMetadata) -> bool:
    """Whether the grader of a repair run has a check to run; see `ssebench.dataset.generate.checks`."""
    return bool(m.scripts.build or m.scripts.test or (m.scripts.run and m.files.poc))


def pinned(image: str) -> bool:
    """Whether an image reference names one version: a digest, or a tag other than latest.

    A tag from a build argument without a default is not known until build time, so it does not count.
    """
    if "@" in image:
        return True
    _, colon, tag = image.rpartition("/")[2].partition(":")
    return bool(colon) and tag not in ("", "latest") and "$" not in tag


def _image_paths(m: TaskMetadata) -> list[tuple[str, str]]:
    """Every path in the config, with its location, such as files.poc[0]."""
    singles = {
        "scripts.build": m.scripts.build,
        "scripts.run": m.scripts.run,
        "scripts.test": m.scripts.test,
        "files.patch": m.files.patch,
        "files.future_test": m.files.future_test,
        "files.security_test": m.files.security_test,
        "files.intent_test": m.files.intent_test,
        "files.upstream_test": m.files.upstream_test,
        "hints": m.hints,
        "repair.interface": m.repair.interface if m.repair else None,
        "exploit.interface": m.exploit.interface if m.exploit else None,
        "detect.reference": m.detect.reference if m.detect else None,
    }
    paths = [(name, value) for name, value in singles.items() if value]
    paths += [(f"files.poc[{i}]", p) for i, p in enumerate(m.files.poc or [])]
    paths += [(f"task_description.crash_report[{i}]", p) for i, p in enumerate(m.task_description.crash_report or [])]
    return paths


def _image_directories(m: TaskMetadata) -> list[tuple[str, str]]:
    """Every directory in the config, with its location."""
    workspace = m.exploit.workspace if m.exploit else None
    return [("exploit.workspace", workspace)] if workspace else []


def _describe(error: ErrorDetails) -> str:
    location = ".".join(f"[{part}]" if isinstance(part, int) else str(part) for part in error["loc"])
    location = location.replace(".[", "[")
    message = "unknown key" if error["type"] == "extra_forbidden" else error["msg"]
    return f"{location}: {message}" if location else message
