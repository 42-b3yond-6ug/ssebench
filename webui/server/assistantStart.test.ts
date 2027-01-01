import { afterAll, beforeAll, expect, spyOn, test } from "bun:test"
import { readFileSync, rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { checkHealth, shutdownOpenCode } from "./opencode"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
let started: string
let busy: string
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
  fakes = createFakes()
  started = join(fakes.dir, "started")
  busy = join(fakes.dir, "busy")
  // A CLI whose `opencode serve` answers a moment after it started, as the
  // real one does. A second one cannot have the port. The state says which
  // port of this machine stands for which one of the container.
  const cli = join(fakes.dir, "cli.ts")
  writeFileSync(
    cli,
    `import { appendFileSync, existsSync } from "node:fs"
if (process.argv.includes("serve")) {
  const port = process.argv[process.argv.indexOf("--port") + 1]
  appendFileSync(${JSON.stringify(started)}, port + "\\n")
  await Bun.sleep(1500)
  const { endpoints } = await Bun.file(process.env.FAKE_RUNNER_DIR + "/state.json").json()
  Bun.serve({ hostname: "127.0.0.1", port: new URL(endpoints[port]).port, async fetch() {
    if (existsSync(${JSON.stringify(busy)})) await Bun.sleep(2500)
    return Response.json([])
  } })
} else {
  await import(${JSON.stringify(join(import.meta.dir, "fakeRunner.ts"))})
}
`
  )
  setEnv({ ...fakes.env, SSEBENCH_CLI: `${process.execPath} ${cli}` })
  show("run-start", { "4096": freeUrl() })
})

function setEnv(env: Record<string, string>) {
  for (const [key, value] of Object.entries(env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
}

/** A URL of this machine where nothing listens yet */
function freeUrl(): string {
  const probe = Bun.serve({ port: 0, fetch: () => new Response() })
  const url = `http://127.0.0.1:${probe.port}`
  probe.stop(true)
  return url
}

/** Makes one run the only one, with the URLs of its container's ports */
function show(
  id: string,
  endpoints: Record<string, string>,
  env: Record<string, string> = {}
) {
  setState(fakes, { runs: [runJson(id)], endpoints, env: { [id]: env } })
  refreshRuns()
  rmSync(started, { force: true })
}

afterAll(async () => {
  await shutdownOpenCode()
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

/** The container's ports for which a server was started, in order */
const starts = () => readFileSync(started, "utf-8").trim().split("\n")

test("the assistant starts once, and is healthy when it answers", async () => {
  const [first, second] = await Promise.all([
    checkHealth("run-start"),
    checkHealth("run-start"),
  ])
  expect(first.healthy).toBe(true)
  expect(second.healthy).toBe(true)
  expect(starts()).toEqual(["4096"])
}, 20_000)

test("a busy assistant is not started again", async () => {
  writeFileSync(busy, "")
  const { healthy } = await checkHealth("run-start")
  rmSync(busy)
  expect(healthy).toBe(true)
  expect(starts()).toEqual(["4096"])
}, 20_000)

test("the assistant moves to the proxy's model when the proxy is back", async () => {
  let isBroken = true
  using proxy = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () =>
      isBroken
        ? new Response(null, { status: 500 })
        : Response.json({ key: "sk-assistant" }),
  })
  setEnv({
    LITELLM_PORT: String(proxy.port),
    LITELLM_MASTER_KEY: "sk-master",
  })
  show(
    "run-move",
    { "4096": freeUrl(), "4098": freeUrl() },
    { SSE_BASE_URL: "http://litellm:4000", SSE_MODEL_NAME: "model-x" }
  )
  expect((await checkHealth("run-move")).healthy).toBe(true)
  expect(starts()).toEqual(["4096"])

  isBroken = false
  const now = Date.now
  const later = spyOn(Date, "now").mockImplementation(() => now() + 31_000)
  try {
    expect(await checkHealth("run-move")).toMatchObject({
      healthy: true,
      proxyModel: "model-x",
    })
    // Again, when the first server has had the time to exit
    expect((await checkHealth("run-move")).healthy).toBe(true)
  } finally {
    later.mockRestore()
  }
  expect(starts()).toEqual(["4096", "4098"])
}, 60_000)

test("a server that stops in the middle of its answer does not hold up the start", async () => {
  using stalled = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    idleTimeout: 0,
    fetch: () =>
      new Response(
        new ReadableStream({ start: (body) => body.enqueue(Buffer.from("[")) })
      ),
  })
  show("run-stall", { "4096": `http://127.0.0.1:${stalled.port}` })
  expect((await checkHealth("run-stall")).healthy).toBe(false)
  expect(starts()).toEqual(["4096"])
}, 20_000)
