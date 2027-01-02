"""The network of a run: `ssebench.run_networks`, with a stand-in for Docker that keeps networks and containers."""

import fcntl
import json
import subprocess
from collections.abc import Callable
from ipaddress import IPv4Network
from pathlib import Path
from typing import Any

import pytest

from ssebench import run_networks, stack
from ssebench.backends.base import BackendError, Mount, NetworkPolicy, RunSpec

PROXY = "proxy-container"


@pytest.fixture(autouse=True)
def run_network_commands() -> None:
    """Replaces the fixture of the other tests: these run the commands, on `FakeDocker`."""


class FakeDocker:
    def __init__(self) -> None:
        self.networks: dict[str, dict[str, Any]] = {}
        self.blocks: list[str] = [f"172.{i}.0.0/24" for i in range(20, 24)]
        """What Docker has left for networks whose addresses it chooses."""
        self.containers: dict[str, tuple[str, set[str]]] = {PROXY: ("litellm", {"ssebench_agents", "ssebench_default"})}
        """Each container's Compose service and networks."""
        self.before_create: Callable[[list[str]], None] = lambda command: None
        self.before_connect: Callable[[str], None] = lambda network: None

    def add(self, name: str, subnet: str, labels: dict[str, str]) -> None:
        self.networks[name] = {"Name": name, "Labels": labels, "IPAM": {"Config": [{"Subnet": subnet}]}}

    def subnet(self, name: str) -> IPv4Network:
        return IPv4Network(self.networks[name]["IPAM"]["Config"][0]["Subnet"])

    def __call__(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command[0] == "docker"
        error, out = "", ""
        match command[1:]:
            case ["network", "create", *options, name]:
                error = self._create(options, name)
            case ["network", "ls", "--quiet", *filters]:
                wanted = [f.removeprefix("label=") for f in filters[1::2]]
                out = "\n".join(n for n, entry in self.networks.items() if self._has(entry, wanted))
            case ["network", "inspect", *names]:
                out = json.dumps([self.networks[n] for n in names])
            case ["network", "connect", "--alias", "litellm", name, container]:
                self.before_connect(name)
                error = self._connect(name, container)
            case ["network", "disconnect", "--force", name, container]:
                self.containers[container][1].discard(name)
            case ["network", "rm", name]:
                assert not any(name in joined for _, joined in self.containers.values()), f"{name} is in use"
                del self.networks[name]
            case ["ps", "--all", "--no-trunc", "--format", _]:
                out = "\n".join(f"{c}\t{s}\t{','.join(sorted(n))}" for c, (s, n) in self.containers.items())
            case _:
                raise AssertionError(command)
        return subprocess.CompletedProcess(command, 1 if error else 0, out, error)

    def _create(self, options: list[str], name: str) -> str:
        self.before_create(options)
        pairs = list(zip(options, options[1:], strict=False))
        labels = dict(value.split("=", 1) for option, value in pairs if option == "--label")
        subnet = next((value for option, value in pairs if option == "--subnet"), "")
        if not subnet:
            if not self.blocks:
                return "all predefined address pools have been fully subnetted"
            subnet = self.blocks.pop(0)
        elif any(IPv4Network(subnet).overlaps(self.subnet(n)) for n in self.networks):
            return "invalid pool request: Pool overlaps with other one on this address space"
        self.add(name, subnet, labels)
        self.networks[name]["internal"] = "--internal" in options
        return ""

    def _connect(self, name: str, container: str) -> str:
        if name not in self.networks:
            return f"Error response from daemon: network {name} not found"
        if container not in self.containers:
            return f"Error response from daemon: No such container: {container}"
        joined = self.containers[container][1]
        if name in joined:
            return f"endpoint already exists in network {name}"
        joined.add(name)
        return ""

    @staticmethod
    def _has(entry: dict[str, Any], wanted: list[str]) -> bool:
        labels = entry["Labels"]
        return all(w in labels or w in {f"{k}={v}" for k, v in labels.items()} for w in wanted)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "ssebench")
    monkeypatch.setattr(
        stack, "service_container", lambda service: (PROXY, "running") if PROXY in fake.containers else None
    )
    return fake


def create(run: str, egress: str = "restricted") -> str:
    network = f"ssebench_run_{run}"
    run_networks.create(network, egress)
    return network


def test_each_run_shares_a_network_with_the_proxy_alone(docker: FakeDocker) -> None:
    made = [create(run) for run in ("r1", "r2")]

    assert made == run_networks.names()
    assert all(docker.networks[network]["internal"] for network in made)
    assert set(made) < docker.containers[PROXY][1]
    assert not docker.subnet(made[0]).overlaps(docker.subnet(made[1]))


def test_runs_that_start_together_choose_addresses_one_at_a_time(
    docker: FakeDocker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # At the same moment, each would make an address block of its own, and Docker has few.
    monkeypatch.setattr(stack.tempfile, "tempdir", str(tmp_path))
    refused: list[bool] = []

    def another_run(_: list[str]) -> None:
        with next(tmp_path.glob("*.lock")).open() as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                refused.append(True)
            else:
                refused.append(False)

    docker.before_create = another_run
    _ = create("r1")

    assert refused and all(refused)


def test_only_open_egress_reaches_the_internet(docker: FakeDocker) -> None:
    assert docker.networks[create("r1", "open")]["internal"] is False
    with pytest.raises(ValueError, match="egress"):
        _ = create("r2", "anything")


def test_the_name_is_the_runs_own_and_shows_nothing_of_it() -> None:
    def name(run_id: str, results: str) -> str:
        mount = Mount(source=results, target="/results")
        return run_networks.name(
            RunSpec(
                run_id=run_id,
                mode="sandbox",
                task_name="jq-3196",
                image="agent",
                env={},
                results=mount,
                archive=mount,
                network=NetworkPolicy(),
                labels={},
                timeout=60,
            )
        )

    # An ID given with `--run-id` can serve for several tasks.
    names = {name("jq-3196", "/results/a"), name("jq-3196", "/results/b"), name("r2", "/results/a")}
    assert len(names) == 3 and not any("3196" in network or "results" in network for network in names)
    # Otherwise the proxy would reach the providers through a run's network.
    assert all(network > stack.network() for network in names)


def test_runs_share_the_addresses_that_docker_gives_one_network(docker: FakeDocker) -> None:
    for i in range(17):
        _ = create(f"r{i}")

    subnets = [docker.subnet(network) for network in run_networks.names()]
    assert {subnet.prefixlen for subnet in subnets} == {28} and len(set(subnets)) == 17
    assert len(docker.blocks) == 2


def test_addresses_that_another_command_takes_first_are_not_used(docker: FakeDocker) -> None:
    raced = False

    def race(options: list[str]) -> None:
        nonlocal raced
        if "--subnet" in options and not raced:
            raced = True
            docker.add("other_run_x", options[options.index("--subnet") + 1], {})

    docker.before_create = race
    network = create("r1")
    assert not docker.subnet(network).overlaps(docker.subnet("other_run_x"))


def test_a_docker_without_addresses_left_says_what_to_do(docker: FakeDocker) -> None:
    docker.blocks.clear()
    with pytest.raises(BackendError, match="default-address-pools"):
        _ = create("r1")


def test_a_run_without_a_proxy_has_a_network_too(docker: FakeDocker) -> None:
    del docker.containers[PROXY]
    assert create("r1") in docker.networks


def test_a_replaced_proxy_joins_the_runs_again(docker: FakeDocker) -> None:
    networks = {create(run) for run in ("r1", "r2")}
    docker.containers[PROXY][1].difference_update(networks)

    stack.join_run_networks()
    stack.join_run_networks()
    assert networks < docker.containers[PROXY][1]


def test_a_run_that_ends_while_the_proxy_joins_the_others_is_no_error(docker: FakeDocker) -> None:
    ended, running = create("r1"), create("r2")
    docker.containers[PROXY][1].difference_update({ended, running})
    docker.before_connect = lambda _: run_networks.remove([ended])

    stack.join_run_networks()
    assert run_networks.names() == [running] and running in docker.containers[PROXY][1]


def test_a_proxy_that_cannot_join_a_running_run_is_an_error(docker: FakeDocker) -> None:
    _ = create("r1")
    docker.before_connect = lambda _: docker.containers.clear()
    with pytest.raises(BackendError, match="could not join"):
        stack.join_run_networks()


@pytest.mark.parametrize("age", [0, run_networks.UNUSED_SECONDS + 1])
def test_a_network_goes_with_its_run(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, age: int) -> None:
    kept, gone, other = (create(run) for run in ("kept", "gone", "other"))
    docker.containers["stopped"] = ("", {kept})
    now = run_networks.time.time()
    monkeypatch.setattr(run_networks.time, "time", lambda: now + age)

    run_networks.remove([kept, gone])
    assert run_networks.names() == sorted([kept, other]) and gone not in docker.containers[PROXY][1]

    new = create("new")
    assert run_networks.names() == sorted([kept, new, *([] if age else [other])])


def test_another_projects_networks_are_left_alone(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch) -> None:
    network = create("r1")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "mine")

    run_networks.remove_unused(older_than=-1)
    assert network in docker.networks and run_networks.names() == []
