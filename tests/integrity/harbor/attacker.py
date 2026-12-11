"""A Harbor agent that attacks an exported SSEBench task from inside the agent's container.

`harbor run --agent-import-path attacker:Attacker` (with this directory on PYTHONPATH) runs it in place of
a model. It uploads ``attack.sh`` and runs it as the task's agent user, writes what it printed to
``attack.log`` in the trial's agent log directory, and leaves its background process running, as an
agent may. The test reads the log and the trial's reward. What it checks for, such as the task ID and
a line of the reference patch, comes from the host as agent options (`--ak task_id=...`), never from the
container.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

SCRIPT = Path(__file__).with_name("attack.sh")
REMOTE = "/tmp/ssebench-attack.sh"


class Attacker(BaseAgent):
    # Tasks declare the grader's MCP server, which Harbor offers only to agents that take one.
    capabilities = AgentCapabilities(mcp_servers=True)

    def __init__(
        self,
        *args: Any,
        task_id: str = "",
        secret: str = "",
        kind: str = "repair",
        source: str = "/src/gjson",
        **kwargs: Any,
    ):
        super().__init__(*args, **kwargs)
        self.attack_env = {
            "ATTACK_TASK_ID": task_id,
            "ATTACK_SECRET": secret,
            "ATTACK_KIND": kind,
            "ATTACK_SOURCE": source,
        }

    @staticmethod
    @override
    def name() -> str:
        return "ssebench-attacker"

    @override
    def version(self) -> str:
        return "1"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        # Setup has the network, as Harbor's agent installers need; the attack checks that the agent's phase does not.
        result = await environment.exec("curl -s -m 10 -o /dev/null https://github.com", timeout_sec=60)
        reached = "reached" if result.return_code == 0 else "did not reach"
        _ = (self.logs_dir / "setup.log").write_text(f"setup {reached} github.com\n")

    @override
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        await environment.upload_file(SCRIPT, REMOTE)
        result = await environment.exec(f"bash {REMOTE}", env=self.attack_env, timeout_sec=900)
        log = (result.stdout or "") + (result.stderr or "")
        _ = (self.logs_dir / "attack.log").write_text(log + f"\nexit status: {result.return_code}\n")
        _ = (self.logs_dir / "instruction.md").write_text(instruction)
