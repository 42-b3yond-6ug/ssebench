"""The Docker network of each run.

Every run has a network of its own, and the LiteLLM proxy is on all of them as `litellm`. Runs that shared one
could reach each other's daemon (port 4263), OpenCode server (port 4096) and whatever else listens in a container.

A network goes with its run, or with its container when that is kept. `create` also removes those that an
interrupted command left behind.
"""

import hashlib
import json
import random
import secrets
import subprocess
import time
from collections.abc import Collection
from dataclasses import dataclass
from ipaddress import IPv4Network, ip_network

from ssebench import settings, stack
from ssebench.backends.base import BackendError, RunSpec

PROJECT_LABEL = "ssebench.run-network"
"""On the network of a run: the Compose project whose proxy is on it."""
CREATED_LABEL = "ssebench.created"
BLOCK_LABEL = "ssebench.address-block"
SERVICE_LABEL = "com.docker.compose.service"

PREFIX_LENGTH = 28
"""Room for the gateway, the proxy and the one or two containers of a run."""
ATTEMPTS = 20
UNUSED_SECONDS = 600
"""The age at which a network without a run's container was left behind. A new one has none yet."""


@dataclass(frozen=True)
class RunNetwork:
    name: str
    labels: dict[str, str]
    subnets: tuple[str, ...]


def _docker(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *command], capture_output=True, text=True)


def _listing(*command: str) -> list[str]:
    result = _docker(*command)
    if result.returncode != 0:
        raise BackendError(f"`docker {' '.join(command[:2])}` failed: {result.stderr.strip()}")
    return result.stdout.splitlines()


def _networks(*labels: str) -> list[RunNetwork]:
    filters = [option for label in labels for option in ("--filter", f"label={label}")]
    ids = _listing("network", "ls", "--quiet", *filters)
    if not ids:
        return []
    # The status is 1 when another command has just removed one of them; the others are printed all the same.
    found = json.loads(_docker("network", "inspect", *ids).stdout or "[]")
    return [
        RunNetwork(n["Name"], n["Labels"] or {}, tuple(c["Subnet"] for c in n["IPAM"]["Config"] or ())) for n in found
    ]


def name(spec: RunSpec) -> str:
    """The network of a run.

    Docker's DNS tells the name to the agent, and runs of several tasks can have the same ID, so the name shows
    nothing of the run but is its own.
    """
    return _name(hashlib.sha256(f"{spec.run_id}\0{spec.results.source}".encode()).hexdigest()[:12])


def _name(suffix: str) -> str:
    """The proxy's route to the internet goes through the first of its networks by name, so the networks of the
    runs have to sort after `<project>_default`."""
    return f"{settings.compose_project()}_run_{suffix}"


def names() -> list[str]:
    """The networks of this project's runs."""
    return sorted(n.name for n in _networks(f"{PROJECT_LABEL}={settings.compose_project()}"))


def create(network: str, egress: str = "restricted") -> None:
    """Create the network of a run, with the proxy on it if there is one.

    `restricted` keeps agents off the internet so they cannot look up the upstream fix; `open` does not.
    """
    if egress not in stack.EGRESS_POLICIES:
        raise ValueError(f"unknown egress policy {egress!r}; expected one of {stack.EGRESS_POLICIES}")
    remove_unused()
    internal = [] if egress == "open" else ["--internal"]
    # Of runs that start together, the first makes a block and the others find it.
    with stack.host_lock("run-networks"):
        for attempt in range(ATTEMPTS, 0, -1):
            block, subnet = _free_subnet()
            made = _create(network, {BLOCK_LABEL: block}, *internal, "--subnet", str(subnet))
            if made.returncode == 0:
                break
            # Another user's command can take the same addresses first.
            if attempt == 1 or "overlap" not in made.stderr.lower():
                raise BackendError(f"Creating the network {network} failed: {made.stderr.strip()}")
    try:
        connect_proxy([network])
    except BackendError:
        remove([network])
        raise


def _create(network: str, labels: dict[str, object], *options: str) -> subprocess.CompletedProcess[str]:
    labels = {PROJECT_LABEL: settings.compose_project(), CREATED_LABEL: int(time.time()), **labels}
    label_options = [option for label, value in labels.items() for option in ("--label", f"{label}={value}")]
    return _docker("network", "create", *label_options, *options, network)


def _free_subnet() -> tuple[IPv4Network, IPv4Network]:
    """Addresses for one network, and the block they are from.

    Left to choose, Docker gives each network a whole block, and by default it has about 30, which kept
    containers would use up. So many runs share a block that Docker chose, since it avoids the host's routes.
    """
    existing = _networks(BLOCK_LABEL)
    used = {subnet for network in existing for subnet in network.subnets}
    for block in sorted({network.labels[BLOCK_LABEL] for network in existing}):
        if free := [subnet for subnet in _split(IPv4Network(block)) if str(subnet) not in used]:
            return IPv4Network(block), random.choice(free)
    block = _new_block()
    return block, random.choice(_split(block))


def _split(block: IPv4Network) -> list[IPv4Network]:
    return list(block.subnets(new_prefix=max(PREFIX_LENGTH, block.prefixlen)))


def _new_block() -> IPv4Network:
    """Addresses that Docker finds free, by making a network and removing it."""
    probe = _name(f"addresses_{secrets.token_hex(4)}")
    made = _create(probe, {})
    if made.returncode != 0:
        raise BackendError(
            f"Docker has no network for the run: {made.stderr.strip()}. Remove the networks that nothing uses "
            "(`docker network prune`), or give Docker more addresses (`default-address-pools` in daemon.json)."
        )
    found = [network for network in _networks(PROJECT_LABEL) if network.name == probe]
    _ = _docker("network", "rm", probe)
    for block in (ip_network(subnet) for network in found for subnet in network.subnets):
        if isinstance(block, IPv4Network):
            return block
    raise BackendError("Docker gave the run's network no IPv4 addresses")


def connect_proxy(networks: Collection[str]) -> None:
    """Put the proxy, if there is one, on `networks`."""
    proxy = stack.service_container(stack.SERVICE)
    if proxy is None:
        return
    for network in networks:
        joined = _docker("network", "connect", "--alias", stack.SERVICE, network, proxy[0])
        if joined.returncode == 0 or "already exists" in joined.stderr:
            continue
        # A run that ended since `networks` was listed took its network with it.
        if network in names():
            raise BackendError(f"The LiteLLM proxy could not join the network {network}: {joined.stderr.strip()}")


def remove(networks: Collection[str]) -> None:
    """Remove those of `networks` that `create` made, unless a container other than the proxy still uses them."""
    if networks:
        _remove([network for network in _networks(PROJECT_LABEL) if network.name in networks])


def remove_unused(older_than: float = UNUSED_SECONDS) -> None:
    """Remove this project's networks that no run uses any more."""
    limit = time.time() - older_than
    found = _networks(f"{PROJECT_LABEL}={settings.compose_project()}")
    _remove([network for network in found if int(network.labels.get(CREATED_LABEL, 0)) <= limit])


def _remove(networks: list[RunNetwork]) -> None:
    if not networks:
        return
    # Stopped containers count: one that is kept can be started again.
    listed = f'{{{{.ID}}}}\t{{{{.Label "{SERVICE_LABEL}"}}}}\t{{{{.Networks}}}}'
    containers = [line.split("\t") for line in _listing("ps", "--all", "--no-trunc", "--format", listed)]
    for network in networks:
        joined = [(id, service) for id, service, joined in containers if network.name in joined.split(",")]
        if any(service != stack.SERVICE for _, service in joined):
            continue
        for proxy, _ in joined:
            _ = _docker("network", "disconnect", "--force", network.name, proxy)
        _ = _docker("network", "rm", network.name)
