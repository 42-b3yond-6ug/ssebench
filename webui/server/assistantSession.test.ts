import { afterAll, beforeAll, expect, test } from "bun:test"
import { rmSync } from "node:fs"
import { replyToPermission, sendMessage, streamSessionEvents } from "./opencode"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
let opencode: ReturnType<typeof Bun.serve>
const savedEnv: Record<string, string | undefined> = {}
let prompt: { tools?: Record<string, boolean> } = {}
/** Set to make OpenCode answer nothing, as a busy one does */
let isBusy = false
type Rule = { permission: string; pattern: string; action: string }
/** The rules of ses_a. OpenCode adds those of an update to them. */
let rules: Rule[] = []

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
    async fetch(req) {
      const url = new URL(req.url)
      if (isBusy) return new Response(null, { status: 500 })
      if (url.pathname === "/session/ses_a") {
        if (req.method === "PATCH") {
          const update = (await req.json()) as { permission: Rule[] }
          rules = [...rules, ...update.permission]
        }
        return Response.json({ id: "ses_a", permission: rules })
      }
      if (url.pathname === "/session") return Response.json([])
      if (url.pathname === "/session/status") {
        return Response.json({ ses_busy: { type: "busy" } })
      }
      if (url.pathname === "/permission") {
        // OpenCode keeps the requests of each directory apart
        return Response.json(
          url.searchParams.get("directory") === "/src"
            ? [
                request("per_other", "ses_b"),
                request("per_1", "ses_a"),
                request("per_sub", "ses_sub_sub"),
              ]
            : []
        )
      }
      if (url.pathname === "/event") {
        const events = [
          { type: "server.connected", properties: {} },
          { type: "message.updated", properties: { sessionID: "ses_sub" } },
          { type: "permission.replied", properties: { sessionID: "ses_sub" } },
          { type: "session.idle", properties: { sessionID: "ses_a" } },
        ]
        const body = events
          .map((e) => `data: ${JSON.stringify(e)}\n\n`)
          .join("")
        return new Response(body, {
          headers: { "content-type": "text/event-stream" },
        })
      }
      // A subagent of a subagent of ses_a; the other sessions have no parent
      if (url.pathname === "/session/ses_sub_sub") {
        return Response.json({ id: "ses_sub_sub", parentID: "ses_sub" })
      }
      if (url.pathname === "/session/ses_sub") {
        return Response.json({ id: "ses_sub", parentID: "ses_a" })
      }
      if (url.pathname === "/session/ses_b") {
        return Response.json({ id: "ses_b" })
      }
      if (url.pathname === "/session/ses_a/message") {
        prompt = (await req.json()) as typeof prompt
        return Response.json({})
      }
      // What OpenCode 1.19.6 says about a request that is no longer open
      return Response.json(
        { _tag: "PermissionNotFoundError", message: "not found" },
        { status: 404 }
      )
    },
  })
  setState(fakes, {
    runs: [
      runJson("run-requests"),
      runJson("run-over", { state: "exited", exit_code: 0 }),
    ],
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

async function eventsOf(sessionId: string) {
  const events: unknown[] = []
  const stream = await streamSessionEvents("run-requests", "/src", sessionId)
  for await (const event of stream!) {
    events.push(event)
    if ((event as { type: string }).type === "session.idle") break
  }
  return events
}

test("a client that connects in the middle of a turn hears of it", async () => {
  const stream = await streamSessionEvents("run-requests", "/src", "ses_busy")
  await stream!.next()
  expect((await stream!.next()).value).toEqual({
    type: "session.status",
    properties: { sessionID: "ses_busy", status: { type: "busy" } },
  })
})

test("a client that connects late gets its session's open requests", async () => {
  expect(await eventsOf("ses_a")).toContainEqual({
    type: "permission.asked",
    properties: request("per_1", "ses_a"),
  })
})

test("a client gets the requests of its session's subagents, and no more", async () => {
  expect(await eventsOf("ses_a")).toEqual([
    { type: "server.connected", properties: {} },
    {
      type: "session.status",
      properties: { sessionID: "ses_a", status: { type: "idle" } },
    },
    { type: "permission.asked", properties: request("per_1", "ses_a") },
    { type: "permission.asked", properties: request("per_sub", "ses_sub_sub") },
    { type: "permission.replied", properties: { sessionID: "ses_sub" } },
    { type: "session.idle", properties: { sessionID: "ses_a" } },
  ])
})

test("an answer to a request that is gone says so", async () => {
  const reply = await replyToPermission("run-requests", "ses_a", "per_0", true)
  expect(reply.status).toBe(404)
})

test("a prompt offers no tool that waits for an answer in a terminal", async () => {
  const own = { permission: "bash", pattern: "*", action: "deny" }
  rules = [own]
  await sendMessage("run-requests", "ses_a", "Hello", "/src")
  await sendMessage("run-requests", "ses_a", "Hello again", "/src")
  // A `tools` map would replace the session's own rules for good
  expect(prompt.tools).toBeUndefined()
  expect(rules).toEqual([
    own,
    { permission: "question", pattern: "*", action: "deny" },
  ])
})

test("a prompt asks no question whatever the session's rules say", async () => {
  const deny = { permission: "question", pattern: "*", action: "deny" }
  for (const own of [
    [deny, { permission: "*", pattern: "*", action: "allow" }],
    [{ ...deny, pattern: "x" }],
  ]) {
    rules = own
    await sendMessage("run-requests", "ses_a", "Hello", "/src")
    expect(rules).toEqual([...own, deny])
  }
})

test("an answer that OpenCode cannot take says whether the run is gone", async () => {
  const reply = async (run: string) =>
    (await replyToPermission(run, "ses_a", "per_1", true)).status
  const cli = process.env.SSEBENCH_CLI
  isBusy = true
  try {
    expect(await reply("run-requests")).toBe(500)
    expect(await reply("run-over")).toBe(503)
    // A listing that fails does not say that the run is gone
    process.env.SSEBENCH_CLI = "false"
    refreshRuns()
    expect(await reply("run-requests")).toBe(500)
  } finally {
    process.env.SSEBENCH_CLI = cli
    refreshRuns()
    isBusy = false
  }
})
