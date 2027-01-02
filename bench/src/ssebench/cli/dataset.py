"""`ssebench dataset`: check a dataset and write the files generated from it."""

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

from sse.verdict import DEFAULT_DETECT_GRADER, DETECT_GRADERS
from sse.vulngym import DEFAULT_LINE_TOLERANCE

from ssebench import paths, pipe, settings, stack
from ssebench.dataset import publish, schema, verify
from ssebench.dataset.generate import MANIFEST, InvalidDatasetError, build_manifest, recorded_commit, render_manifest
from ssebench.dataset.harbor import DEFAULT_DIFFICULTY, ExportOptions, export_dataset
from ssebench.dataset.harbor.export import DEFAULT_JUDGE_BASE_URL
from ssebench.dataset.validate import validate_dataset
from ssebench.errors import UserError
from ssebench.models import model_prices
from ssebench.runner.judge import DEFAULT_JUDGE_BUDGET, RECOMMENDED_JUDGE, judge_budget
from ssebench.tasks.kinds import GRADED_KINDS
from ssebench.tasks.manifest import IMAGES_LOCK


def add_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subparsers.add_parser(
        "dataset", help="Validate a dataset, generate its manifest, verify its tasks and publish their images"
    )
    commands = parser.add_subparsers(dest="dataset_command", metavar="COMMAND", required=True)

    validate = commands.add_parser("validate", help="Check every task folder of a dataset against the task schema")
    _ = validate.add_argument(
        "dir", nargs="?", metavar="DIR", help="Dataset directory (default: datasets/pilot in the SSEBench home)"
    )
    validate.set_defaults(handler=cmd_validate)

    manifest = commands.add_parser("manifest", help="Validate a dataset and write its manifest.json")
    _ = manifest.add_argument(
        "dir", nargs="?", metavar="DIR", help="Dataset directory (default: datasets/pilot in the SSEBench home)"
    )
    _ = manifest.add_argument(
        "-o", "--output", metavar="FILE", help="Output file, or - for stdout (default: manifest.json in the dataset)"
    )
    _ = manifest.add_argument("--check", action="store_true", help="Fail if the file is out of date; write nothing")
    _ = manifest.add_argument(
        "--generated-from",
        metavar="COMMIT",
        help="Record the repository commit the manifest is generated from (default: none; with --check, the "
        "commit recorded in the file)",
    )
    manifest.set_defaults(handler=cmd_manifest)

    export = commands.add_parser(
        "schema", help="Write the JSON Schemas of the task config, dataset.yaml, the manifest and the images lock"
    )
    _ = export.add_argument(
        "-o", "--output", metavar="DIR", help="Output directory (default: datasets/schema in the SSEBench home)"
    )
    _ = export.add_argument("--check", action="store_true", help="Fail if the files are out of date; write nothing")
    export.set_defaults(handler=cmd_schema)

    check = commands.add_parser(
        "verify",
        help="Grade tasks with the reference and dummy agents and check that they grade as sound tasks do",
        description="Runs every selected repair task twice through `ssebench run`: the reference agent's fix must "
        "pass every check, and the dummy agent's unmodified project must build and pass its functional tests while "
        "every PoC still triggers the bug. A task that declares detect also gets a detect run of the dummy agent, "
        "one of the reference agent when it can be graded, and a check of its reference finding against the case "
        "image. A task that declares exploit runs three more times as an exploit run: "
        "the reference agent's PoC must trigger on the vulnerable and decoy builds and not on the patched one, the "
        "dummy agent's missing PoC must fail, and a malformed PoC must give an error on all three builds. Writes one "
        "JSON file per task under OUTPUT/tasks/, the run logs under "
        "OUTPUT/logs/, and summary.md and summary.json covering every task result in OUTPUT. Exits 1 when a "
        "task does not grade as expected.",
    )
    _ = check.add_argument("tasks", nargs="*", default=[], metavar="TASK", help="Tasks to verify (default: every task)")
    _ = check.add_argument("--dir", help="Dataset directory (default: datasets/pilot in the SSEBench home)")
    _ = check.add_argument(
        "--changed-since",
        metavar="REV",
        help="Verify the tasks that changed since the merge base of REV and HEAD, including those whose base "
        "image changed under images/base-images",
    )
    _ = check.add_argument(
        "--list", action="store_true", help="Print the selected tasks and their base images as JSON; run nothing"
    )
    _ = check.add_argument(
        "-j", "--jobs", type=int, default=2, help="Runs at a time, of one task or of several (default: 2)"
    )
    _ = check.add_argument(
        "-o", "--output", default="results/dataset-verify", help="Output directory (default: results/dataset-verify)"
    )
    _ = check.add_argument(
        "--model",
        default=verify.DEFAULT_DUMMY_MODEL,
        help=f"Model of the dummy runs, which make no model calls (default: {verify.DEFAULT_DUMMY_MODEL})",
    )
    _ = check.add_argument(
        "--detect-grader",
        choices=DETECT_GRADERS,
        default=DEFAULT_DETECT_GRADER,
        metavar="GRADER",
        help="How detect runs are graded: vulngym (the location match, no model) or judge (default: "
        f"{DEFAULT_DETECT_GRADER})",
    )
    _ = check.add_argument(
        "--judge-model",
        default=None,
        metavar="MODEL",
        help="With --detect-grader judge, the judge of the reference agent's detect run, which must pass; without it, "
        "a detect task's reference finding is checked against the case image but not judged. The dummy's detect run "
        "makes no judge call",
    )
    _ = check.add_argument("--difficulty", type=int, default=2, help="Difficulty level of the runs (default: 2)")
    _ = check.add_argument(
        "--timeout", type=int, default=3600, help="Time limit of each run's agent, and of its grading if over two hours"
    )
    _ = check.add_argument(
        "--retries",
        type=int,
        default=0,
        help="Times to repeat a run that ends without a result, as when a build loses the network (default: 0)",
    )
    _ = check.add_argument(
        "--prune",
        action="store_true",
        help="Remove the images that verifying a task built as soon as it passes, and keep those of a task that "
        "fails. They are built under names of this call's own, so `dataset publish` does not find them",
    )
    _ = check.add_argument(
        "--summarize",
        action="store_true",
        help="Write the summary of the task results already in OUTPUT/tasks/; run nothing",
    )
    check.set_defaults(handler=cmd_verify)

    push = commands.add_parser(
        "publish",
        help="Push the case images of verified tasks to a registry",
        description="Pushes the case image that `ssebench dataset verify` graded, and no other, for each task "
        "that verified: to REGISTRY/case/<dataset>/<id> tagged <version>-<short commit>, and then <version> "
        "(the dataset version). Writes one record per task, with the pushed digest, under OUTPUT/published/, "
        "for `ssebench dataset lock`. Log in to the registry first. Exits 1 when a task cannot be published.",
    )
    _ = push.add_argument(
        "tasks", nargs="*", default=[], metavar="TASK", help="Tasks to publish (default: every task with a result)"
    )
    _ = push.add_argument("--dir", help="Dataset directory (default: datasets/pilot in the SSEBench home)")
    _ = push.add_argument(
        "-o", "--output", default="results/dataset-verify", help="Verification output (default: results/dataset-verify)"
    )
    _ = push.add_argument(
        "--registry", required=True, metavar="PREFIX", help="Registry prefix, such as ghcr.io/owner/repo"
    )
    _ = push.add_argument(
        "--revision",
        metavar="COMMIT",
        help="Full commit of the SSEBench repository that the dataset is at (default: HEAD of the repository "
        "that holds the dataset)",
    )
    push.set_defaults(handler=cmd_publish)

    lock = commands.add_parser(
        "lock",
        help="Write the images lock, which pins the published case images by digest",
        description=f"Writes {IMAGES_LOCK} into the dataset: the images it already lists whose task files are "
        "unchanged, and the images that the records of `ssebench dataset publish` describe. After a change of the "
        "dataset's version, an image also stays only if Git shows that its base image is unchanged. `ssebench run` "
        "pulls a task's image by the digest in the lock.",
    )
    _ = lock.add_argument(
        "dir", nargs="?", metavar="DIR", help="Dataset directory (default: datasets/pilot in the SSEBench home)"
    )
    _ = lock.add_argument(
        "--records",
        metavar="DIR",
        help="Directory of publication records to add (default: none; keep the current images)",
    )
    _ = lock.add_argument(
        "-o", "--output", metavar="FILE", help="Output file (default: the images lock in the dataset)"
    )
    _ = lock.add_argument(
        "--check",
        action="store_true",
        help="Fail if the dataset's lock is missing, is for another version or names other tasks; write nothing",
    )
    lock.set_defaults(handler=cmd_lock)

    harbor_export = commands.add_parser(
        "export",
        help="Write a dataset's tasks in another benchmark format, Harbor's",
        description="Writes one Harbor task for each task, task kind and hint level that the task supports and the "
        "filters select, with OUT/export.json, the index of the export: the dataset version, the difficulty level "
        "and the opaque name of each task below hint level 5. The tasks run on the tool images of the SSEBench "
        "version that exports them, which --build builds. Exporting again into OUT replaces the earlier export and "
        "keeps its names. See docs/guides/harbor.md.",
    )
    _ = harbor_export.add_argument(
        "dir", nargs="?", metavar="DIR", help="Dataset directory (default: datasets/pilot in the SSEBench home)"
    )
    _ = harbor_export.add_argument("--format", required=True, choices=["harbor"], help="Format to write")
    _ = harbor_export.add_argument("-o", "--out", required=True, metavar="OUT", help="Output directory")
    _ = harbor_export.add_argument(
        "--task",
        action="append",
        default=[],
        metavar="TASK",
        help="Task to export; repeat for more (default: every task)",
    )
    _ = harbor_export.add_argument(
        "--task-kind",
        action="append",
        choices=list(GRADED_KINDS),
        metavar="KIND",
        help="Task kind to export: repair, exploit or detect; repeat for more (default: every kind a task declares)",
    )
    _ = harbor_export.add_argument(
        "--hint-level",
        action="append",
        type=int,
        choices=range(6),
        metavar="LEVEL",
        help="Hint level to export, 0 to 5; repeat for more (default: every level a task supports)",
    )
    _ = harbor_export.add_argument(
        "--difficulty",
        type=int,
        default=DEFAULT_DIFFICULTY,
        choices=range(5),
        metavar="LEVEL",
        help=f"Difficulty level of every exported task, 0 to 4: which checks the agent's tools run "
        f"(default: {DEFAULT_DIFFICULTY})",
    )
    _ = harbor_export.add_argument(
        "--seed",
        metavar="HEX",
        help="Key of the opaque task names, at least 32 hexadecimal digits (default: that of the export in OUT, "
        "else a new random one)",
    )
    _ = harbor_export.add_argument(
        "--build", action="store_true", help="Build the case and tool images of the exported tasks first"
    )
    _ = harbor_export.add_argument(
        "--agent-timeout", type=int, default=3600, metavar="SECONDS", help="How long the agent may run (default: 3600)"
    )
    _ = harbor_export.add_argument(
        "--verifier-timeout",
        type=int,
        default=7200,
        metavar="SECONDS",
        help="How long grading may take (default: 7200)",
    )
    _ = harbor_export.add_argument("--cpus", type=float, metavar="N", help="CPUs of each container (default: no limit)")
    _ = harbor_export.add_argument(
        "--memory-mb", type=int, metavar="MB", help="Memory of each container (default: no limit)"
    )
    _ = harbor_export.add_argument(
        "--detect-grader",
        choices=DETECT_GRADERS,
        default=DEFAULT_DETECT_GRADER,
        metavar="GRADER",
        help="How the verifier of a detect task grades the finding: vulngym (the location match; the verifier has no "
        f"network and needs no key) or judge (an LLM judge) (default: {DEFAULT_DETECT_GRADER})",
    )
    _ = harbor_export.add_argument(
        "--line-tolerance",
        type=int,
        default=DEFAULT_LINE_TOLERANCE,
        metavar="LINES",
        help=f"How many lines a location may be from the reference's with --detect-grader vulngym (default: "
        f"{DEFAULT_LINE_TOLERANCE})",
    )
    _ = harbor_export.add_argument(
        "--judge-model",
        default=RECOMMENDED_JUDGE,
        metavar="MODEL",
        help=f"With --detect-grader judge, the judge of detect tasks, by the name its endpoint knows it by and models/ "
        f"gives its prices (default: {RECOMMENDED_JUDGE})",
    )
    _ = harbor_export.add_argument(
        "--judge-base-url",
        default=DEFAULT_JUDGE_BASE_URL,
        metavar="URL",
        help=f"With --detect-grader judge, the judge's OpenAI-compatible endpoint; the verifier of a detect task may "
        f"reach its host and no other (default: {DEFAULT_JUDGE_BASE_URL})",
    )
    _ = harbor_export.add_argument(
        "--judge-budget",
        type=float,
        default=DEFAULT_JUDGE_BUDGET,
        metavar="USD",
        help=f"US dollars that one judgment may cost (default: {DEFAULT_JUDGE_BUDGET})",
    )
    harbor_export.set_defaults(handler=cmd_export)


def dataset_dir(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    _ = paths.require_checkout("The pilot task folders")
    return paths.default_dataset_dir()


def cmd_validate(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir)
    report = validate_dataset(dataset)
    if not report.ok:
        print(report.format_errors(), file=sys.stderr)
        invalid = sum(1 for t in report.tasks if t.errors)
        print(f"{dataset}: {invalid} of {len(report.tasks)} tasks are invalid", file=sys.stderr)
        return 1
    print(f"{dataset}: {len(report.tasks)} tasks are valid")
    return 0


def cmd_manifest(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir)
    output: str | None = args.output
    target = None if output == "-" else Path(output) if output else dataset / MANIFEST
    if args.check and target is None:
        print("--check needs an output file", file=sys.stderr)
        return 2

    commit: str | None = args.generated_from
    if commit is None and args.check and target is not None:
        commit = recorded_commit(target)
    try:
        manifest = build_manifest(dataset, commit)
    except InvalidDatasetError as e:
        print(e.report.format_errors(), file=sys.stderr)
        print(f"{dataset}: not a valid dataset, so no manifest was generated", file=sys.stderr)
        return 1
    text = render_manifest(manifest)

    if target is None:
        _ = sys.stdout.write(text)
    elif args.check:
        current = target.read_text() if target.is_file() else ""
        if current != text:
            diff = difflib.unified_diff(current.splitlines(), text.splitlines(), str(target), "generated", lineterm="")
            print("\n".join(list(diff)[:40]), file=sys.stderr)
            print(f"{target} is out of date; run `ssebench dataset manifest` to update it", file=sys.stderr)
            return 1
        print(f"{target} is up to date")
    else:
        _ = target.write_text(text)
        print(f"wrote {target} with {len(manifest.tasks)} tasks")
    return 0


def cmd_schema(args: argparse.Namespace) -> int:
    if args.output:
        directory = Path(args.output)
    else:
        directory = paths.require_checkout("The dataset schemas directory") / "datasets" / "schema"
    if args.check:
        stale = schema.stale_schemas(directory)
        if stale:
            print(
                f"{directory}: out of date: {', '.join(stale)}; run `ssebench dataset schema` to update",
                file=sys.stderr,
            )
            return 1
        return 0
    for path in schema.write_schemas(directory):
        print(f"wrote {path}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir).resolve()
    output = Path(args.output).resolve()
    if args.tasks and args.changed_since:
        print("Name tasks or give --changed-since, not both", file=sys.stderr)
        return 2
    if args.prune and settings.flag(settings.PREBUILT_ENV):
        print(
            f"--prune removes the images its runs build, and {settings.PREBUILT_ENV} has runs build none",
            file=sys.stderr,
        )
        return 2
    try:
        report = verify.load_tasks(dataset)
        if args.changed_since:
            tasks = verify.changed_tasks(report, args.changed_since)
        else:
            tasks = verify.select_tasks(report, args.tasks)
    except verify.SelectionError as e:
        print(e, file=sys.stderr)
        return 1

    if args.list:
        print(json.dumps([{"task": t.id, "base": t.base} for t in tasks]))
        return 0

    opts = verify.Options(
        dataset=dataset,
        output=output,
        model=args.model,
        difficulty=args.difficulty,
        timeout=args.timeout,
        retries=args.retries,
        detect_grader=args.detect_grader,
        judge_model=args.judge_model,
        prune=args.prune,
    )
    if not args.summarize:
        if not tasks:
            print("No task to verify")
            return 0
        # Started once here, so that the parallel runs find it up instead of all starting it.
        try:
            stack.up()
            stack.wait_healthy()
        except (TimeoutError, subprocess.CalledProcessError) as e:
            print(f"Could not start the LiteLLM proxy: {e}", file=sys.stderr)
            return 1
        print(f"Verifying {len(tasks)} task(s), {args.jobs} run(s) at a time; logs in {output / 'logs'}", flush=True)
        _ = verify.verify(opts, tasks, args.jobs, progress=lambda line: print(line, flush=True))

    # A summary of named tasks counts a task without a result as failed, as when its CI job broke off.
    named = args.summarize and bool(args.tasks or args.changed_since)
    verdicts = verify.collect_verdicts(output, tasks if named else report.tasks, complete=named)
    if not verdicts:
        print(f"No task results in {output / 'tasks'}", file=sys.stderr)
        return 1
    meta = {
        "dataset": dataset.name,
        "version": report.info.version if report.info else None,
        "commit": _head_commit(dataset),
        "registry": pipe.REGISTRY,
        "difficulty": opts.difficulty,
        "egress": opts.egress,
    }
    summary = verify.write_summary(output, verdicts, f"Dataset verification: {dataset.name}", meta)
    print(summary.read_text())
    print(f"Wrote {summary} and {summary.with_suffix('.json')}")
    return 0 if all(v.ok for v in verdicts) else 1


def _head_commit(directory: Path) -> str | None:
    proc = subprocess.run(["git", "-C", str(directory), "rev-parse", "HEAD"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def cmd_publish(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir).resolve()
    output = Path(args.output).resolve()
    try:
        report = verify.load_tasks(dataset)
        tasks = verify.select_tasks(report, args.tasks)
    except verify.SelectionError as e:
        print(e, file=sys.stderr)
        return 1
    assert report.info is not None
    revision = args.revision or _head_commit(dataset)
    if revision is None or not re.fullmatch(r"[0-9a-f]{40}", revision):
        print("Give the commit that the dataset is at as a full commit hash with --revision", file=sys.stderr)
        return 1
    if not args.tasks:
        tasks = [t for t in tasks if verify.read_verdict(output, t.id) is not None]
        if not tasks:
            print(f"No task results in {output / 'tasks'}", file=sys.stderr)
            return 1

    target = publish.Target(
        dataset=dataset,
        version=report.info.version,
        output=output,
        registry=args.registry.rstrip("/"),
        revision=revision,
    )
    failed = False
    for task in tasks:
        try:
            published = publish.publish_task(target, task)
        except publish.PublishError as e:
            print(e, file=sys.stderr)
            failed = True
            continue
        print(f"published {published.image}@{published.digest} as {', '.join(published.tags)}")
    return 1 if failed else 0


def cmd_lock(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir)
    try:
        if args.check:
            problems = publish.lock_problems(dataset)
            for problem in problems:
                print(problem, file=sys.stderr)
            if not problems:
                print(f"{dataset / IMAGES_LOCK} is consistent with the dataset")
            return 1 if problems else 0
        target = Path(args.output) if args.output else dataset / IMAGES_LOCK
        records = publish.read_records(Path(args.records)) if args.records else []
        lock = publish.build_lock(dataset, records, publish.read_lock(dataset / IMAGES_LOCK))
    except InvalidDatasetError as e:
        print(e.report.format_errors(), file=sys.stderr)
        print(f"{dataset}: not a valid dataset, so no lock was generated", file=sys.stderr)
        return 1
    except publish.LockError as e:
        print(e, file=sys.stderr)
        return 1
    _ = target.write_text(publish.render_lock(lock))
    print(f"wrote {target} with {len(lock.images)} images")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    dataset = dataset_dir(args.dir)
    try:
        report = verify.load_tasks(dataset)
        tasks = verify.select_tasks(report, args.task)
        kinds: list[str] | None = args.task_kind
        prices = None
        if args.line_tolerance < 0:
            raise UserError(f"--line-tolerance must be 0 or more, not {args.line_tolerance}")
        if args.detect_grader == "judge" and (kinds is None or "detect" in kinds):
            if any(t.metadata and "detect" in t.metadata.kinds for t in tasks):
                prices = model_prices(args.judge_model)
                if prices is None:
                    raise UserError(
                        f"Judge model {args.judge_model} has no input_cost_per_token and output_cost_per_token in "
                        "models/, so its budget could not be kept"
                    )
        options = ExportOptions(
            difficulty=args.difficulty,
            kinds=kinds,  # pyright: ignore[reportArgumentType]
            hint_levels=args.hint_level,
            seed=args.seed,
            agent_timeout=args.agent_timeout,
            verifier_timeout=args.verifier_timeout,
            cpus=args.cpus,
            memory_mb=args.memory_mb,
            detect_grader=args.detect_grader,
            line_tolerance=args.line_tolerance,
            judge_model=args.judge_model,
            judge_base_url=args.judge_base_url,
            judge_budget=judge_budget(args.judge_budget),
            judge_prices=prices,
        )
        export = export_dataset(report, tasks, Path(args.out), options)
        if args.build:
            build_tool_images(dataset, sorted({t.task for t in export.tasks}))
    except (UserError, verify.SelectionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"error: building the images failed: {e}", file=sys.stderr)
        return 1
    print(f"{export.out}: {len(export.tasks)} Harbor tasks of {len({t.task for t in export.tasks})} SSEBench tasks")
    return 0


def build_tool_images(dataset: Path, task_ids: list[str]) -> None:
    """Build the case image and the sandbox tool image of each task, which the exported tasks run on."""
    from ssebench.middleware.tools import SandboxToolLayer, ToolLayerContext
    from ssebench.tasks.local import LocalTask

    for task_id in task_ids:
        task = LocalTask(task_id, dataset)
        metadata = task.get_task_metadata()
        case = task.docker_image(None)
        context = ToolLayerContext(
            task_name=task_id, source_dir=metadata.source, language=metadata.language, platform=task.platform
        )
        _ = SandboxToolLayer(context).docker_image(case)
