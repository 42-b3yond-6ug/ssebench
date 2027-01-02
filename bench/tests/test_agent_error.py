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
from ssebench.models import Model
from ssebench.models import model as model_module
from ssebench.runner import runner as runner_module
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


QUOTA = "You exceeded your current quota, please check your plan and billing details."
BALANCE = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing."


def logged(provider: str | None, code: str | None, message: str, api_base: str = "") -> dict[str, object]:
    """A failed call as the proxy's log has it; the messages are LiteLLM's."""
    error = {"error_code": code, "error_class": "RateLimitError", "error_message": message}
    return {
        "custom_llm_provider": provider,
        "api_base": api_base,
        "metadata": {"status": "failure", "error_information": error},
    }


def anthropic(message: str, code: str = "400") -> dict[str, object]:
    body = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": message}})
    return logged(
        "anthropic", code, f"litellm.BadRequestError: AnthropicException - {body}\n\nLiteLLM: model group 'm'"
    )


def openai(message: str, code: str = "429") -> dict[str, object]:
    return logged("openai", code, f"litellm.RateLimitError: RateLimitError: OpenAIException - {message}\n\nLiteLLM: m")


SUCCESS: dict[str, object] = {"custom_llm_provider": "openai", "metadata": {"status": "success"}}


@pytest.mark.parametrize(
    ("call", "no_credit"),
    [
        (openai(QUOTA), True),
        (openai("Your credit balance is exhausted."), True),
        (anthropic(BALANCE), True),
        (logged("anthropic", "400", "litellm.BadRequestError: AnthropicException - b'" + json.dumps({"error": {"message": BALANCE}}) + "'"), True),
        (anthropic("There is an issue with your payment information.", "402"), True),
        (logged("gemini", "402", "litellm.PaymentRequiredError: GeminiException - {}"), True),
        (SUCCESS, False),
        (openai("Rate limit reached for gpt-5.2 on tokens per min (TPM): Limit 30000."), False),
        # Gemini says this at a rate limit.
        (logged("gemini", "429", f"litellm.RateLimitError: GeminiException - {QUOTA}"), False),
        # The run's own budget, which the proxy refuses.
        (logged(None, "429", "Budget has been exceeded! Current cost: 1.2, Max budget: 1.0"), False),
        (logged("", "429", f"Budget has been exceeded! {QUOTA}"), False),
        # An agent can ask for more than the balance covers.
        (logged("openrouter", "402", "litellm.APIError: OpenrouterException - This request requires more credits"), False),
        (logged("openai", "402", "litellm.APIError: OpenAIException - more credits", "https://openrouter.ai/api/v1"), False),
        # An agent can have the provider quote it.
        (openai(f"Invalid value: {QUOTA}", "400"), False),
        (anthropic(f"messages.0.role: {BALANCE}"), False),
        (anthropic(f'", "message": "{BALANCE}'), False),
        (logged("anthropic", "400", "litellm.BadRequestError: AnthropicException - b'" + json.dumps({"error": {"message": f'", "message": "{BALANCE}'}}).replace("\\", "\\\\") + "'"), False),
        (logged("anthropic", "400", "litellm.BadRequestError: AnthropicException - [1]"), False),
    ],
)  # fmt: skip
def test_only_the_providers_own_answer_says_that_the_credit_ran_out(call: dict[str, object], no_credit: bool) -> None:
    asked: list[httpx.QueryParams] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params)
        return httpx.Response(200, json={"data": [call], "total": 7})

    assert proxy_model(answer).out_of_credit(graded_at=0) is no_credit
    assert (asked[0]["user_id"], asked[0]["sort_by"], asked[0]["sort_order"]) == ("user", "startTime", "desc")


@pytest.mark.parametrize(
    ("latest_first", "no_credit"),
    [
        ([openai("Connection error.", "500"), openai(QUOTA), SUCCESS], True),
        ([SUCCESS, openai(QUOTA)], False),
        ([openai("Connection error.", "500"), SUCCESS, openai(QUOTA)], False),
        ([], False),
    ],
)
def test_credit_that_came_back_does_not_count(latest_first: list[dict[str, object]], no_credit: bool) -> None:
    model = proxy_model(lambda _: httpx.Response(200, json={"data": latest_first}))
    assert model.out_of_credit(graded_at=0) is no_credit


def test_the_last_call_is_awaited_until_the_proxy_logs_it(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(model_module.time, "time", lambda: now[0])
    monkeypatch.setattr(model_module.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def answer(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [openai(QUOTA) if now[0] >= 1005 else SUCCESS]})

    assert proxy_model(answer).out_of_credit(graded_at=1000)
    assert now[0] == 1005
    assert not proxy_model(lambda _: httpx.Response(200, json={"data": []})).out_of_credit(graded_at=1000)
    assert now[0] == pytest.approx(1000 + model_module.SPEND_SETTLE_SECONDS, abs=2)


@pytest.mark.parametrize(
    "answer", [refuse, lambda _: httpx.Response(200, text="<html>")], ids=["down", "not-the-proxy"]
)
def test_a_proxy_that_does_not_answer_says_nothing_about_the_credit(
    answer: Callable[[httpx.Request], httpx.Response],
) -> None:
    assert not proxy_model(answer).out_of_credit(graded_at=0)


@pytest.mark.parametrize(
    ("exit_code", "patch", "no_credit", "status"),
    [(1, None, True, "error"), (1, None, False, "failed"), (0, None, True, "failed"), (1, PASSED, True, "passed")],
)
def test_a_failed_run_whose_agent_failed_without_credit_is_an_error(
    exit_code: int, patch: dict[str, object] | None, no_credit: bool, status: str, task: LocalTask, tmp_path: Path
) -> None:
    result, summary = record(
        task, tmp_path, grade(exit_code, patch), 0.02, lambda: 0.02, out_of_credit=lambda graded_at: no_credit
    )

    for record_ in (result, summary):
        assert record_["patch_result"]["status"] == status
        assert ("no credit left" in (record_["patch_result"]["error_msg"] or "")) is (status == "error")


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

    def execute(backend: object, spec: object, results: Path) -> int:
        _ = (results / "result.json").write_text(grade(1).model_dump_json())
        deadline = time.monotonic() + 10
        while keep and not (results / "summary.json").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return 1

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(stack, "proxy_container", lambda: before)
    monkeypatch.setattr(stack, "proxy_broke", proxy_broke)
    monkeypatch.setattr(runner_module, "execute", execute)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(runner_module, "SPEND_SETTLE_SECONDS", 0)
    model = proxy_model(lambda _: httpx.Response(200, json={"user_id": "user", "user_info": {"spend": 0.02}}))
    model.model_name, model.api_key, model.service_url, model.uses_stack = "m", "key", "http://proxy.test", own_stack
    runner = BenchmarkSandboxRunner(model, Agent("dummy", task_name=task.name), task, 60, 2, keep, run_id="r1")
    runner.images = Images(agent="built/agent")

    assert runner.run().summary.grade.status == status
    assert set(asked) == ({before} if own_stack else set())


@pytest.mark.parametrize(("last_call", "status"), [(openai(QUOTA), "error"), (SUCCESS, "failed")])
def test_a_run_asks_whether_its_credit_ran_out(
    last_call: dict[str, object], status: str, task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def execute(backend: object, spec: object, results: Path) -> int:
        _ = (results / "result.json").write_text(grade(1).model_dump_json())
        return 1

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/spend/logs/v2":
            return httpx.Response(200, json={"data": [last_call]})
        return httpx.Response(200, json={"user_id": "user", "user_info": {"spend": 0.02}})

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "execute", execute)
    monkeypatch.setattr(model_module, "SPEND_SETTLE_SECONDS", -1)
    model = proxy_model(answer)
    model.model_name, model.api_key, model.service_url, model.uses_stack = "m", "key", "http://proxy.test", False
    runner = BenchmarkSandboxRunner(model, Agent("dummy", task_name=task.name), task, 60, 2, run_id="r1")
    runner.images = Images(agent="built/agent")

    assert runner.run().summary.grade.status == status
