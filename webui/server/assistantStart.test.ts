import { afterAll, beforeAll, beforeEach, expect, test } from "bun:test"
import { readFileSync, rmSync } from "node:fs"
import { join } from "node:path"
import { stopAssistants } from "./assistantServer"
import { checkHealth, createSession, listSessions } from "./opencode"
import { refreshRuns } from "./runner"
import {
  createFakes,
  fakeAssistant,
  setState,
  until,
  type Fakes,
} from "./testing"

let fakes: Fakes
let assistant: ReturnType<typeof fakeAssistant>
/** How long OpenCode takes to answer */
let delay = 0
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
  fakes = createFakes()
  assistant = fakeAssistant(fakes, async (req) => {
    await Bun.sleep(delay)
    return Response.json(req.method === "POST" ? { id: "ses_a" } : [])
  })
  setEnv({ ...fakes.env, ...assistant.env })
})

beforeEach(() => {
  delay = 0
  assistant.setOpenCode(assistant.listens)
  rmSync(join(fakes.runnerDir, "opencode.log"), { force: true })
})

afterAll(async () => {
  await stopAssistants()
  assistant.stop()
  setEnv(savedEnv)
  rmSync(fakes.dir, { recursive: true, force: true })
})

function setEnv(env: Record<string, string | undefined>) {
  for (const [key, value] of Object.entries(env)) {
    savedEnv[key] = process.env[key]
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
}

/** Makes one run the only one */
function show(id: string, state = assistant.state(id)) {
  setState(fakes, state)
  refreshRuns()
}

test("the assistant starts once, with the run's model, and answers", async () => {
  show("run-start")
  const both = await Promise.all([
    checkHealth("run-start"),
    checkHealth("run-start"),
  ])
  for (const health of both) {
    expect(health).toMatchObject({ healthy: true, model: "model-x" })
  }
  expect(assistant.starts()).toHaveLength(1)
  expect(assistant.starts()[0].config.model).toBe("ssebench/model-x")
})

test("a busy assistant is not started again", async () => {
  show("run-busy")
  await checkHealth("run-busy")
  delay = 2500
  expect((await checkHealth("run-busy")).healthy).toBe(true)
  expect(assistant.starts()).toHaveLength(1)
})

test("each start has a password of its own, which no command line shows", async () => {
  show("run-password")
  await checkHealth("run-password")
  await stopAssistants()
  expect((await checkHealth("run-password")).healthy).toBe(true)

  const [first, second] = assistant.starts().map((start) => start.password)
  expect(first.length).toBeGreaterThanOrEqual(32)
  expect(second).not.toBe(first)
  const calls = readFileSync(fakes.callsLog, "utf-8")
  for (const secret of [first, second, "sk-assistant"]) {
    expect(calls).not.toContain(secret)
  }
})

test("a server that the agent runs in the container gets no request", async () => {
  const requests: string[] = []
  using planted = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch(req) {
      requests.push(req.url)
      return Response.json([])
    },
  })
  const url = `http://127.0.0.1:${planted.port}`
  const state = assistant.state("run-planted")
  show("run-planted", {
    ...state,
    endpoints: { ...state.endpoints, "4096": url, "4098": url },
  })
  // OpenCode cannot start, so nothing but the planted server listens
  assistant.setOpenCode("exit 1")
  expect((await checkHealth("run-planted")).healthy).toBe(false)
  expect((await createSession("run-planted", "Title")).status).toBe(503)

  assistant.setOpenCode(assistant.listens)
  expect((await checkHealth("run-planted")).healthy).toBe(true)
  expect((await createSession("run-planted", "Title")).status).toBe(200)
  expect(requests).toEqual([])
})

test("no request goes to the port of a server that has ended", async () => {
  show("run-ended")
  const pidFile = join(fakes.dir, "pid")
  assistant.setOpenCode(`echo $$ > '${pidFile}'\n${assistant.listens}`)
  await checkHealth("run-ended")
  process.kill(Number(readFileSync(pidFile, "utf-8")))
  await until("another start", () => {
    void listSessions("run-ended")
    return assistant.starts().length > 1
  })
  // The stand-in refuses the password of any start but the last
  expect((await listSessions("run-ended")).status).toBe(200)
})

test("the server ends with the web UI", async () => {
  show("run-stop")
  const pidFile = join(fakes.dir, "pid-stop")
  assistant.setOpenCode(`echo $$ > '${pidFile}'\n${assistant.listens}`)
  await checkHealth("run-stop")
  const pid = Number(readFileSync(pidFile, "utf-8"))
  expect(process.kill(pid, 0)).toBe(true)
  await stopAssistants()
  expect(() => process.kill(pid, 0)).toThrow()
})

test("an assistant that cannot start says why, and starts when asked again", async () => {
  const { LITELLM_PORT } = process.env
  show("run-refused")
  setEnv({ LITELLM_PORT: "1" })
  const refused = await checkHealth("run-refused")
  setEnv({ LITELLM_PORT })
  expect(refused.healthy).toBe(false)
  expect(refused.problem).toContain("The LiteLLM proxy does not answer")

  // The list of conversations refreshes by itself, which starts nothing
  expect((await listSessions("run-refused")).status).toBe(503)
  expect(assistant.starts()).toHaveLength(0)
  expect((await checkHealth("run-refused")).healthy).toBe(true)
})

test.each([
  ["hidden", "being graded"],
  ["missing", "older version"],
] as const)(
  "no assistant starts as another user when its own is %s",
  async (assistantUser, reason) => {
    const id = `run-${assistantUser}`
    show(id, { ...assistant.state(id), assistantUser })
    const health = await checkHealth(id)
    expect(health.healthy).toBe(false)
    expect(health.problem).toContain(reason)
    expect(assistant.starts()).toHaveLength(0)
  }
)
