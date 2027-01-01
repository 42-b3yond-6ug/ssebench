import { afterAll, beforeAll, expect, test } from "bun:test"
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
  const probe = Bun.serve({ port: 0, fetch: () => new Response() })
  const port = probe.port
  probe.stop(true)

  // A CLI whose `opencode serve` answers a moment after it started, as the
  // real one does. A second one cannot have the port.
  const cli = join(fakes.dir, "cli.ts")
  writeFileSync(
    cli,
    `import { appendFileSync, existsSync } from "node:fs"
if (process.argv.includes("serve")) {
  appendFileSync(${JSON.stringify(started)}, process.pid + "\\n")
  await Bun.sleep(1500)
  Bun.serve({ hostname: "127.0.0.1", port: ${port}, async fetch() {
    if (existsSync(${JSON.stringify(busy)})) await Bun.sleep(2500)
    return Response.json([])
  } })
} else {
  await import(${JSON.stringify(join(import.meta.dir, "fakeRunner.ts"))})
}
`
  )
  const env = { ...fakes.env, SSEBENCH_CLI: `${process.execPath} ${cli}` }
  for (const [key, value] of Object.entries(env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
  setState(fakes, {
    runs: [runJson("run-start")],
    endpoints: { "4096": `http://127.0.0.1:${port}` },
  })
  refreshRuns()
})

afterAll(async () => {
  await shutdownOpenCode()
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

const starts = () => readFileSync(started, "utf-8").trim().split("\n").length

test("the assistant starts once, and is healthy when it answers", async () => {
  const [first, second] = await Promise.all([
    checkHealth("run-start"),
    checkHealth("run-start"),
  ])
  expect(first.healthy).toBe(true)
  expect(second.healthy).toBe(true)
  expect(starts()).toBe(1)
}, 20_000)

test("a busy assistant is not started again", async () => {
  writeFileSync(busy, "")
  expect((await checkHealth("run-start")).healthy).toBe(true)
  expect(starts()).toBe(1)
}, 20_000)
