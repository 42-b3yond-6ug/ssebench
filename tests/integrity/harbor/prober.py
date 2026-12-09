"""A Harbor agent that leaves ``probe.go`` as the proof of concept of an exploit trial of the network fixture.

`harbor run --agent-import-path prober:Prober` (with this directory on PYTHONPATH) runs it in place of a model. The
verifier then runs the probe as the code it grades, and the probe's exit status, which SSEBench's result.json
records, says whether the verifier's network reached anything beyond its own container.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

PROBE = Path(__file__).with_name("probe.go")
REMOTE = "/tmp/ssebench-probe.go"


class Prober(BaseAgent):
    # Tasks declare the grader's MCP server, which Harbor offers only to agents that take one.
    capabilities = AgentCapabilities(mcp_servers=True)

    def __init__(self, *args: Any, archive: str = "/tmp/sse-archive", poc: str = "poc.go", **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.target = f"{archive}/exploit/{poc}"

    @staticmethod
    @override
    def name() -> str:
        return "ssebench-prober"

    @override
    def version(self) -> str:
        return "1"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        pass

    @override
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        await environment.upload_file(PROBE, REMOTE)
        target = shlex.quote(self.target)
        # The agent's address, which the grader shares, is the probe's target for the agent's containers.
        script = (
            f'mkdir -p $(dirname {target}) && sed "s/AGENT_ADDRESS/$(hostname -i | cut -d" " -f1)/" {REMOTE} > {target}'
        )
        result = await environment.exec(script, timeout_sec=120)
        _ = (self.logs_dir / "probe.log").write_text(
            (result.stdout or "") + (result.stderr or "") + f"\nexit status: {result.return_code}\n"
        )
