import { afterAll, beforeAll, expect, test } from "bun:test"
import { mkdirSync, rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import type { ServerWebSocket } from "bun"
import { refreshRuns } from "./runner"
import { startSDKConnection, stopSDKConnection } from "./sdkWebSocket"
import { createFakes, runJson, setState, type Fakes } from "./testing"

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

test("a run that ends before its daemon answers shows what it left", async () => {
  const dir = join(fakes.dir, "results", "run-a")
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, "patch.diff"), "")
  setState(fakes, { runs: [runJson("run-a", { results_dir: dir })] })
  refreshRuns()

  const sent: { type: string; status?: string }[] = []
  const ws = {
    send: (json: string) => sent.push(JSON.parse(json) as { type: string }),
  } as unknown as ServerWebSocket<unknown>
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
  expect(sent.at(-1)).toEqual({ type: "status", status: "ready" })
}, 20_000)
