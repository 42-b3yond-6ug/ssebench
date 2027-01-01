import { afterAll, beforeAll, expect, test } from "bun:test"
import { rmSync } from "node:fs"
import { streamSessionEvents } from "./opencode"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
let opencode: ReturnType<typeof Bun.serve>
const savedEnv: Record<string, string | undefined> = {}

const request = (id: string, sessionID: string) => ({
  id,
  sessionID,
  permission: "bash",
  patterns: ["ls"],
})

beforeAll(() => {
  fakes = createFakes()
  for (const [key, value] of Object.entries(fakes.env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
  opencode = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch(req) {
      const url = new URL(req.url)
      if (url.pathname === "/session") return Response.json([])
      if (url.pathname === "/permission") {
        // OpenCode keeps the requests of each directory apart
        return Response.json(
          url.searchParams.get("directory") === "/src"
            ? [request("per_other", "ses_b"), request("per_1", "ses_a")]
            : []
        )
      }
      if (url.pathname === "/event") {
        const event = { type: "server.connected", properties: {} }
        return new Response(`data: ${JSON.stringify(event)}\n\n`, {
          headers: { "content-type": "text/event-stream" },
        })
      }
      return new Response("", { status: 404 })
    },
  })
  setState(fakes, {
    runs: [runJson("run-requests")],
    endpoints: { "4096": `http://127.0.0.1:${opencode.port}` },
  })
  refreshRuns()
})

afterAll(() => {
  opencode.stop(true)
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

test("a client that connects late gets its session's open requests", async () => {
  const events: unknown[] = []
  const stream = await streamSessionEvents("run-requests", "/src", "ses_a")
  for await (const event of stream!) {
    events.push(event)
    if (events.length === 2) break
  }
  expect(events).toEqual([
    { type: "server.connected", properties: {} },
    { type: "permission.asked", properties: request("per_1", "ses_a") },
  ])
})
