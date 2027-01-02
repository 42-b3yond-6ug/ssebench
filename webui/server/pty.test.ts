import {
  afterAll,
  beforeAll,
  beforeEach,
  describe,
  expect,
  jest,
  mock,
  spyOn,
  test,
} from "bun:test"
import * as fs from "fs"
import type { ServerWebSocket } from "bun"
import {
  createPTYSession,
  handleClose,
  handleMessage,
  shutdownAllSessions,
} from "./pty"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
let spawnSpy: { mockRestore: () => void }
const savedEnv: Record<string, string | undefined> = {}
const realFs = { ...fs }

/** The command that each terminal helper was to run in the container */
const commands: string[][] = []

/** What each terminal helper that was started got on its stdin */
const helpers: unknown[][] = []

/** Set to make the next helper print these messages and end with a status */
let ending: { prints: unknown[]; status: number } | undefined

/** Set to make the next helper a real process, which never reads its stdin */
let isDeaf = false

/** Set to replace the command that hangs up a shell */
let hangUp: (() => unknown) | undefined

beforeAll(() => {
  fakes = createFakes()
  for (const [key, value] of Object.entries(fakes.env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
  setState(fakes, { runs: [runJson("run-a")] })
  refreshRuns()

  // The helper is a Go program that the tests of this component do not build
  const isHelper = (path: unknown) => String(path).endsWith("/pty-proxy")
  mock.module("fs", () => ({
    ...realFs,
    existsSync: (path: string) => isHelper(path) || realFs.existsSync(path),
  }))
  const spawn = Bun.spawn
  spawnSpy = spyOn(Bun, "spawn").mockImplementation(((
    options: { cmd: string[] },
    ...rest: unknown[]
  ) => {
    const words = options.cmd.slice(options.cmd.lastIndexOf("--") + 1)
    if (!isHelper(options.cmd?.[0])) {
      // This machine is the container
      const inContainer = options.cmd.includes("exec") && words[0] === "sh"
      if (inContainer && hangUp) return hangUp()
      return (spawn as (...args: unknown[]) => unknown)(
        inContainer ? { ...options, cmd: words } : options,
        ...rest
      )
    }
    commands.push(words)
    if (isDeaf) {
      return (spawn as (...args: unknown[]) => unknown)({
        ...options,
        cmd: ["sleep", "60"],
      })
    }
    const got: unknown[] = []
    helpers.push(got)
    const printed = ending?.prints.map((m) => JSON.stringify(m) + "\n").join("")
    return {
      pid: undefined,
      exitCode: ending?.status ?? null,
      stdin: {
        write: (line: Uint8Array) =>
          got.push(JSON.parse(new TextDecoder().decode(line))),
      },
      stdout: ending ? new Response(printed).body : new ReadableStream(),
      stderr: new ReadableStream(),
      exited: ending ? Promise.resolve(ending.status) : new Promise(() => {}),
      kill: () => {},
    }
  }) as unknown as typeof Bun.spawn)
})

afterAll(() => {
  spawnSpy.mockRestore()
  mock.module("fs", () => realFs)
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  fs.rmSync(fakes.dir, { recursive: true, force: true })
})

beforeEach(() => {
  commands.length = 0
  helpers.length = 0
  ending = undefined
  isDeaf = false
  hangUp = undefined
})

function client() {
  const sent: unknown[] = []
  const ws = {
    readyState: WebSocket.OPEN as number,
    send: (data: string) => sent.push(JSON.parse(data)),
    close: () => {},
  }
  return { ws, sent, socket: ws as unknown as ServerWebSocket<unknown> }
}

test("a terminal closed while it opens starts nothing", async () => {
  const { ws, socket } = client()
  const opening = createPTYSession("run-a", socket)
  ws.readyState = WebSocket.CLOSED
  handleClose(socket)
  expect(await opening).toBeNull()
  expect(helpers).toEqual([])
})

test("the shell gets what the client sent while it was starting", async () => {
  const { socket } = client()
  const resize = { type: "resize", cols: 132, rows: 40 }
  const input = { type: "input", data: "ls\n" }
  const opening = createPTYSession("run-a", socket)
  handleMessage(socket, JSON.stringify(resize))
  handleMessage(socket, JSON.stringify(input))
  await opening
  expect(helpers).toEqual([[resize, input]])

  const later = { type: "input", data: "pwd\n" }
  handleMessage(socket, JSON.stringify(later))
  expect(helpers).toEqual([[resize, input, later]])
  handleClose(socket)
})

test("the client hears once that the shell ended, with the shell's code", async () => {
  const { sent, socket } = client()
  ending = { prints: [{ type: "exit", code: 130 }], status: 0 }
  await createPTYSession("run-a", socket)
  await Bun.sleep(10)
  expect(sent).toEqual([{ type: "exit", code: 130 }])
})

test("the client hears of a helper that ended before its shell", async () => {
  const { sent, socket } = client()
  ending = { prints: [{ type: "output", data: "$ " }], status: 137 }
  await createPTYSession("run-a", socket)
  await Bun.sleep(10)
  expect(sent).toEqual([
    { type: "output", data: "$ " },
    { type: "exit", code: 137 },
  ])
})

test("a terminal closed with input on its way does not end the server", async () => {
  const { socket } = client()
  isDeaf = true
  const session = await createPTYSession("run-a", socket)
  // More than a pipe holds
  const data = "x".repeat(1_000_000)
  handleMessage(socket, JSON.stringify({ type: "input", data }))
  handleMessage(socket, JSON.stringify({ type: "resize", cols: 90, rows: 30 }))
  const failures: unknown[] = []
  const note = (error: unknown) => void failures.push(error)
  process.on("unhandledRejection", note)
  try {
    await Bun.sleep(50)
    handleClose(socket)
    await session!.process.exited
    await Bun.sleep(50)
    expect(failures).toEqual([])
  } finally {
    process.off("unhandledRejection", note)
  }
})

test("a hang-up that never ends does not keep the server from stopping", async () => {
  const { socket } = client()
  await createPTYSession("run-a", socket)
  // Its child holds the output open, also once it was told to end
  hangUp = () => ({
    stdout: new ReadableStream(),
    stderr: new ReadableStream(),
    exited: new Promise(() => {}),
    kill: () => {},
  })
  jest.useFakeTimers()
  try {
    let isDown = false
    void shutdownAllSessions().then(() => (isDown = true))
    jest.advanceTimersByTime(5000)
    for (let i = 0; i < 10; i++) await Promise.resolve()
    expect(isDown).toBe(true)
  } finally {
    jest.useRealTimers()
  }
})

test("a hang-up that fails is logged", async () => {
  const { socket } = client()
  await createPTYSession("run-a", socket)
  hangUp = () => ({
    stdout: new Response("").body,
    stderr: new Response("no such container\n").body,
    exited: Promise.resolve(1),
    kill: () => {},
  })
  const error = spyOn(console, "error").mockImplementation(() => {})
  try {
    await shutdownAllSessions()
    expect(error.mock.calls.flat().join(" ")).toContain("no such container")
  } finally {
    error.mockRestore()
  }
})

describe.skipIf(process.platform !== "linux")("what runs in a shell", () => {
  /** A terminal, and a process in its shell */
  async function terminal() {
    const { socket } = client()
    await createPTYSession("run-a", socket, 80, 24, ["sleep", "60"])
    const running = Bun.spawn({ cmd: commands.at(-1)! })
    // The process is found by its environment, which it has only once `env`
    // has started it
    const environment = `/proc/${running.pid}/environ`
    while (!fs.readFileSync(environment, "utf8").includes("SSEBENCH_TERMINAL_"))
      await Bun.sleep(5)
    return { socket, running }
  }

  test("ends with its terminal, and no other does", async () => {
    const closed = await terminal()
    const open = await terminal()
    handleClose(closed.socket)
    await closed.running.exited
    expect(closed.running.signalCode).toBe("SIGHUP")
    expect(open.running.exitCode).toBeNull()
    handleClose(open.socket)
    await open.running.exited
  })

  test("ends with the server", async () => {
    const { running } = await terminal()
    await shutdownAllSessions()
    await running.exited
    expect(running.signalCode).toBe("SIGHUP")
  })
})
