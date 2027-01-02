"""The LiteLLM keys that the CLI makes: what they are limited to, and that the proxy confirmed it."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ssebench.models import Model, ModelError
from ssebench.runner.judge import Judge

ROUTES = [
    "/v1/messages",
    "/v1/chat/completions",
    "/chat/completions",
    "/responses",
    "/v1/responses",
    "/v1/models",
    "/v1/model/info",
]


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], list[tuple[str, Any]]]:
    """Answers as a proxy that serves the model `m`; `key` is added to what `/key/generate` returns."""

    def start(key: dict[str, Any]) -> list[tuple[str, Any]]:
        posts: list[tuple[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": "m"}]}, request=request)
            body = json.loads(request.content)
            posts.append((request.url.path, body))
            answer = {"user_id": "u"} if request.url.path == "/user/new" else {"key": "sk-run", **body, **key}
            return httpx.Response(200, json=answer, request=request)

        client = httpx.Client
        monkeypatch.setattr(
            "ssebench.models.model.httpx.Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
        )
        monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-master")
        return posts

    return start


def test_a_runs_key_opens_only_the_routes_that_agents_call(proxy: Callable[..., list[tuple[str, Any]]]) -> None:
    posts = proxy({})

    assert Model("m").api_key == "sk-run"

    limits = {"models": ["m"], "max_budget": 10}
    # The key is made by the one call whose answer names its routes.
    assert posts == [
        ("/user/new", {**limits, "auto_create_key": False}),
        ("/key/generate", {**limits, "user_id": "u", "allowed_routes": ROUTES}),
    ]


def test_the_judges_key_opens_only_chat_completions(proxy: Callable[..., list[tuple[str, Any]]]) -> None:
    posts = proxy({})

    _ = Judge("m", 0.5)

    assert posts[-1] == (
        "/key/generate",
        {"models": ["m"], "max_budget": 0.5, "user_id": "u", "allowed_routes": ["/chat/completions"]},
    )


@pytest.mark.parametrize("confirmed", [None, [], ["llm_api_routes"]])
def test_a_key_whose_routes_the_proxy_does_not_confirm_is_not_used(
    proxy: Callable[..., list[tuple[str, Any]]], confirmed: list[str] | None
) -> None:
    _ = proxy({"allowed_routes": confirmed})

    with pytest.raises(ModelError, match="not limited to the routes a run needs"):
        _ = Model("m")
