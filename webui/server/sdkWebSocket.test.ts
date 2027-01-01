import { afterAll, beforeAll, expect, spyOn, test } from "bun:test"
import { mkdirSync, rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import type { ServerWebSocket } from "bun"
import * as runner from "./runner"
import { listRuns, refreshRuns } from "./runner"
import { startSDKConnection, stopSDKConnection } from "./sdkWebSocket"
import {
  createFakes,
  invocations,
  runJson,
  setState,
  type Fakes,
} from "./testing"

let fakes: Fakes
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
  fakes = createFakes()
  for (const [key, value] of Object.entries(fakes.env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
})

afterAll(() => {
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

interface Sent {
  type: string
  status?: string
  diff?: string
}

function client() {
  const sent: Sent[] = []
  const ws = {
    send: (json: string) => sent.push(JSON.parse(json) as Sent),
  } as unknown as ServerWebSocket<unknown>
  return { sent, ws }
}

test("a run that has not started yet is waited for", async () => {
  setState(fakes, { runs: [runJson("run-new", { state: "created" })] })
  refreshRuns()
  const { sent, ws } = client()
  const connected = startSDKConnection("run-new", ws)
  while (sent.length < 2) await Bun.sleep(10)
  expect(sent.map((m) => m.status)).toEqual(["connecting", "connecting"])

  using daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () => Response.json({ diff: "", files: [], entries: [] }),
  })
  setState(fakes, {
    runs: [runJson("run-new")],
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
  })
  refreshRuns()
  await connected
  stopSDKConnection("run-new", ws)
  expect(sent).toContainEqual({ type: "status", status: "ready" })
}, 20_000)

test("a run whose container cannot start shows its grade", async () => {
  const dir = join(fakes.dir, "results", "run-stuck")
  mkdirSync(dir, { recursive: true })
  // Docker leaves such a container `created` for good
  const run = { state: "created", results_dir: dir }
  setState(fakes, { runs: [runJson("run-stuck", run)] })
  refreshRuns()
  const { sent, ws } = client()
  const connected = startSDKConnection("run-stuck", ws)
  while (sent.length < 2) await Bun.sleep(10)

  // The CLI writes the error grade, and the summary last
  writeFileSync(
    join(dir, "result.json"),
    JSON.stringify({ patch_result: { status: "error" }, runtime_result: {} })
  )
  writeFileSync(join(dir, "summary.json"), "{}")
  // The next look at the run comes after a second
  await Promise.race([connected, Bun.sleep(5000)])
  stopSDKConnection("run-stuck", ws)
  expect(sent).toContainEqual({ type: "status", status: "ready" })
  expect(JSON.stringify(sent.find((m) => m.type === "result"))).toContain(
    '"error"'
  )
}, 20_000)

test("a run that ends before its daemon answers shows what it left", async () => {
  const dir = join(fakes.dir, "results", "run-a")
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, "final.patch"), "")
  setState(fakes, { runs: [runJson("run-a", { results_dir: dir })] })
  refreshRuns()

  const { sent, ws } = client()
  const connected = startSDKConnection("run-a", ws)
  while (sent.length < 2) await Bun.sleep(10)
  expect(sent.map((m) => m.status)).toEqual(["connecting", "connecting"])

  setState(fakes, {
    runs: [runJson("run-a", { state: "exited", results_dir: dir })],
  })
  refreshRuns()
  // The next look at the daemon comes after a second
  await Promise.race([connected, Bun.sleep(3000)])
  stopSDKConnection("run-a", ws)
  const kinds = sent.slice(-3).map((m) => m.status ?? m.type)
  expect(kinds).toEqual(["ready", "files", "diff"])
}, 20_000)

test("files that come after the end of a run are shown", async () => {
  const dir = join(fakes.dir, "results", "run-late")
  mkdirSync(dir, { recursive: true })
  setState(fakes, {
    runs: [runJson("run-late", { state: "exited", results_dir: dir })],
  })
  refreshRuns()
  const { sent, ws } = client()
  await startSDKConnection("run-late", ws)
  expect(sent.map((m) => m.status)).toEqual(["connecting", "ready"])

  const diff = "diff --git a/a.c b/a.c\n"
  writeFileSync(join(dir, "final.patch"), diff)
  const deadline = Date.now() + 10_000
  while (Date.now() < deadline && !sent.some((m) => m.diff === diff)) {
    await Bun.sleep(50)
  }
  stopSDKConnection("run-late", ws)
  expect(sent.at(-1)).toEqual({ type: "diff", diff })
}, 20_000)

test("a run last seen running is listed and located at the same time", async () => {
  const daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () => Response.json({}),
  })
  setState(fakes, {
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
    runs: [runJson("run-both", { results_dir: fakes.dir })],
  })
  refreshRuns()
  await listRuns()
  await Bun.sleep(1600) // longer than a listing is shared

  // A CLI that lists the runs only once it is asked for the address too
  const asked = join(fakes.dir, "asked")
  const cli = join(fakes.dir, "cli.sh")
  writeFileSync(
    cli,
    `case "$2" in
endpoint) touch '${asked}' ;;
list) n=0; until [ -e '${asked}' ]; do n=$((n + 1)); [ $n -lt 200 ] || exit 1; sleep 0.05; done ;;
esac
exec ${fakes.env.SSEBENCH_CLI} "$@"
`
  )
  process.env.SSEBENCH_CLI = `sh ${cli}`
  writeFileSync(fakes.callsLog, "")
  const { sent, ws } = client()
  try {
    await startSDKConnection("run-both", ws)
  } finally {
    stopSDKConnection("run-both", ws)
    process.env.SSEBENCH_CLI = fakes.env.SSEBENCH_CLI
    await daemon.stop(true)
  }
  expect(sent).toContainEqual({ type: "status", status: "ready" })
  const calls = (await invocations(fakes.callsLog)).map((argv) => argv[1])
  expect(calls.sort()).toEqual(["endpoint", "list"])
}, 20_000)

test("nobody asks where a run is that was last seen stopped", async () => {
  setState(fakes, {
    runs: [runJson("run-over", { state: "exited", results_dir: fakes.dir })],
  })
  refreshRuns()
  await listRuns()
  const asked = spyOn(runner, "getSDKUrl")
  const { ws } = client()
  await startSDKConnection("run-over", ws)
  stopSDKConnection("run-over", ws)
  expect(asked).not.toHaveBeenCalled()
  asked.mockRestore()
}, 20_000)
