"""Which cluster and namespace the Kubernetes client takes from a kubeconfig."""

import json
from pathlib import Path

import pytest

from ssebench.backends.kubernetes.api import KubeClient, KubeError


@pytest.fixture(autouse=True)
def kubeconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    return path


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


@pytest.mark.parametrize("current", [None, "", "gone"])
def test_a_named_context_needs_no_valid_current_context(current: str | None, kubeconfig: Path) -> None:
    config = json.loads(kubeconfig.read_text())
    del config["current-context"]
    if current is not None:
        config["current-context"] = current
    _ = kubeconfig.write_text(json.dumps(config))

    assert KubeClient(context="b").namespace == "runs-of-b"


def test_a_named_context_that_does_not_exist_is_an_error_inside_a_pod_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kubernetes.config.load_incluster_config", lambda: None)

    with pytest.raises(KubeError, match="Cannot use the Kubernetes context typo: .*typo"):
        _ = KubeClient(context="typo")


def test_without_a_kubeconfig_the_pod_s_own_cluster_is_used(kubeconfig: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kubeconfig.unlink()
    monkeypatch.setattr("kubernetes.config.load_incluster_config", lambda: None)
    monkeypatch.setattr(KubeClient, "_pod_namespace", staticmethod(lambda: "of-the-pod"))

    assert KubeClient().namespace == "of-the-pod"
