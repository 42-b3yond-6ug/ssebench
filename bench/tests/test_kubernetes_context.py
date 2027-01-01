"""Which cluster and namespace the Kubernetes client takes from a kubeconfig."""

import json
from pathlib import Path

import pytest

from ssebench.backends.kubernetes.api import KubeClient


@pytest.fixture(autouse=True)
def kubeconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A kubeconfig whose current context is `a`, for clusters that do not exist."""
    namespaces = {"a": {"namespace": "runs-of-a"}, "b": {"namespace": "runs-of-b"}, "bare": {}}
    path = tmp_path / "kubeconfig"
    _ = path.write_text(
        json.dumps(
            {
                "current-context": "a",
                "contexts": [{"name": n, "context": {"cluster": n, "user": "u", **ns}} for n, ns in namespaces.items()],
                "clusters": [{"name": n, "cluster": {"server": f"https://{n}.invalid"}} for n in namespaces],
                "users": [{"name": "u", "user": {}}],
            }
        )
    )
    # The package reads KUBECONFIG only when it is first imported.
    monkeypatch.setattr("kubernetes.config.kube_config.KUBE_CONFIG_DEFAULT_LOCATION", str(path))


@pytest.mark.parametrize(
    ("context", "namespace", "expected"),
    [
        (None, "", "runs-of-a"),
        ("b", "", "runs-of-b"),
        ("bare", "", "default"),
        ("b", "given", "given"),
    ],
)
def test_the_namespace_is_the_one_of_the_context_in_use(context: str | None, namespace: str, expected: str) -> None:
    assert KubeClient(namespace, context).namespace == expected
