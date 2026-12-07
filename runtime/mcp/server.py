import asyncio
import logging

from fastmcp import Context, FastMCP
from fastmcp.utilities.logging import get_logger
from sse.finding import check_finding as check_finding_format

from config import McpConfig, load_mcp_config
from evaluator import test_patch_internal
from exploit_report import test_exploit_internal

INTERNAL_ERROR_PROMPT = "An internal testing failure occurred. Your patch is not responsible for this failure."
INTERNAL_EXPLOIT_ERROR_PROMPT = (
    "An internal testing failure occurred. Your proof of concept is not responsible for this failure."
)


def offers_test_exploit(config: McpConfig) -> bool:
    """An exploit run delivers a proof of concept; a detect run may write one to confirm its finding."""
    if config.task_kind == "repair":
        return False
    from sse import project

    return project.metadata.exploit is not None


def build_mcp(config: McpConfig):
    to_client_logger = get_logger(name="fastmcp.server.context.to_client")
    to_client_logger.setLevel(level=logging.DEBUG)
    mcp = FastMCP("ssebench MCP Server")

    if config.task_kind == "repair":

        @mcp.tool
        async def test_patch(ctx: Context) -> str:  # pyright: ignore[reportUnusedFunction]
            try:
                result = await test_patch_internal(config.test_tool_config)
                await ctx.debug(f"[mcp] Checks that ran passed={result.ok()}")
                return str(result)
            except Exception:
                return INTERNAL_ERROR_PROMPT

    if config.task_kind == "detect":

        @mcp.tool
        async def check_finding() -> str:  # pyright: ignore[reportUnusedFunction]
            """Check that your finding.json meets the required format. It never says whether the finding is right."""
            try:
                return str(await asyncio.to_thread(check_finding_format, None, config.detect_grader))
            except Exception:
                return INTERNAL_ERROR_PROMPT

    if offers_test_exploit(config):
        from sse import project
        from sse.tools import bencher

        exploit = project.metadata.exploit
        assert exploit is not None

        @mcp.tool
        async def test_exploit(ctx: Context) -> str:  # pyright: ignore[reportUnusedFunction]
            """Run your proof of concept the way the grader does, on a pristine build of the vulnerable project.

            It runs the file you wrote to $SSE_ARCHIVE/exploit/ with the task's run script, never on your edited
            source tree and never on the build with the upstream fix, and reports the verdict, the exit status and
            the output.
            """
            try:
                result = await asyncio.to_thread(
                    test_exploit_internal,
                    config.test_config,
                    exploit.poc,
                    exploit.timeout,
                    lambda poc: bencher.run_exploit(poc),
                    bencher.build,
                )
                await ctx.debug(f"[mcp] test_exploit verdict={result.run.verdict if result.run else None}")
                return str(result)
            except Exception:
                return INTERNAL_EXPLOIT_ERROR_PROMPT

    return mcp


async def main():
    config = load_mcp_config()

    server = build_mcp(config)
    try:
        await server.run_http_async(port=3000, show_banner=False)
    except asyncio.CancelledError:
        print("[mcp] Server shutting down.")


if __name__ == "__main__":
    asyncio.run(main())
