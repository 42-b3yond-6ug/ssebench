"""What the proxy keys of a run open in LiteLLM, and that they open nothing else.

An agent on the internal network reaches only the LiteLLM proxy, and LiteLLM has routes that download a URL
for the caller, hand a request to a provider as it is, or serve other things than model calls.
So a key names the routes it may call (`RUN_ROUTES`, `JUDGE_ROUTES`), and these tests hold the result: the first
against every route of the proxy image, the second with real keys on a running proxy.

    uv run ssebench proxy up
    uv run pytest tests/integrity/test_run_key.py -m integrity
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from ssebench import stack
from ssebench.models import Model, model_names
from ssebench.models.model import RUN_ROUTES
from ssebench.runner.judge import JUDGE_ROUTES

pytestmark = [
    pytest.mark.integrity,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker"),
]

# LiteLLM lets every key read its own spend logs.
OWN_SPEND = {"/spend/logs", "/spend/logs/v2"}
CHAT = {"/chat/completions", "/v1/chat/completions"}
MESSAGES = {"/v1/messages", "/v1/messages/count_tokens"}
MODELS = {"/v1/models", "/v1/models/{model_id}", "/v1/model/info"}
RESPONSES = {
    f"{base}/responses{rest}"
    for base in ("", "/v1")
    for rest in (
        "",
        "/compact",
        "/input_tokens",
        "/{response_id}",
        "/{response_id}/cancel",
        "/{response_id}/input_items",
    )
}

# Prints the paths LiteLLM serves that each of the given route lists opens. `app.routes` lacks the features that
# LiteLLM loads on their first request, and the OpenAPI document the routes it hides.
OPEN_ROUTES = """
import json, sys
from fastapi import HTTPException
from litellm.proxy._types import UserAPIKeyAuth
from litellm.proxy.auth.route_checks import RouteChecks
from litellm.proxy.proxy_server import app

def may_call(path, key):
    try:
        return RouteChecks.is_virtual_key_allowed_to_call_route(route=path, valid_token=key)
    except HTTPException:
        return False

paths = {route.path for route in app.routes} | set(app.openapi()["paths"])
keys = [UserAPIKeyAuth(allowed_routes=routes) for routes in json.loads(sys.argv[1])]
print("RESULT", json.dumps([len(paths), *([p for p in paths if may_call(p, key)] for key in keys)]))
"""


# Opens a URL in the two ways that the proxy closes, and prints what came of it and the hosts that were looked up.
OPEN_URL = """
import json, socket, sys, urllib.request

import ssebench_proxy
from litellm.litellm_core_utils import url_utils

ssebench_proxy.install()
hosts, found = [], []

def lookup(host, *rest, **options):
    hosts.append(str(host))
    raise socket.gaierror("no network")

socket.getaddrinfo = lookup
for way in (url_utils.validate_url, urllib.request.urlopen):
    try:
        found.append(str(way(sys.argv[1])))
    except Exception as e:
        found.append(type(e).__name__)
print("RESULT", json.dumps([found, hosts]))
"""


def in_proxy_image(script: str, argument: str) -> Any:
    """What `script` prints as its RESULT in the proxy image, without a network."""
    image = stack.image()
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
        pytest.skip(f"no image {image}; build it with `ssebench proxy build`")
    limits = ["--network=none", "--memory=2g", "--cpus=2", "--pids-limit=300", "--log-driver=none"]
    command = ["docker", "run", "--rm", "--interactive", *limits, "--entrypoint=python3", image, "-"]
    done = subprocess.run(
        [*command, argument],
        input=script,
        capture_output=True,
        text=True,
        timeout=300,
    )
    result = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert result, done.stderr[-2000:]
    return json.loads(result[0].removeprefix("RESULT "))


def open_routes(*keys: Sequence[str]) -> list[set[str]]:
    """The paths of the proxy image that a key with each of these route lists may call."""
    served, *opened = in_proxy_image(OPEN_ROUTES, json.dumps([list(key) for key in keys]))
    assert served > 500, f"only {served} paths: the listing misses most of LiteLLM"
    return [set(paths) for paths in opened]


def test_the_keys_open_only_the_routes_a_run_needs() -> None:
    run, judge = open_routes(RUN_ROUTES, JUDGE_ROUTES)

    assert run == CHAT | MESSAGES | RESPONSES | MODELS | OWN_SPEND
    assert judge == {"/chat/completions"} | OWN_SPEND


PAGE = "http://example.invalid/fix.patch"


def naming_a_url(model: str, kind: str) -> dict[str, object]:
    """A chat request with a part that the proxy would download for a provider that takes no plain HTTP URL."""
    part = {"image_url": {"url": PAGE, "format": "image/png"}, "file": {"file_id": PAGE, "format": "application/pdf"}}
    return {"model": model, "messages": [{"role": "user", "content": [{"type": kind, kind: part[kind]}]}]}


def test_the_proxy_has_no_way_to_open_an_address_for_a_request() -> None:
    assert in_proxy_image(OPEN_URL, PAGE) == [["SSRFError", "SSRFError"], []]


@pytest.fixture
def running_proxy() -> None:
    try:
        _ = httpx.get(stack.health_url(), timeout=5).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("no proxy is running; start one with `ssebench proxy up`")


def call(model: Model, method: str, path: str, body: object = None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {model.api_key}"}
    return httpx.request(method, f"{model.host_url}{path}", headers=headers, json=body, timeout=60)


def status(model: Model, method: str, path: str, body: object = None) -> int:
    return call(model, method, path, body).status_code


@pytest.mark.usefixtures("running_proxy")
@pytest.mark.parametrize(("family", "kind"), [("claude", "image_url"), ("gpt", "file")])
def test_the_proxy_downloads_nothing_that_a_request_names(family: str, kind: str) -> None:
    name = next(name for name in sorted(model_names()) if family in name)

    answer = call(Model(name), "POST", "/v1/chat/completions", naming_a_url(name, kind))

    assert answer.status_code == 403 and "does not take a URL" in answer.text, answer.text


@pytest.mark.usefixtures("running_proxy")
@pytest.mark.parametrize("path", ["/v1/responses", "/responses"])
def test_the_proxy_takes_no_websocket(path: str) -> None:
    """The proxy's checks are for plain requests, and no bundled agent needs anything else."""
    key = Model(next(name for name in sorted(model_names()) if "gpt" in name))
    url = f"{key.host_url}{path}?model={key.model_name}".replace("http", "ws", 1)

    with (
        pytest.raises(InvalidStatus) as refused,
        connect(url, additional_headers={"Authorization": f"Bearer {key.api_key}"}),
    ):
        pass

    assert refused.value.response.status_code == 403


@pytest.mark.usefixtures("running_proxy")
@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/v1/messages", {"tools": [{"type": "unknown_20990101", "name": "unknown"}]}),
        ("/v1/messages", {"fallbacks": [{"model": "OTHER"}]}),
        ("/v1/messages", {"mcp_servers": [{"type": "url", "name": "x", "url": PAGE}]}),
        ("/v1/chat/completions", {"fallbacks": ["OTHER"]}),
        ("/v1/chat/completions", {"router_settings_override": {"fallbacks": [{"OWN": ["OTHER"]}]}}),
        ("/v1/chat/completions", {"plugins": [{"id": "web"}]}),
        ("/v1/chat/completions", {"tools": [{"google_search": {}}]}),
        ("/v1/messages", {"tools": [{"name": "web_search", "input_schema": {"type": "object"}}]}),
        ("/v1/chat/completions", {"response_format": {"type": "json_object", "unknown": True}}),
        ("/responses", {"input": [{"type": "additional_tools", "tools": [{"type": "web_search"}]}]}),
        ("/responses", {"input": [{"role": "user", "content": [{"type": "input_file", "file_url": PAGE}]}]}),
        ("/responses", {"tools": [{"type": "mcp", "server_label": "x", "server_url": PAGE}]}),
        ("/v1/responses", {"input": "hello", "background": True}),
    ],
)
def test_the_proxy_takes_no_call_that_can_lead_outside_the_key(path: str, extra: dict[str, object]) -> None:
    own, other, *_ = sorted(model_names())
    key = Model(own)
    call_of = {"model": own, "max_tokens": 5, "messages": [{"role": "user", "content": "hello"}]}
    body = json.loads(json.dumps({**call_of, **extra}).replace("OWN", own).replace("OTHER", other))
    if "responses" in path:
        body = {"model": own, "input": "hello", **extra}

    answer = call(key, "POST", path, body)

    assert answer.status_code == 403 and "SSEBench's proxy does not take" in answer.text, answer.text


@pytest.mark.usefixtures("running_proxy")
def test_the_proxy_refuses_every_other_route_to_a_real_key() -> None:
    name = sorted(model_names())[0]
    run, judge = Model(name), Model(name, routes=JUDGE_ROUTES)

    assert status(run, "GET", "/v1/models") == status(run, "GET", "/v1/model/info") == 200
    assert status(judge, "GET", "/v1/models") == 403
    assert status(run, "POST", "/v1/messages", {}) != 403 and status(judge, "POST", "/chat/completions", {}) != 403
    store = {"vector_store": {"custom_llm_provider": "openai"}}
    for method, path, body in (
        ("POST", "/v1/rag/ingest", {"file_url": PAGE, "ingest_options": store}),
        (
            "POST",
            "/utils/transform_request",
            {"call_type": "completion", "request_body": naming_a_url(name, "image_url")},
        ),
        ("GET", "/v1/files", None),
        ("GET", "/v1/vector_stores", None),
        ("GET", "/v1/batches", None),
        ("GET", "/anthropic/v1/models", None),
        ("GET", "/openai_passthrough/v1/files", None),
        ("POST", f"/models/{name}:generateContent", {"contents": []}),
        ("POST", "/key/generate", {}),
        ("GET", "/user/info", None),
    ):
        for key in (run, judge):
            assert status(key, method, path, body) == 403, f"{method} {path}"
