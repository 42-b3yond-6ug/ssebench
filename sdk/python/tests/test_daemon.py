"""Unit tests for the SDK and daemon version check."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from sse import daemon
from sse.error import SDKError, UngradablePatch


@pytest.mark.parametrize(
    ("sdk_version", "daemon_version"),
    [
        ("1.0.0", "1.0.0"),
        ("1.0.0.dev0", "1.0.0-dev"),
        ("1.0.0a2", "1.0.0-alpha.2"),
        ("1.0.0rc1", "1.0.0-rc.1"),
    ],
)
def test_same_release_in_both_spellings(sdk_version, daemon_version):
    assert daemon.same_version(sdk_version, daemon_version)


@pytest.mark.parametrize("daemon_version", ["1.0.0-rc.1", "1.0.1", "dev"])
def test_different_or_unparsable_versions(daemon_version):
    assert not daemon.same_version("1.0.0", daemon_version)


class FakeResponse:
    def __init__(self, version):
        self.version = version

    def json(self):
        return {"version": self.version}


class FakeSession:
    def __init__(self, version):
        self.version = version

    def get(self, url, headers=None):
        return FakeResponse(self.version)


def connect(monkeypatch, daemon_version):
    monkeypatch.setattr(daemon, "__version__", "1.0.0rc1")
    monkeypatch.setenv("SSE_AGENT_DOCKER", "daemon:4263")
    monkeypatch.delenv("SSE_DAEMON_SOCKET", raising=False)
    monkeypatch.setattr(daemon.requests, "Session", lambda: FakeSession(daemon_version))
    return daemon.Daemon()


def test_no_warning_when_versions_match(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=daemon.__name__):
        connect(monkeypatch, "1.0.0-rc.1")
    assert caplog.records == []


def test_warns_on_mismatch(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=daemon.__name__):
        connect(monkeypatch, "1.0.0-rc.2")
    assert "does not match daemon version" in caplog.text


@pytest.mark.parametrize("call", ["prepare_grading", "save_patch"])
@pytest.mark.parametrize(("status", "ungradable"), [(422, True), (500, False)])
def test_only_what_the_agent_left_is_ungradable(monkeypatch, status, ungradable, call):
    client = connect(monkeypatch, "1.0.0-rc.1")
    answer = SimpleNamespace(
        ok=False, status_code=status, json=lambda: {"error": "git took too long"}
    )
    monkeypatch.setattr(client.conn, "post", lambda *_, **__: answer, raising=False)
    with pytest.raises(SDKError, match="git took too long") as raised:
        getattr(client, call)()
    assert isinstance(raised.value, UngradablePatch) is ungradable
