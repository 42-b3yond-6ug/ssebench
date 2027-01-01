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

function client() {
  const sent: Record<string, unknown>[] = []
  const ws = {
    send: (json: string) =>
      sent.push(JSON.parse(json) as Record<string, unknown>),
  } as unknown as ServerWebSocket<unknown>
  return { sent, ws }
}

test("a client that comes back learns that the patch is empty", async () => {
  const dir = join(fakes.dir, "results", "run-replay")
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, "final.patch"), "")
  setState(fakes, {
    runs: [runJson("run-replay", { state: "exited", results_dir: dir })],
  })
  refreshRuns()

  const first = client()
  const second = client()
  await startSDKConnection("run-replay", first.ws)
  await startSDKConnection("run-replay", second.ws)
  stopSDKConnection("run-replay", first.ws)
  stopSDKConnection("run-replay", second.ws)
  // It may still show the patch from before its connection dropped
  expect(second.sent).toContainEqual({ type: "files", files: [] })
  expect(second.sent).toContainEqual({ type: "diff", diff: "" })
})

test("a run that was not there is looked up again for the next client", async () => {
  setState(fakes, { runs: [] })
  refreshRuns()
  const first = client()
  await startSDKConnection("run-late", first.ws)
  expect(first.sent.at(-1)).toMatchObject({ error: "Run not found" })

  const dir = join(fakes.dir, "results", "run-late")
  mkdirSync(dir, { recursive: true })
  setState(fakes, {
    runs: [runJson("run-late", { state: "exited", results_dir: dir })],
  })
  refreshRuns()
  const second = client()
  await startSDKConnection("run-late", second.ws)
  stopSDKConnection("run-late", first.ws)
  stopSDKConnection("run-late", second.ws)
  for (const { sent } of [first, second]) {
    expect(sent).toContainEqual({ type: "status", status: "ready" })
  }
})
