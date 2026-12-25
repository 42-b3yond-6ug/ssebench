"""Hint levels: the hints file and `repair.interface`, their leak checks, `--hint-level`, and the manifest."""

import argparse
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from ssebench import stack
from ssebench.cli import cli
from ssebench.dataset.generate import build_manifest, render_manifest
from ssebench.dataset.leaks import Reference, hint_leaks, interface_errors, read_text, reference_of
from ssebench.dataset.validate import validate_dataset
from ssebench.errors import UserError
from ssebench.runner import BenchmarkSandboxRunner
from ssebench.runner.reference import REFERENCE_AGENT
from ssebench.runner.result import PerTaskEvaluationResult
from ssebench.tasks import LocalTask
from ssebench.tasks.hints import (
    Hints,
    Interface,
    InterfaceItem,
    check_hint_level,
    hint_levels,
    load_hints,
    load_interface,
)
from ssebench.tasks.metadata import TaskMetadata

TaskConfig = Callable[[str], dict[str, Any]]
MakeTask = Callable[..., Path]

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures" / "hints"
GJSON = ROOT / "tests" / "datasets" / "example" / "gjson-196-bf4efcb-example"
PILOT = ROOT / "datasets" / "pilot"

HINTS = {
    "class": "This code has an out-of-bounds read (CWE-125): crafted input crashes the program.",
    "file": "The vulnerable code is in src/parse.c.",
    "function": "Look at parse_header, which copies the header without checking its length.",
    "issue": "Parsing a file with a long header crashes.\n\nExpected: an error. Actual: a crash.",
}
INTERFACE = [{"package": "src/parse.c", "name": "MAX_HEADER", "signature": "#define MAX_HEADER 256", "meaning": "x"}]


# The fixtures: hints of two pilot tasks and of a synthetic TypeScript project


def fixture_reference(case: str) -> Reference:
    if case == "gjson-196-bf4efcb" or (PILOT / case).is_dir():
        task = GJSON if case == "gjson-196-bf4efcb" else PILOT / case
        metadata = TaskMetadata.model_validate(yaml.safe_load((task / "sse" / "config.yaml").read_text()))
        return reference_of(metadata, lambda p: read_text(task / "sse" / p.removeprefix("scripts/")))
    folder = FIXTURES / case
    info = yaml.safe_load((folder / "case.yaml").read_text())
    return Reference(
        language=info["language"],
        patch=read_text(folder / "patch.diff") or "",
        tests=read_text(folder / "test.diff") or "",
        pocs=tuple(t for p in folder.glob("poc.*") if (t := read_text(p)) is not None),
        commits=(info["patch_commit"],),
    )


def hints_of(case: str) -> Path:
    return GJSON / "sse" / "hints.yaml" if case == "gjson-196-bf4efcb" else FIXTURES / case / "hints.yaml"


@pytest.mark.parametrize("case", ["gjson-196-bf4efcb", "gin-bfc8ca2", "synthetic-ts"])
def test_the_fixture_hints_pass_the_leak_checks(case: str) -> None:
    hints = load_hints(hints_of(case))

    assert hint_leaks(hints, fixture_reference(case)) == []


def test_the_fixture_interface_passes_its_checks() -> None:
    items = load_interface(FIXTURES / "gin-bfc8ca2" / "interface.yaml").root

    assert [i.name for i in items] == ["Engine.prepareTrustedCIDRs", "Engine.TrustedProxies", "Engine.trustedCIDRs"]
    assert interface_errors(items, fixture_reference("gin-bfc8ca2")) == []


def edited(case: str, key: str, text: str) -> Hints:
    hints = load_hints(hints_of(case))
    return hints.model_copy(update={{"class": "class_"}.get(key, key): text})


@pytest.mark.parametrize(
    ("case", "key", "text", "message"),
    [
        ("gjson-196-bf4efcb", "issue", "See https://github.com/tidwall/gjson/issues/196.", "issue: contains a URL"),
        ("gjson-196-bf4efcb", "issue", "Fixed upstream in bf4efcb3c.", "issue: contains the fix commit bf4efcb"),
        ("gin-bfc8ca2", "issue", "Upstream fixed it in BFC8CA28 last year.", "contains the fix commit bfc8ca2"),
        ("gin-bfc8ca2", "class", "This is GHSA-h395-qcrw-5vmq.", "class: contains the advisory ID GHSA-h395"),
        ("synthetic-ts", "function", "Known as CVE-2099-12345.", "function: contains the advisory ID CVE-2099-12345"),
        ("gjson-196-bf4efcb", "issue", "Run this:\n\n```go\nGet(x, x)\n```", "issue: contains a code fence"),
        (
            "gjson-196-bf4efcb",
            "function",
            "The guard should read if len(json) >= 2 && (json[0] == '[' || json[0] == '{') { instead.",
            "function: quotes a line the reference patch adds",
        ),
        (
            "gjson-196-bf4efcb",
            "issue",
            'Call it with testJson := `[#.@pretty.@join:{""[]""preserve"3,"][{]]]` as both arguments.',
            "issue: quotes the reference PoC",
        ),
        ("gjson-196-bf4efcb", "class", "A logic error in gjson.go crashes the process.", "class: names gjson.go"),
        (
            "synthetic-ts",
            "class",
            "A path traversal in the packages/storage code lets a client write any file.",
            "class: names packages/storage",
        ),
        ("synthetic-ts", "class", "A path traversal in the storage package.", "class: names packages/storage"),
        ("gin-bfc8ca2", "class", "Spoofing whenever the router has to iterate.", "class: names the function iterate"),
        (
            "synthetic-ts",
            "file",
            "The bug is in keys.ts, around objectKey.",
            "file: names the function objectKey, from the reference patch's hunk headers",
        ),
        (
            "gin-bfc8ca2",
            "file",
            "It is in context.go, after (*Context).ShouldBindBodyWith.",
            "file: names the function ShouldBindBodyWith",
        ),
    ],
)
def test_the_leak_checks_catch_what_a_level_must_not_contain(case: str, key: str, text: str, message: str) -> None:
    errors = hint_leaks(edited(case, key, text), fixture_reference(case))

    assert any(message in e for e in errors), errors


@pytest.mark.parametrize(
    ("key", "text"),
    [
        # Level 3 names the function; level 2 the file; prose that only resembles a name is not one.
        ("function", "Look at unwrap and at execModifier."),
        ("file", "The code is in gjson.go, the main file of the package."),
        ("class", "The library slices a string with invalid bounds and panics."),
    ],
)
def test_each_level_may_say_what_it_adds(key: str, text: str) -> None:
    assert hint_leaks(edited("gjson-196-bf4efcb", key, text), fixture_reference("gjson-196-bf4efcb")) == []


def test_a_directory_named_as_a_word_is_not_a_path() -> None:
    # `server` is a directory of the patch below and an ordinary word.
    ref = Reference(language="typescript", patch="+++ b/packages/server/src/index.ts\n")
    plain = Hints.model_validate(HINTS | {"class": "A request makes the server leak memory (CWE-401)."})
    named = Hints.model_validate(HINTS | {"class": "A request makes the server package leak memory (CWE-401)."})

    assert hint_leaks(plain, ref) == []
    assert hint_leaks(named, ref) == ["class: names packages/server, which the reference patch touches"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": "Engine.prepare.TrustedCIDRs"}, "must be Ident or Type.Member"),
        (
            {"signature": "func (engine *Engine) prepareTrustedCIDRs() ([]*net.IPNet, error) { panic(0) }"},
            "without a body",
        ),
        (
            {"signature": "func (engine *Engine) prepare() ([]*net.IPNet, error)"},
            "does not declare 'prepareTrustedCIDRs'",
        ),
        ({"meaning": "Parses the proxies so that the spoofing is fixed."}, "describes the bug or the fix"),
        ({"meaning": "x" * 201}, "at most 200 characters"),
        ({"meaning": "See https://example.org."}, "contains a URL"),
        (
            {"name": "Engine.Unused", "signature": "func (engine *Engine) Unused()"},
            "the hidden tests do not use 'Unused'",
        ),
    ],
)
def test_the_interface_checks_catch_a_bad_item(change: dict[str, str], message: str) -> None:
    items = load_interface(FIXTURES / "gin-bfc8ca2" / "interface.yaml").root
    items[0] = items[0].model_copy(update=change)

    errors = interface_errors(items, fixture_reference("gin-bfc8ca2"))

    assert any(message in e for e in errors), errors


def test_an_interface_item_must_be_declared_by_the_patch() -> None:
    ref = fixture_reference("gin-bfc8ca2")
    item = InterfaceItem(
        package="p", name="ParseProxies", signature="func ParseProxies() []string", meaning="Lists them."
    )

    assert "[0]: no line the reference patch adds declares 'ParseProxies'" in interface_errors([item], ref)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({k: v for k, v in HINTS.items() if k != "issue"}, "issue"),
        (HINTS | {"file": "  "}, "file"),
        (HINTS | {"L5": "more"}, "L5"),
    ],
)
def test_a_hints_file_needs_exactly_its_four_levels(data: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _ = Hints.model_validate(data)


def test_the_hint_text_of_a_level_joins_the_levels_below_it() -> None:
    hints = Hints.model_validate(HINTS)

    assert hints.text(0) is None
    assert hints.text(1) == HINTS["class"]
    assert hints.text(3) == "\n\n".join([HINTS["class"], HINTS["file"], HINTS["function"]])
    assert hints.text(5) == hints.text(4)


# Dataset validation and the manifest


def test_the_example_task_with_hints_is_valid() -> None:
    report = validate_dataset(GJSON.parent)

    assert report.ok, report.format_errors()
    assert build_manifest(GJSON.parent).tasks[0].hint_levels == [0, 1, 2, 3, 4, 5]


def hinted_task(dataset: Path, make_task: MakeTask, task_id: str = "demo-1", **hints: str) -> Path:
    task = make_task(dataset, task_id, {"hints": "reports/hints.yaml"})
    _ = (task / "sse" / "reports" / "hints.yaml").write_text(yaml.safe_dump(HINTS | hints))
    return task


def test_a_task_with_valid_hints_is_valid(tmp_path: Path, make_task: MakeTask) -> None:
    _ = hinted_task(tmp_path, make_task)

    report = validate_dataset(tmp_path)

    assert report.ok, report.format_errors()


def test_validate_reports_a_leak_and_a_malformed_hints_file(tmp_path: Path, make_task: MakeTask) -> None:
    _ = hinted_task(tmp_path, make_task, "demo-1", issue="See https://example.org/issue/1.")
    task = hinted_task(tmp_path, make_task, "demo-2")
    _ = (task / "sse" / "reports" / "hints.yaml").write_text("class: only one level\n")

    errors = validate_dataset(tmp_path).format_errors()

    assert "sse/reports/hints.yaml: issue: contains a URL" in errors
    assert "sse/reports/hints.yaml: file: Field required" in errors


def test_validate_checks_the_repair_interface(tmp_path: Path, make_task: MakeTask) -> None:
    task = make_task(tmp_path, "demo-1", {"repair": {"interface": "reports/interface.yaml"}})
    _ = (task / "sse" / "reports" / "interface.yaml").write_text(yaml.safe_dump(INTERFACE))

    errors = validate_dataset(tmp_path).format_errors()

    # The task's hidden tests and patch (conftest) use and declare nothing.
    assert "sse/reports/interface.yaml: [0]: the hidden tests do not use 'MAX_HEADER'" in errors
    assert "not implemented" not in errors


def test_the_manifest_lists_the_hint_levels_of_a_task_with_hints(tmp_path: Path, make_task: MakeTask) -> None:
    _ = make_task(tmp_path, "demo-1")
    _ = hinted_task(tmp_path, make_task, "demo-2")

    data = json.loads(render_manifest(build_manifest(tmp_path)))
    plain, hinted = data["tasks"]

    assert "hint_levels" not in plain and "hints" not in plain["metadata"]
    assert hinted["hint_levels"] == [0, 1, 2, 3, 4, 5] and hinted["metadata"]["hints"] == "reports/hints.yaml"


def test_the_pilot_manifest_has_no_hint_keys() -> None:
    data = json.loads((ROOT / "datasets" / "pilot" / "manifest.json").read_text())

    for task in data["tasks"]:
        assert "hint_levels" not in task and "hints" not in task["metadata"]


def test_tasks_list_filters_by_hint_level(
    tmp_path: Path, make_task: MakeTask, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = make_task(tmp_path, "demo-1")
    _ = hinted_task(tmp_path, make_task, "demo-2")

    with pytest.raises(SystemExit):
        cli.main(["tasks", "list", "--local", str(tmp_path), "--hint-level", "3"])

    assert capsys.readouterr().out.split()[3:] == ["demo-2", "c", "demo"]


# Choosing a level


def test_a_task_without_hints_supports_levels_0_and_5(task_config: TaskConfig) -> None:
    m = TaskMetadata.model_validate(task_config("demo-1"))

    assert hint_levels(m) == [0, 5]
    for level in (0, 5):
        check_hint_level(m, level)
    for level in (1, 2, 3, 4):
        with pytest.raises(
            UserError, match=f"^task demo-1 has no hints file, so it supports hint levels 0 and 5, not {level}$"
        ):
            check_hint_level(m, level)
    with_hints = TaskMetadata.model_validate(task_config("demo-1") | {"hints": "hints.yaml"})
    assert hint_levels(with_hints) == [0, 1, 2, 3, 4, 5]


def run_args(tmp_path: Path, **changes: object) -> argparse.Namespace:
    return argparse.Namespace(
        **{
            "model": None,
            "agent": REFERENCE_AGENT,
            "task": "demo-1",
            "local": str(tmp_path / "pilot"),
            "catalog": "",
            "mode": "sandbox",
            "tool_layer": None,
            "timeout": 60,
            "difficulty": 2,
            "task_kind": "repair",
            "hint_level": 3,
            "keep_container": False,
            "egress": None,
        }
        | changes
    )


def test_run_refuses_an_unsupported_level_before_it_builds_or_starts_anything(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_task: MakeTask, caplog: pytest.LogCaptureFixture
) -> None:
    _ = make_task(tmp_path / "pilot", "demo-1")
    started: list[str] = []
    monkeypatch.setattr(stack, "up", lambda: started.append("proxy"))
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: started.append("build"))

    assert cli.cmd_run(run_args(tmp_path)) == 1
    assert started == []
    assert "task demo-1 has no hints file, so it supports hint levels 0 and 5, not 3" in caplog.text


def test_the_cli_offers_levels_0_to_5_and_defaults_to_5() -> None:
    parser, _ = cli.build_parser()

    assert parser.parse_args(["run", "--task", "t", "--agent", "dummy"]).hint_level == 5
    with pytest.raises(SystemExit):
        _ = parser.parse_args(["run", "--task", "t", "--agent", "dummy", "--hint-level", "6"])


def runner_for(tmp_path: Path, make_task: MakeTask, level: int) -> BenchmarkSandboxRunner:
    from ssebench.agents import Agent
    from ssebench.models import NoModel

    _ = hinted_task(tmp_path / "pilot", make_task)
    task = LocalTask("demo-1", tmp_path / "pilot")
    return BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name="demo-1"), task, 60, 2, hint_level=level)


def test_the_runner_passes_the_level_to_the_container_and_the_summary(tmp_path: Path, make_task: MakeTask) -> None:
    from ssebench.backends import Images

    runner = runner_for(tmp_path, make_task, 3)
    runner.images = Images(agent="agent-image")

    assert runner.run_spec(tmp_path / "run", None).env["SSE_HINT_LEVEL"] == "3"
    assert runner._run_config().hint_level == 3  # pyright: ignore[reportPrivateUsage]


def test_a_runner_refuses_an_unsupported_level_without_the_cli(tmp_path: Path, make_task: MakeTask) -> None:
    from ssebench.agents import Agent
    from ssebench.models import NoModel

    _ = make_task(tmp_path / "pilot", "demo-1")
    task = LocalTask("demo-1", tmp_path / "pilot")
    with pytest.raises(UserError, match="supports hint levels 0 and 5, not 2"):
        _ = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name="demo-1"), task, 60, 2, hint_level=2)


def test_a_sidecar_pair_passes_the_level_and_names_no_task() -> None:
    from ssebench.backends import SidecarPair

    pair = SidecarPair(
        task_name="gjson-196-bf4efcb", source_dir="/s", environment_image="e", difficulty=2, hint_level=0, run_id="r1"
    )

    assert pair.shared_env()["SSE_HINT_LEVEL"] == "0"
    assert pair.environment_name == "ssebench-env-r1"


def test_a_summary_without_a_hint_level_was_a_level_5_run() -> None:
    summary = next(ROOT.glob("tools/report/fixtures/results/*/*/*/*/summary.json"))
    data = json.loads(summary.read_text())
    data["config"].pop("hint_level", None)

    assert PerTaskEvaluationResult.model_validate(data).config.hint_level == 5


# The review's adversarial examples


def test_a_package_in_quotes_or_backticks_is_named() -> None:
    ref = Reference(language="go", patch="+++ b/middleware/csrf/csrf.go\n")
    for text in ("A forgery check in the `csrf` package is skipped.", "The 'csrf' package skips it.", 'package "csrf"'):
        hints = Hints.model_validate(HINTS | {"class": text})
        assert "class: names middleware/csrf, which the reference patch touches" in hint_leaks(hints, ref), text


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("const sanitize = input => {", "sanitize"),
        ("export const isAllowed: Guard = (req) => {", "isAllowed"),
        ("const updateInvoice = async (", "updateInvoice"),
        ("const createUploadSession = async (req: Request, res: Response, next: NextFunc", "createUploadSession"),
        ("export const initializeCacheClient: any = () => {", "initializeCacheClient"),
        ("  async handleRequest(req: Request, res: Response, next: NextFunctio", "handleRequest"),
        ("  private static resolvePath<T>(", "resolvePath"),
        ("export async function sendDigest(", "sendDigest"),
        ("module.exports.parse = function (input) {", "parse"),
        ("  validate: async (value) => {", "validate"),
        ("export const check: (x: string) => boolean = (x) => {", "check"),
    ],
)
def test_node_hunk_headers_name_their_function(header: str, name: str) -> None:
    ref = Reference(language="typescript", patch=f"@@ -1,2 +1,2 @@ {header}\n")

    assert ref.hunk_functions() == {name}


@pytest.mark.parametrize(
    "header",
    ["export class BillingService {", "import { a } from './b'", "const AppRoutes = {", "if (x) {", "constructor() {"],
)
def test_node_hunk_headers_without_a_function_name_none(header: str) -> None:
    assert Reference(language="typescript", patch=f"@@ -1,2 +1,2 @@ {header}\n").hunk_functions() == set()


@pytest.mark.parametrize(
    ("header", "name"),
    [
        # Git's default hunk headers: the type declaration in column 0.
        ("public class P {", "P"),
        ("abstract class JSONParserBase {", "JSONParserBase"),
        ("public final class Utils extends Base implements Runnable {", "Utils"),
        ("interface Codec<T> {", "Codec"),
        ("public enum Mode {", "Mode"),
        ("public record Point(int x, int y) {", "Point"),
        ("public sealed interface Shape permits Circle {", "Shape"),
        ("@Deprecated public class Old {", "Old"),
        ('@SuppressWarnings("unchecked") final class Cache {', "Cache"),
        ("public @interface Marker {", "Marker"),
        # With `*.java diff=java`: the method, cut at 80 characters.
        ("protected <T> T readArray(JsonReaderI<T> mapper) throws ParseException, IOExcept", "readArray"),
        ("private static String toMessage(int position, int errorType, Object unexpectedOb", "toMessage"),
        ("protected Object readMain(JsonReaderI<?> mapper, boolean stop[]) throws ParseExc", "readMain"),
        ("    @Override public String toString() {", "toString"),
        ("    @Override", None),
        ("    @Test(timeout = 100) void parsesDeepInput() {", "parsesDeepInput"),
        ("  public Map<String, List<Integer>> index(String text) {", "index"),
        ("  public static byte[][] split(byte[] data) {", "split"),
        ("  public Parser(Reader in) {", "Parser"),
        ("  default <R extends Comparable<R>> R max(R a, R b) {", "max"),
        ("  synchronized void flush() throws IOException {", "flush"),
    ],
)
def test_java_hunk_headers_name_their_function(header: str, name: str | None) -> None:
    ref = Reference(language="java", patch=f"@@ -1,2 +1,2 @@ {header}\n")

    assert ref.hunk_functions() == ({name} if name else set())


@pytest.mark.parametrize(
    "header",
    [
        "import java.util.List;",
        "package net.example.json;",
        "    return parse(input);",
        "    new Thread(task).start();",
        "    } else if (depth > max) {",
        "    if (c == '[') {",
        "    throw new ParseException(pos, code);",
        "    synchronized (lock) {",
    ],
)
def test_java_hunk_headers_without_a_function_name_none(header: str) -> None:
    assert Reference(language="java", patch=f"@@ -1,2 +1,2 @@ {header}\n").hunk_functions() == set()


@pytest.mark.parametrize(
    ("header", "name"),
    [
        # Git's default hunk headers: the type declaration in column 0 of a file-scoped namespace, or the
        # namespace.
        ("public sealed class HeaderWriter", "HeaderWriter"),
        ("namespace TinyHeaders.Http", None),
        ("internal static partial class Native", "Native"),
        ("public readonly record struct Point(int X, int Y)", "Point"),
        ("public record Person(string Name);", "Person"),
        ("[Serializable] public class Cache<TKey, TValue> : IDisposable where TKey : notnull", "Cache"),
        ('[Obsolete("use Write")] public struct Old', "Old"),
        ("public interface IParser<T>", "IParser"),
        ("public enum Mode : byte", "Mode"),
        # With `*.cs diff=csharp`: the member, cut at 80 characters.
        ("    public HeaderWriter Add(string name, string value)", "Add"),
        ("    public HeaderWriter(string name)", "HeaderWriter"),
        ("    private static async Task<IReadOnlyList<string>> LoadAsync(Stream s, Cancellat", "LoadAsync"),
        ("    public static T Parse<T>(string text) where T : new()", "Parse"),
        ("    public (int Start, int End) Span(string text)", "Span"),
        ("    internal string? Find(string key)", "Find"),
        ("    protected virtual byte[] Read(int count)", "Read"),
        ("    public int[,] Grid(int n)", "Grid"),
        ("    public Dictionary<string, List<int>> Index(string text)", "Index"),
        ("    List<int>?[] Buckets(int n)", "Buckets"),
        ("    void IDisposable.Dispose()", "Dispose"),
        ("    [Fact] public void RejectsLineBreaks()", "RejectsLineBreaks"),
        ('    [HttpGet("{id}")] public async Task<IActionResult> Get(int id)', "Get"),
        ('    public override string ToString() => Block + "\\r\\n";', "ToString"),
        ("    public string Block => _block.ToString();", "Block"),
        ("    public int Count { get; private set; }", "Count"),
        ("    public static bool operator ==(Point a, Point b)", None),
    ],
)
def test_csharp_hunk_headers_name_their_function(header: str, name: str | None) -> None:
    ref = Reference(language="csharp", patch=f"@@ -1,2 +1,2 @@ {header}\n")

    assert ref.hunk_functions() == ({name} if name else set())


@pytest.mark.parametrize(
    "header",
    [
        "using System.Text;",
        "    return Parse(input);",
        "    if (value.Contains('\\n'))",
        "    throw new ArgumentException(name);",
        "    await Task.Delay(10);",
        "    var x = Foo(y);",
        "    foreach (var c in name)",
        "    lock (_gate)",
        "    } else if (depth > max) {",
        "    yield return Next();",
        "    using var stream = File.OpenRead(path);",
    ],
)
def test_csharp_hunk_headers_without_a_function_name_none(header: str) -> None:
    assert Reference(language="csharp", patch=f"@@ -1,2 +1,2 @@ {header}\n").hunk_functions() == set()


@pytest.mark.parametrize(
    ("header", "name"),
    [
        # Git's default hunk headers: the class or function in column 0.
        ("class Git(metaclass=_GitMeta):", "Git"),
        ("class Parser:", "Parser"),
        ("def cygpath(path: str) -> str:", "cygpath"),
        ("async def fetch(url, *, timeout=30):", "fetch"),
        ("def _merge[T](a: list[T], b: list[T]) -> list[T]:", "_merge"),
        ("def größe(x):", "größe"),
        # With `*.py diff=python`: the member, cut at 80 characters.
        ("    def render(self, **values: object) -> str:", "render"),
        ("    async def __aenter__(self):", "__aenter__"),
        ("        def wrapper(*args: P.args, **kwargs: P.kwargs) -> Coroutine[Any, Any, tup", "wrapper"),
    ],
)
def test_python_hunk_headers_name_their_function(header: str, name: str) -> None:
    assert Reference(language="python", patch=f"@@ -1,2 +1,2 @@ {header}\n").hunk_functions() == {name}


@pytest.mark.parametrize(
    "header",
    [
        "import os",
        "from string import Formatter",
        "PARSERS: tuple[Callable[[str], str], ...] = (",
        'if __name__ == "__main__":',
        "@pytest.fixture",
        "    return parse(value)",
        "defaults = load()",
        "classes = (A, B)",
    ],
)
def test_python_hunk_headers_without_a_function_name_none(header: str) -> None:
    assert Reference(language="python", patch=f"@@ -1,2 +1,2 @@ {header}\n").hunk_functions() == set()


def test_generic_lines_of_a_python_poc_prove_no_leak() -> None:
    poc = (
        "from tinynotice import Account, Notice\n"
        'if __name__ == "__main__":  # run by hand\n'
        "# a comment that says something\n"
        'text = Notice("{account.api_token}").render(account=ada)\n'
    )

    assert Reference(language="python", pocs=(poc,)).poc_lines() == {
        'text = Notice("{account.api_token}").render(account=ada)'
    }


@pytest.mark.parametrize("language", ["csharp", "java", "python", "typescript", "c"])
@pytest.mark.parametrize(
    "context",
    [
        " " * 20_000,
        "public " * 5_000,
        "<" * 20_000,
        "@a " * 5_000 + "x",
        "a." * 10_000 + " ",
        "[a] " * 5_000,
        "(" * 20_000,
    ],
)
def test_a_long_hand_written_hunk_header_is_read_quickly(language: str, context: str) -> None:
    ref = Reference(language=language, patch=f"@@ -1,2 +1,2 @@ {context}\n")

    started = time.perf_counter()
    _ = ref.hunk_functions()

    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    ("language", "signature"),
    [
        ("typescript", "handle(req: Request): void { this.count = 1 }"),
        ("typescript", "export function limit(n: number): number { n }"),
        ("rust", "pub(crate) fn limit(&self) -> usize { self.max }"),
        ("rust", "unsafe fn limit(p: *const u8) -> usize { 0 }"),
        ("go", "func (e *Engine) Limit(size int) {}"),
        ("c", "int limit(void) {}"),
        ("go", "func NewSet() map[string]struct{} {}"),
        ("java", "public int limit() { return max; }"),
        ("csharp", "public int Limit() { return _max; }"),
        ("csharp", "public int Limit => _max;"),
        ("python", "def limit(self) -> int: return self._max"),
        ("python", "def reset(self): self._count = 0"),
        ("python", "def reset(self) -> None: self._count = 0"),
        ("python", "class Limit(Base): size = 1"),
        ("python", "class Limit: size = 1"),
        ("csharp", "public void Reset() { _count = 0; }"),
        ("typescript", "load(): Promise<{ max: number }> { this.x = 1 }"),
    ],
)
def test_a_signature_with_a_body_is_refused(language: str, signature: str) -> None:
    item = InterfaceItem(package="p", name="x", signature=signature, meaning="Sets the limit.")

    assert any("without a body" in e for e in interface_errors([item], Reference(language=language)))


@pytest.mark.parametrize(
    ("language", "signature"),
    [
        ("go", "func NewSet() map[string]struct{}"),
        ("go", "type WriteFS interface { OpenWritable(name string) (WritableFile, error) }"),
        ("typescript", "limit(): { max: number }"),
        ("typescript", "load(): Promise<{ max: number }>"),
        ("rust", "pub(crate) fn limit(&self) -> usize;"),
        ("java", "public static <T> T parse(String text, Class<T> type) throws ParseException"),
        ("csharp", "public static T Parse<T>(string text) where T : new()"),
        ("csharp", "public int Count { get; private set; }"),
        ("python", "def limit(self, size: int = 0, *, names: tuple[str, ...] = ()) -> dict[str, int]"),
        ("python", "async def limit(self, check: Callable[[int], bool], extra: dict = {}) -> None:"),
        ("python", "def limit(self) -> int: ..."),
        ("python", "class Limit(Base):"),
        ("python", "limit: int = 10"),
    ],
)
def test_a_signature_without_a_body_is_accepted(language: str, signature: str) -> None:
    item = InterfaceItem(package="p", name="x", signature=signature, meaning="Sets the limit.")

    assert not any("without a body" in e for e in interface_errors([item], Reference(language=language)))


@pytest.mark.parametrize(
    "text", ["Run this:\n\n> ```go\n> Get(x, x)\n> ```", "Call it as ```Get(x, x)``` to see it.", "- ~~~\n  x\n  ~~~"]
)
def test_a_fence_anywhere_is_refused(text: str) -> None:
    hints = Hints.model_validate(HINTS | {"issue": text})

    assert "issue: contains a code fence" in hint_leaks(hints, Reference(language="go"))


def test_block_scalars_are_trimmed_before_the_checks() -> None:
    data = "- package: p\n  name: F\n  signature: |\n    func F()\n  meaning: |\n    Does F.\n"
    items = Interface.model_validate(yaml.safe_load(data)).root
    ref = Reference(language="go", patch="@@ -1,0 +1,1 @@\n+func F() {\n", tests="@@ -1,0 +1,1 @@\n+F()\n")

    assert (items[0].signature, items[0].meaning) == ("func F()", "Does F.")
    assert interface_errors(items, ref) == []
    with pytest.raises(ValidationError):
        _ = Interface.model_validate(yaml.safe_load("- {package: p, name: F, signature: func F(), meaning: '  '}"))


def test_hunk_lines_that_start_like_file_headers_are_content() -> None:
    # `--i;` removed and `++count_of_entries_in_the_table;` added are hunk lines, not file headers.
    patch = (
        "diff --git a/f.c b/f.c\n--- a/f.c\n+++ b/f.c\n@@ -1,2 +1,2 @@ int scan(void)\n"
        "---index_of_the_entries_in_the_table;\n+++count_of_entries_in_the_table_seen;\n"
    )
    ref = Reference(language="c", patch=patch)

    assert ref.added_lines() == {"++count_of_entries_in_the_table_seen;"}
    assert ref.touched_paths()[0] == {"f.c"}
    assert ref.patch_added() == "++count_of_entries_in_the_table_seen;"


def test_a_long_rustsec_id_and_a_c_function_pointer() -> None:
    hints = Hints.model_validate(HINTS | {"issue": "Known as RUSTSEC-2024-00123."})
    assert "issue: contains the advisory ID RUSTSEC-2024-00123" in hint_leaks(hints, Reference(language="rust"))

    ref = Reference(language="c", patch="@@ -1,2 +1,2 @@ static int (*handler_for(int code))(void)\n")
    assert ref.hunk_functions() == {"handler_for"}
