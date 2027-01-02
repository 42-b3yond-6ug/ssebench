import asyncio
import logging

from fastmcp import Context, FastMCP
from fastmcp.utilities.logging import get_logger
from sse.finding import check_finding as check_finding_format

from config import McpConfig, TestConfig, load_mcp_config
from evaluator import test_patch_internal
from exploit_report import test_exploit_internal
from patch_report import prepare_log_folder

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


def test_patch_description(config: TestConfig) -> str:
    """What `test_patch` does in this run: the checks its difficulty level enables, in the order they run."""
    intro = "Check your current changes to the source tree."
    if not config.enable_build:
        return f"{intro} Here it has no checks to run, so its result says nothing about your changes."
    build = f"{intro} It builds the project from a copy of the tree as it is now, with every change you have made"
    intent = "tests of the behavior the project expects once the vulnerability is fixed"
    after_build: list[str] = []
    if config.enable_security_test:
        after_build.append("runs the proofs of concept to see whether they still trigger the vulnerability")
    if config.enable_intent_test and config.enable_function_test:
        # The intent tests include the project's tests, which run alone only when the intent tests fail.
        after_build.append(
            f"runs the project's tests together with {intent}, and the project's tests alone if that run fails"
        )
    elif config.enable_intent_test:
        after_build.append(f"runs {intent}")
    elif config.enable_function_test:
        after_build.append("runs the project's tests")
    if not after_build:
        return f"{build}. It reports whether the build passed, with its output if it failed, and never changes your source tree."
    runs = after_build[0] if len(after_build) == 1 else ", ".join(after_build[:-1]) + " and " + after_build[-1]
    return (
        f"{build}, and then {runs}. If the build fails, nothing else runs. It reports how each check ended, with the "
        "output of a check that failed, and never changes your source tree."
    )


def build_mcp(config: McpConfig):
    to_client_logger = get_logger(name="fastmcp.server.context.to_client")
    to_client_logger.setLevel(level=logging.DEBUG)
    mcp = FastMCP("ssebench MCP Server")

    if config.task_kind == "repair":

        @mcp.tool(description=test_patch_description(config.test_tool_config))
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
            """Run your proof of concept with the project's run script on a clean build of the vulnerable project.

            It runs the file you wrote to $SSE_ARCHIVE/exploit/, never your edited source tree, and reports the
            verdict, the exit status and the output. It cannot run a version where the vulnerability is fixed.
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
    # The entrypoint starts the agent once this server answers.
    prepare_log_folder()

    server = build_mcp(config)
    try:
        await server.run_http_async(port=3000, show_banner=False)
    except asyncio.CancelledError:
        print("[mcp] Server shutting down.")


if __name__ == "__main__":
    asyncio.run(main())
