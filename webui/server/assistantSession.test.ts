import { afterAll, beforeAll, expect, test } from "bun:test"
import { rmSync } from "node:fs"
import {
  createSession,
  listSessions,
  replyToPermission,
  sendMessage,
  streamSessionEvents,
} from "./opencode"
import { refreshRuns } from "./runner"
import {
  createFakes,
  fakeAssistant,
  runJson,
  setState,
  type Fakes,
} from "./testing"
import { stopAssistants } from "./assistantServer"

let fakes: Fakes
let assistant: ReturnType<typeof fakeAssistant>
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

/** The requests that named a directory for OpenCode to work in */
const withDirectory: string[] = []

beforeAll(() => {
  fakes = createFakes()
  assistant = fakeAssistant(fakes, async (req) => {
    const url = new URL(req.url)
    if (
      url.searchParams.has("directory") ||
      req.headers.has("x-opencode-directory")
    ) {
      withDirectory.push(`${req.method} ${url.pathname}`)
    }
    if (isBusy) return new Response(null, { status: 500 })
    if (url.pathname === "/session/ses_a") {
      if (req.method === "PATCH") {
        const update = (await req.json()) as { permission: Rule[] }
        rules = [...rules, ...update.permission]
      }
      return Response.json({ id: "ses_a", permission: rules })
    }
    if (url.pathname === "/session") {
      return Response.json(req.method === "POST" ? { id: "ses_a" } : [])
    }
    if (url.pathname === "/session/status") {
      return Response.json({ ses_busy: { type: "busy" } })
    }
    if (url.pathname === "/permission") {
      return Response.json([
        request("per_other", "ses_b"),
        request("per_1", "ses_a"),
        request("per_sub", "ses_sub_sub"),
      ])
    }
    if (url.pathname === "/event") {
      const events = [
        { type: "server.connected", properties: {} },
        { type: "message.updated", properties: { sessionID: "ses_sub" } },
        { type: "permission.replied", properties: { sessionID: "ses_sub" } },
        { type: "session.idle", properties: { sessionID: "ses_a" } },
      ]
      const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("")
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
  })
  for (const [key, value] of Object.entries({
    ...fakes.env,
    ...assistant.env,
  })) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
  const state = assistant.state("run-requests")
  setState(fakes, {
    ...state,
    runs: [
      ...state.runs!,
      runJson("run-over", { state: "exited", exit_code: 0 }),
    ],
  })
  refreshRuns()
})

afterAll(async () => {
  await stopAssistants()
  assistant.stop()
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

async function eventsOf(sessionId: string) {
  const events: unknown[] = []
  const stream = await streamSessionEvents("run-requests", sessionId)
  for await (const event of stream!) {
    events.push(event)
    if ((event as { type: string }).type === "session.idle") break
  }
  return events
}

test("no conversation is opened in the project, whose plugins OpenCode would load", async () => {
  expect((await createSession("run-requests", "t")).status).toBe(200)
  expect((await listSessions("run-requests")).status).toBe(200)
  expect((await sendMessage("run-requests", "ses_a", "Hello")).status).toBe(200)
  await replyToPermission("run-requests", "ses_a", "per_1", true)
  await eventsOf("ses_a")
  expect(withDirectory).toEqual([])
})

test("a client that connects in the middle of a turn hears of it", async () => {
  const stream = await streamSessionEvents("run-requests", "ses_busy")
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
  await sendMessage("run-requests", "ses_a", "Hello")
  await sendMessage("run-requests", "ses_a", "Hello again")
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
    await sendMessage("run-requests", "ses_a", "Hello")
    expect(rules).toEqual([...own, deny])
  }
})

test("an answer that OpenCode cannot take says whether the run is gone", async () => {
  const reply = async (run: string) =>
    (await replyToPermission(run, "ses_a", "per_1", true)).status
  const cli = process.env.SSEBENCH_CLI
  isBusy = true
  try {
    expect(await reply("run-requests")).toBe(400)
    expect(await reply("run-over")).toBe(503)
    // A listing that fails does not say that the run is gone
    process.env.SSEBENCH_CLI = "false"
    refreshRuns()
    expect(await reply("run-over")).toBe(500)
  } finally {
    process.env.SSEBENCH_CLI = cli
    refreshRuns()
    isBusy = false
  }
})
