import {
  afterAll,
  beforeAll,
  beforeEach,
  expect,
  mock,
  spyOn,
  test,
} from "bun:test"
import * as fs from "fs"
import type { ServerWebSocket } from "bun"
import { createPTYSession, handleClose, handleMessage } from "./pty"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
let spawnSpy: { mockRestore: () => void }
const savedEnv: Record<string, string | undefined> = {}
const realFs = { ...fs }

/** What each terminal helper that was started got on its stdin */
const helpers: unknown[][] = []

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
    if (!isHelper(options.cmd?.[0])) {
      return (spawn as (...args: unknown[]) => unknown)(options, ...rest)
    }
    const got: unknown[] = []
    helpers.push(got)
    return {
      pid: undefined,
      stdin: {
        write: (line: Uint8Array) =>
          got.push(JSON.parse(new TextDecoder().decode(line))),
      },
      stdout: new ReadableStream(),
      stderr: new ReadableStream(),
      exited: new Promise(() => {}),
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
  helpers.length = 0
})

function client() {
  const ws = { readyState: WebSocket.OPEN as number, send: () => {} }
  return { ws, socket: ws as unknown as ServerWebSocket<unknown> }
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
