"""A run whose agent failed and whose model answered no call is an error, not a failed patch."""

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from ssebench import stack
from ssebench.agents import Agent
from ssebench.backends import Images
from ssebench.backends.docker import DockerBackend
from ssebench.models import Model
from ssebench.models import model as model_module
from ssebench.runner import runner as runner_module
from ssebench.runner.lifecycle import RunEnd
from ssebench.runner.result import EvaluationResult, RunConfig, model_never_answered
from ssebench.runner.runner import BenchmarkSandboxRunner, record_results
from ssebench.tasks import LocalTask
from ssebench.tasks.metadata import TaskKind

TASK = "demo-1"
UNMODIFIED = {"build_success": True, "pov_passed": 0, "pov_total": 1, "func_test_success": True}


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK)
    return LocalTask(TASK, dataset)


def grade(exit_code: int | None, patch: dict[str, object] | None = None) -> EvaluationResult:
    runtime: dict[str, object] = {"agent_duration": 3, "agent_timeout": False, "evaluator_timeout": False}
    if exit_code is not None:
        runtime["agent_exit_code"] = exit_code
    return EvaluationResult.model_validate({"patch_result": patch or UNMODIFIED, "runtime_result": runtime})


@pytest.mark.parametrize(
    ("exit_code", "spend", "is_error"),
    [
        (1, 0.0, True),
        (124, 0.0, True),
        (1, 0.02, False),
        (0, 0.0, False),
        (None, 0.0, False),
        (1, None, True),
        (0, None, False),
        (None, None, False),
    ],
)
def test_only_a_failed_agent_without_known_spend_is_an_error(
    exit_code: int | None, spend: float | None, is_error: bool
) -> None:
    assert (model_never_answered(grade(exit_code), spend) is not None) is is_error


def test_a_model_without_a_price_is_judged_by_its_answers(task: LocalTask, tmp_path: Path) -> None:
    evaluator_file = tmp_path / "result.json"
    config = RunConfig(agent="claude-code", model="m", mode="sandbox", timeout=60, difficulty=2)
    for answered, status in ((True, "failed"), (False, "error")):
        _ = evaluator_file.write_text(grade(1).model_dump_json())
        summary = record_results(
            task, config, 0.0, evaluator_file, settled_spend=lambda: 0.0, answered=lambda answered=answered: answered
        )
        assert summary.grade.status == status


@pytest.mark.parametrize(
    ("answer", "answered"),
    [
        (lambda _: httpx.Response(200, json={"data": [{}], "total": 2, "total_pages": 2}), True),
        (lambda _: httpx.Response(200, json={"data": [], "total": 0, "total_pages": 0}), False),
        (lambda _: httpx.Response(500), False),
        (lambda _: httpx.Response(200, text="<html>"), False),
    ],
)
def test_the_proxys_log_says_whether_the_model_answered(
    answer: Callable[[httpx.Request], httpx.Response], answered: bool
) -> None:
    asked: list[httpx.Request] = []

    def proxy(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return answer(request)

    assert proxy_model(proxy).answered(seconds=0) is answered
    params = asked[0].url.params
    assert (params["user_id"], params["status_filter"]) == ("user", "success")


def record(
    task: LocalTask,
    tmp_path: Path,
    result: EvaluationResult,
    spend: float | None,
    settled: Callable[[], float | None] | None,
    kind: TaskKind = "repair",
    proxy_broke: Callable[[float], bool] | None = None,
    out_of_credit: Callable[[float], bool] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    evaluator_file = tmp_path / "result.json"
    _ = evaluator_file.write_text(result.model_dump_json())
    config = RunConfig(agent="claude-code", model="m", mode="sandbox", timeout=60, difficulty=2, task_kind=kind)
    record_results(
        task,
        config,
        spend,
        evaluator_file,
        settled_spend=settled,
        proxy_broke=proxy_broke,
        out_of_credit=out_of_credit,
    )
    return json.loads(evaluator_file.read_text()), json.loads((tmp_path / "summary.json").read_text())


def test_the_run_is_recorded_as_an_error_with_the_exit_code(task: LocalTask, tmp_path: Path) -> None:
    result, summary = record(task, tmp_path, grade(1), 0.0, lambda: 0.0)

    for record_ in (result, summary):
        assert record_["patch_result"]["status"] == "error"
        assert record_["patch_result"]["pov_passed"] == 0
        assert record_["runtime_result"]["agent_exit_code"] == 1
        assert "the model answered no call" in record_["patch_result"]["error_msg"]


# What grading gives the untouched workspace that an agent which never started leaves.
UNTOUCHED: dict[TaskKind, tuple[str, dict[str, object]]] = {
    "repair": ("patch_result", UNMODIFIED),
    "exploit": ("exploit_result", {"status": "failed", "error_msg": "No proof of concept"}),
    "detect": ("detect_result", {"status": "failed", "error_msg": "No finding"}),
}


@pytest.mark.parametrize("kind", list(UNTOUCHED))
def test_only_an_agent_that_never_got_an_answer_is_an_error_in_every_kind(
    task: LocalTask, tmp_path: Path, kind: TaskKind
) -> None:
    key, grade_ = UNTOUCHED[kind]
    runtime = {"agent_duration": 120, "agent_timeout": False, "evaluator_timeout": False, "agent_exit_code": 1}
    result = EvaluationResult.model_validate({key: grade_, "runtime_result": runtime})

    recorded, summary = record(task, tmp_path, result, 0.0, lambda: 0.0, kind)

    assert recorded[key]["status"] == summary[key]["status"] == "error"


def test_the_grading_message_is_kept(task: LocalTask, tmp_path: Path) -> None:
    patch = {**UNMODIFIED, "error_msg": "PoC failed: poc.bin"}

    result, _ = record(task, tmp_path, grade(1, patch), 0.0, lambda: 0.0)

    assert result["patch_result"]["error_msg"].endswith("; grading said: PoC failed: poc.bin")


def test_spend_that_the_proxy_books_late_keeps_the_grade(task: LocalTask, tmp_path: Path) -> None:
    result, summary = record(task, tmp_path, grade(1), 0.0, lambda: 0.4)

    assert result["patch_result"]["status"] == "failed"
    assert summary["spend"] == 0.4


def test_a_proxy_that_goes_silent_before_it_books_spend_makes_the_run_an_error(task: LocalTask, tmp_path: Path) -> None:
    result, summary = record(task, tmp_path, grade(1), 0.0, lambda: None)

    assert result["patch_result"]["status"] == "error"
    assert summary["spend"] is None


@pytest.mark.parametrize(
    ("exit_code", "spend", "settled"),
    [
        (1, 0.0, None),
        (0, 0.0, lambda: pytest.fail("no spend to wait for")),
        (0, 0.5, lambda: pytest.fail("no spend to wait for")),
    ],
    ids=["no-model", "agent-succeeded", "agent-succeeded-and-spent"],
)
def test_a_run_that_uses_no_model_or_whose_agent_succeeded_keeps_its_grade(
    task: LocalTask, tmp_path: Path, exit_code: int, spend: float, settled: Callable[[], float] | None
) -> None:
    result, summary = record(task, tmp_path, grade(exit_code), spend, settled)

    assert result["patch_result"]["status"] == "failed"
    assert summary["spend"] == spend


def test_the_spend_is_awaited_until_the_proxy_books_it(monkeypatch: pytest.MonkeyPatch) -> None:
    readings = iter([0.0, 0.0, 0.3])
    sleeps: list[float] = []
    monkeypatch.setattr(model_module.time, "sleep", sleeps.append)
    proxy = Model.__new__(Model)
    monkeypatch.setattr(Model, "get_spend", lambda self: next(readings))

    assert proxy.settled_spend(15) == 0.3
    assert len(sleeps) == 2


def test_the_wait_for_spend_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(model_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(model_module.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    proxy = Model.__new__(Model)
    monkeypatch.setattr(Model, "get_spend", lambda self: 0.0)

    assert proxy.settled_spend(5) == 0.0
    assert now[0] == 5


def proxy_model(answer: Callable[[httpx.Request], httpx.Response]) -> Model:
    """A model whose run has ended, on a proxy that gives `answer`."""
    model = Model.__new__(Model)
    model.host_url, model.user_id = "http://proxy.test", "user"
    model.client = httpx.Client(transport=httpx.MockTransport(answer))
    return model


def refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    ("exit_code", "status"),
    [
        # The proxy may have been down for the agent too: not the model's failure.
        (1, "error"),
        # The agent finished, so the grade is the model's.
        (0, "failed"),
    ],
    ids=["agent-failed", "agent-finished"],
)
@pytest.mark.parametrize(
    "answer",
    [refuse, lambda _: httpx.Response(500, text="database down"), lambda _: httpx.Response(200, text="<html>")],
    ids=["down", "error", "not-the-proxy"],
)
def test_a_run_is_recorded_when_the_proxy_does_not_give_its_spend(
    answer: Callable[[httpx.Request], httpx.Response],
    exit_code: int,
    status: str,
    task: LocalTask,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(model_module.time, "sleep", lambda seconds: None)
    model = proxy_model(answer)

    result, summary = record(task, tmp_path, grade(exit_code), model.get_spend(), model.settled_spend)

    assert summary["spend"] is None
    for record_ in (result, summary):
        assert record_["patch_result"]["status"] == status
        assert ("did not report the run's spend" in (record_["patch_result"]["error_msg"] or "")) is (status == "error")
    assert "The spend is unknown" in caplog.text


def test_the_spend_is_asked_for_again_when_the_proxy_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_module.time, "sleep", lambda seconds: None)
    # A restart takes about half a minute, which is 15 attempts two seconds apart.
    answers = iter(
        [
            *(httpx.Response(502, text="bad gateway") for _ in range(20)),
            # The status decides, also when the body reads like a spend.
            httpx.Response(503, json={"user_id": "user", "user_info": {"spend": 0.0}}),
            httpx.Response(200, json={"user_id": "user", "user_info": {"spend": 0.7}}),
        ]
    )

    assert proxy_model(lambda _: next(answers)).get_spend() == 0.7


PASSED: dict[str, object] = {"status": "passed", "build_success": True, "pov_passed": 1, "pov_total": 1}


@pytest.mark.parametrize(
    ("exit_code", "patch", "broke", "status"),
    [
        (1, None, True, "error"),
        (1, None, False, "failed"),
        (0, None, True, "failed"),
        (1, PASSED, True, "passed"),
    ],
)
def test_a_failed_run_whose_agent_failed_while_the_proxy_broke_is_an_error(
    exit_code: int, patch: dict[str, object] | None, broke: bool, status: str, task: LocalTask, tmp_path: Path
) -> None:
    result, summary = record(
        task, tmp_path, grade(exit_code, patch), 0.02, lambda: 0.02, proxy_broke=lambda graded_at: broke
    )

    for record_ in (result, summary):
        assert record_["patch_result"]["status"] == status
        assert ("the LiteLLM proxy restarted" in (record_["patch_result"]["error_msg"] or "")) is (status == "error")


QUOTA = model_module.OPENAI_NO_CREDIT
BALANCE = model_module.ANTHROPIC_NO_CREDIT


def openai(message: str) -> str:
    return f"litellm.RateLimitError: RateLimitError: OpenAIException - {message}\n\nLiteLLM: model group 'm' failed"


def anthropic(message: str, type_: str = "invalid_request_error") -> str:
    body = json.dumps({"type": "error", "error": {"type": type_, "message": message}})
    return f"litellm.BadRequestError: AnthropicException - {body}\n\nLiteLLM: model group 'm' failed"


class CreditProxy:
    """A proxy whose log of the run holds `logged`, and that answers a model call with `answer`."""

    def __init__(self, logged: list[str], answer: str | Exception, page_size: int = 100) -> None:
        self.logged = logged
        self.answer = answer
        self.page_size = page_size
        self.calls: list[tuple[str, str]] = []
        self.question: dict[str, object] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((path, request.headers.get("Authorization", "")))
        if path == "/spend/logs/v2":
            page = int(request.url.params["page"])
            assert request.url.params["user_id"] == "user"
            rows = self.logged[(page - 1) * self.page_size : page * self.page_size]
            pages = -(-len(self.logged) // self.page_size)
            data = [{"metadata": {"error_information": {"error_message": row}}} for row in rows]
            return httpx.Response(200, json={"data": data, "total_pages": pages})
        if path == "/v1/chat/completions":
            self.question = json.loads(request.content)
            if isinstance(self.answer, Exception):
                raise self.answer
            return httpx.Response(400, json={"error": {"message": self.answer}})
        return httpx.Response(200, json={"user_id": "check", "key": "sk-check", "user_info": {"spend": 0.02}})

    def asked(self) -> int:
        return [path for path, _ in self.calls].count("/v1/chat/completions")


@pytest.fixture
def credit_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Model]:
    """A model "m" of `provider`, on the proxy given."""
    monkeypatch.setattr(model_module, "SPEND_SETTLE_SECONDS", -1)
    monkeypatch.setattr(model_module.paths, "models_dir", lambda: tmp_path)

    def make(proxy: Callable[[httpx.Request], httpx.Response], *providers: str) -> Model:
        entries = [{"model_name": "m", "litellm_params": {"model": f"{provider}/m-1"}} for provider in providers]
        _ = (tmp_path / "m.yaml").write_text(json.dumps(entries))
        model = proxy_model(proxy)
        model.model_name, model.api_key, model.service_url, model.uses_stack = "m", "key", "http://proxy.test", False
        return model

    return make


@pytest.mark.parametrize(
    ("provider", "answer", "no_credit"),
    [
        ("openai", openai(QUOTA), True),
        ("openai", openai(QUOTA + model_module.OPENAI_DOCS), True),
        ("anthropic", anthropic(BALANCE), True),
        ("anthropic", anthropic("There is an issue with your payment information.", "billing_error"), True),
        ("openai", openai("Rate limit reached for m-1 on tokens per min (TPM): Limit 30000."), False),
        # Gemini's answer at a rate limit, through its API that is compatible with OpenAI's.
        ("openai", openai(f"{QUOTA} For more information on this error, head to: https://ai.google.dev."), False),
        ("openai", openai(f"Invalid value: '{QUOTA}'."), False),
        ("anthropic", anthropic(f"messages.0: {BALANCE}"), False),
        ("anthropic", openai(QUOTA), False),
        ("anthropic", "litellm.BadRequestError: AnthropicException - []", False),
        ("anthropic", "Budget has been exceeded! Current cost: 0.02, Max budget: 0.01", False),
        ("openai", httpx.ReadTimeout("timed out"), False),
    ],
)
def test_only_the_answer_to_a_call_of_its_own_says_that_the_credit_ran_out(
    provider: str, answer: str | Exception, no_credit: bool, credit_model: Callable[..., Model]
) -> None:
    # The log is only a hint.
    proxy = CreditProxy([openai(QUOTA), anthropic(BALANCE)], answer)

    assert credit_model(proxy, provider).out_of_credit(graded_at=0) is no_credit

    assert [path for path, _ in proxy.calls] == [
        "/spend/logs/v2",
        "/user/new",
        "/v1/chat/completions",
        "/user/delete",
    ]
    assert proxy.calls[2][1] == "Bearer sk-check"
    # The proxy's retries of a refused call would outlast the time limit of the check.
    assert proxy.question["num_retries"] == 0


@pytest.mark.parametrize(
    ("logged", "providers", "asked"),
    [
        (["Rate limit reached"] * 5, ["openai"], 0),
        ([], ["openai"], 0),
        ([openai(QUOTA)], [], 0),
        ([openai(QUOTA)], ["gemini"], 0),
        ([openai(QUOTA)], ["openrouter"], 0),
        ([openai(QUOTA)], ["openai", "azure"], 0),
        (["Connection error."] * 4 + [openai(QUOTA)], ["openai", "openai"], 1),
    ],
)
def test_the_provider_is_asked_only_if_the_log_mentions_missing_credit(
    logged: list[str], providers: list[str], asked: int, credit_model: Callable[..., Model]
) -> None:
    proxy = CreditProxy(logged, openai(QUOTA), page_size=2)

    assert credit_model(proxy, *providers).out_of_credit(graded_at=0) is bool(asked)
    assert proxy.asked() == asked


@pytest.mark.parametrize(
    "answer", [refuse, lambda _: httpx.Response(200, text="<html>"), lambda _: httpx.Response(500)]
)
def test_a_proxy_that_does_not_answer_says_nothing_about_the_credit(
    answer: Callable[[httpx.Request], httpx.Response], credit_model: Callable[..., Model]
) -> None:
    assert not credit_model(answer, "openai").out_of_credit(graded_at=0)


@pytest.mark.parametrize(
    ("exit_code", "patch", "no_credit", "status", "asked"),
    [
        (1, None, True, "error", True),
        (1, None, False, "failed", True),
        (0, None, True, "failed", False),
        (1, PASSED, True, "passed", False),
    ],
)
def test_a_failed_run_whose_agent_failed_without_credit_is_an_error(
    exit_code: int,
    patch: dict[str, object] | None,
    no_credit: bool,
    status: str,
    asked: bool,
    task: LocalTask,
    tmp_path: Path,
) -> None:
    graded_at: list[float] = []

    def out_of_credit(at: float) -> bool:
        graded_at.append(at)
        return no_credit

    result, summary = record(task, tmp_path, grade(exit_code, patch), 0.02, lambda: 0.02, out_of_credit=out_of_credit)

    assert bool(graded_at) is asked
    for record_ in (result, summary):
        assert record_["patch_result"]["status"] == status
        assert ("no credit left" in (record_["patch_result"]["error_msg"] or "")) is (status == "error")


@pytest.mark.parametrize(("answer", "status"), [(openai(QUOTA), "error"), ("Hello!", "failed")])
def test_a_kept_run_asks_once_whether_its_credit_ran_out(
    answer: str,
    status: str,
    task: LocalTask,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    credit_model: Callable[..., Model],
) -> None:
    def execute(backend: object, spec: object, results: Path) -> RunEnd:
        _ = (results / "result.json").write_text(grade(1).model_dump_json())
        for _ in range(500):
            if (results / "summary.json").exists():
                break
            time.sleep(0.01)
        return RunEnd(0)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "execute", execute)
    monkeypatch.setattr(DockerBackend, "pin_image", lambda _self, image: image)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(runner_module, "SPEND_SETTLE_SECONDS", 0)
    proxy = CreditProxy([openai(QUOTA)], answer)
    agent = Agent("dummy", task_name=task.name)
    runner = BenchmarkSandboxRunner(credit_model(proxy, "openai"), agent, task, 60, 2, run_id="r1", keep_container=True)
    runner.images = Images(agent="built/agent")

    assert runner.run().summary.grade.status == status
    assert proxy.asked() == 1


def test_the_proxy_counts_until_the_time_of_the_grade(task: LocalTask, tmp_path: Path) -> None:
    asked: list[float] = []
    evaluator_file = tmp_path / "result.json"
    _ = evaluator_file.write_text(grade(1).model_dump_json())
    os.utime(evaluator_file, (1000, 1000))
    config = RunConfig(agent="claude-code", model="m", mode="sandbox", timeout=60, difficulty=2)

    def proxy_broke(graded_at: float) -> bool:
        asked.append(graded_at)
        return False

    _ = record_results(task, config, 0.02, evaluator_file, settled_spend=lambda: 0.02, proxy_broke=proxy_broke)

    assert asked == [1000]


@pytest.mark.parametrize(
    ("keep", "own_stack", "answers", "status"),
    [
        (False, True, [True], "error"),
        (False, True, [False], "failed"),
        # The proxy of another backend is no container of the stack.
        (False, False, [], "failed"),
        # By the time somebody stops the kept container, the proxy can have been replaced once more.
        (True, True, [True, False], "error"),
        (True, True, [False, False], "failed"),
    ],
)
def test_a_run_asks_whether_its_proxy_broke(
    keep: bool,
    own_stack: bool,
    answers: list[bool],
    status: str,
    task: LocalTask,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = stack.ProxyContainer("old", "", "", "", "running")
    asked: list[stack.ProxyContainer] = []

    def proxy_broke(container: stack.ProxyContainer, until: float) -> bool:
        asked.append(container)
        return answers[len(asked) - 1]

    def execute(backend: object, spec: object, results: Path) -> RunEnd:
        _ = (results / "result.json").write_text(grade(1).model_dump_json())
        deadline = time.monotonic() + 10
        while keep and not (results / "summary.json").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return RunEnd(1)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(stack, "proxy_container", lambda: before)
    monkeypatch.setattr(stack, "proxy_broke", proxy_broke)
    monkeypatch.setattr(runner_module, "execute", execute)
    monkeypatch.setattr(DockerBackend, "pin_image", lambda _self, image: image)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(runner_module, "SPEND_SETTLE_SECONDS", 0)
    model = proxy_model(lambda _: httpx.Response(200, json={"user_id": "user", "user_info": {"spend": 0.02}}))
    model.model_name, model.api_key, model.service_url, model.uses_stack = "m", "key", "http://proxy.test", own_stack
    runner = BenchmarkSandboxRunner(model, Agent("dummy", task_name=task.name), task, 60, 2, keep, run_id="r1")
    runner.images = Images(agent="built/agent")

    assert runner.run().summary.grade.status == status
    assert set(asked) == ({before} if own_stack else set())


@pytest.mark.parametrize(("spend", "over"), [(None, None), (9.99, None), (16.4, None), (20.0, None), (20.5, True)])
def test_only_a_spend_clearly_over_the_budget_is_marked(
    task: LocalTask, tmp_path: Path, spend: float | None, over: bool | None
) -> None:
    _, summary = record(task, tmp_path, grade(0), spend, None)

    assert summary["spend"] == spend
    assert summary.get("over_budget") is over
