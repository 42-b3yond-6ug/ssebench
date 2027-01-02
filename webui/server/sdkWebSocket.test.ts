import {
  afterAll,
  afterEach,
  beforeAll,
  expect,
  setSystemTime,
  spyOn,
  test,
} from "bun:test"
import { mkdirSync, rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import type { ServerWebSocket } from "bun"
import * as runner from "./runner"
import { listRuns, refreshRuns } from "./runner"
import { startSDKConnection, stopSDKConnection } from "./sdkWebSocket"
import {
  createFakes,
  invocations,
  runJson,
  setState,
  type Fakes,
} from "./testing"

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

afterEach(() => {
  setSystemTime()
})

interface Sent {
  type: string
  status?: string
  changesPending?: boolean
  diff?: string
}

function client() {
  const sent: Sent[] = []
  const ws = {
    send: (json: string) => sent.push(JSON.parse(json) as Sent),
  } as unknown as ServerWebSocket<unknown>
  return { sent, ws }
}

test("a run that has not started yet is waited for", async () => {
  setState(fakes, { runs: [runJson("run-new", { state: "created" })] })
  refreshRuns()
  const { sent, ws } = client()
  const connected = startSDKConnection("run-new", ws)
  while (sent.length < 2) await Bun.sleep(10)
  expect(sent.map((m) => m.status)).toEqual(["connecting", "connecting"])

  using daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () => Response.json({ diff: "", files: [], entries: [] }),
  })
  setState(fakes, {
    runs: [runJson("run-new")],
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
  })
  refreshRuns()
  await connected
  stopSDKConnection("run-new", ws)
  expect(sent.map((m) => m.status)).toContain("ready")
}, 20_000)

test("a daemon that takes long to start is still found soon after", async () => {
  setState(fakes, { runs: [runJson("run-slow", { state: "created" })] })
  refreshRuns()
  const waits: number[] = []
  const later = globalThis.setTimeout
  const timers = spyOn(globalThis, "setTimeout").mockImplementation(((
    callback: () => void,
    ms: number
  ) => {
    // Only the time limit of the CLI is longer than a wait
    if (ms > 30_000) return later(callback, ms)
    waits.push(ms)
    return later(callback, 0)
  }) as typeof setTimeout)
  try {
    const { ws } = client()
    const connected = startSDKConnection("run-slow", ws)
    while (waits.length < 6) await Bun.sleep(10)
    stopSDKConnection("run-slow", ws)
    await connected
  } finally {
    timers.mockRestore()
  }
  expect(Math.max(...waits)).toBeLessThanOrEqual(3000)
}, 20_000)

test("a run whose container cannot start shows its grade", async () => {
  const dir = join(fakes.dir, "results", "run-stuck")
  mkdirSync(dir, { recursive: true })
  // Docker leaves such a container `created` for good
  const run = { state: "created", results_dir: dir }
  setState(fakes, { runs: [runJson("run-stuck", run)] })
  refreshRuns()
  const { sent, ws } = client()
  const connected = startSDKConnection("run-stuck", ws)
  while (sent.length < 2) await Bun.sleep(10)

  // The CLI writes the error grade, and the summary last
  writeFileSync(
    join(dir, "result.json"),
    JSON.stringify({ patch_result: { status: "error" }, runtime_result: {} })
  )
  writeFileSync(join(dir, "summary.json"), "{}")
  // The next look at the run comes after a second
  await Promise.race([connected, Bun.sleep(5000)])
  stopSDKConnection("run-stuck", ws)
  expect(sent.map((m) => m.status)).toContain("ready")
  expect(JSON.stringify(sent.find((m) => m.type === "result"))).toContain(
    '"error"'
  )
}, 20_000)

test("a run that ends before its daemon answers shows what it left", async () => {
  const dir = join(fakes.dir, "results", "run-a")
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, "final.patch"), "")
  setState(fakes, { runs: [runJson("run-a", { results_dir: dir })] })
  refreshRuns()

  const { sent, ws } = client()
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
  const kinds = sent.slice(-3).map((m) => m.status ?? m.type)
  expect(kinds).toEqual(["files", "diff", "ready"])
}, 20_000)

test("a run that is over is ready only once all of it has been sent", async () => {
  const dir = join(fakes.dir, "results", "run-graded")
  mkdirSync(join(dir, "archive"), { recursive: true })
  writeFileSync(join(dir, "final.patch"), "diff --git a/a.c b/a.c\n")
  writeFileSync(
    join(dir, "archive", "dialog.jsonl"),
    JSON.stringify({ type: "message", seq: 0, content: "Done" }) + "\n"
  )
  writeFileSync(
    join(dir, "result.json"),
    JSON.stringify({ patch_result: { status: "passed" }, runtime_result: {} })
  )
  writeFileSync(join(dir, "summary.json"), "{}")
  const run = { state: "exited", results_dir: dir }
  setState(fakes, { runs: [runJson("run-graded", run)] })
  refreshRuns()

  // The second client gets what the server kept for the first
  const [first, second] = [client(), client()]
  await startSDKConnection("run-graded", first.ws)
  await startSDKConnection("run-graded", second.ws)
  stopSDKConnection("run-graded", first.ws)
  stopSDKConnection("run-graded", second.ws)

  const all = ["files", "diff", "dialog", "result", "ready"]
  const order = (sent: Sent[]) => sent.map((m) => m.status ?? m.type)
  expect(order(first.sent)).toEqual(["connecting", ...all])
  expect(order(second.sent)).toEqual(all)
})

test("files that come after the end of a run are shown", async () => {
  const dir = join(fakes.dir, "results", "run-late")
  mkdirSync(dir, { recursive: true })
  setState(fakes, {
    runs: [runJson("run-late", { state: "exited", results_dir: dir })],
  })
  refreshRuns()
  const { sent, ws } = client()
  await startSDKConnection("run-late", ws)
  expect(sent.map((m) => m.status)).toEqual(["connecting", "ready"])

  const diff = "diff --git a/a.c b/a.c\n"
  writeFileSync(join(dir, "final.patch"), diff)
  const deadline = Date.now() + 10_000
  while (Date.now() < deadline && !sent.some((m) => m.diff === diff)) {
    await Bun.sleep(50)
  }
  stopSDKConnection("run-late", ws)
  expect(sent.at(-1)).toEqual({ type: "diff", diff })
}, 20_000)

test("a run last seen running is listed and located at the same time", async () => {
  const daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () => Response.json({}),
  })
  setState(fakes, {
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
    runs: [runJson("run-both", { results_dir: fakes.dir })],
  })
  refreshRuns()
  await listRuns()
  await Bun.sleep(1600) // longer than a listing is shared

  // A CLI that lists the runs only once it is asked for the address too
  const asked = join(fakes.dir, "asked")
  const cli = join(fakes.dir, "cli.sh")
  writeFileSync(
    cli,
    `case "$2" in
endpoint) touch '${asked}' ;;
list) n=0; until [ -e '${asked}' ]; do n=$((n + 1)); [ $n -lt 200 ] || exit 1; sleep 0.05; done ;;
esac
exec ${fakes.env.SSEBENCH_CLI} "$@"
`
  )
  process.env.SSEBENCH_CLI = `sh ${cli}`
  writeFileSync(fakes.callsLog, "")
  const { sent, ws } = client()
  try {
    await startSDKConnection("run-both", ws)
  } finally {
    stopSDKConnection("run-both", ws)
    process.env.SSEBENCH_CLI = fakes.env.SSEBENCH_CLI
    await daemon.stop(true)
  }
  expect(sent.map((m) => m.status)).toContain("ready")
  const calls = (await invocations(fakes.callsLog)).map((argv) => argv[1])
  expect(calls.sort()).toEqual(["endpoint", "list"])
}, 20_000)

test("nobody asks where a run is that was last seen stopped", async () => {
  setState(fakes, {
    runs: [runJson("run-over", { state: "exited", results_dir: fakes.dir })],
  })
  refreshRuns()
  await listRuns()
  const asked = spyOn(runner, "getSDKUrl")
  const { ws } = client()
  await startSDKConnection("run-over", ws)
  stopSDKConnection("run-over", ws)
  expect(asked).not.toHaveBeenCalled()
  asked.mockRestore()
}, 20_000)

test("the dialog does not wait for the daemon's first look at the changes", async () => {
  const diff = "diff --git a/a.c b/a.c\n"
  const begun = Promise.withResolvers<void>()
  const looked = Promise.withResolvers<void>()
  const answers: Record<string, unknown> = {
    "/agent/dialog": { entries: [{ seq: 0, type: "message" }] },
    "/files": { files: [{ path: "a.c" }] },
    "/diff": { diff },
  }
  const daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: async (request) => {
      const { pathname } = new URL(request.url)
      if (pathname === "/files" || pathname === "/diff") await looked.promise
      else if (pathname === "/project") await begun.promise
      return Response.json(answers[pathname] ?? {})
    },
  })
  setState(fakes, {
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
    runs: [runJson("run-large", { results_dir: fakes.dir })],
  })
  refreshRuns()

  const first = client()
  const connected = startSDKConnection("run-large", first.ws)
  const kinds = (sent: Sent[]) => sent.map((m) => m.type)
  // One client joins before the daemon has answered anything, one after the dialog
  const early = client()
  while (!early.sent.some((m) => m.status === "ready")) {
    stopSDKConnection("run-large", early.ws)
    early.sent.length = 0
    await startSDKConnection("run-large", early.ws)
    await Bun.sleep(10)
  }
  begun.resolve()
  while (!kinds(first.sent).includes("dialog")) await Bun.sleep(10)
  const second = client()
  await startSDKConnection("run-large", second.ws)
  for (const { sent } of [first, early, second]) {
    expect(sent.find((m) => m.status === "ready")?.changesPending).toBe(true)
    expect(kinds(sent)).toContain("dialog")
    expect(kinds(sent)).not.toContain("diff")
  }

  looked.resolve()
  await connected
  const third = client()
  await startSDKConnection("run-large", third.ws)
  for (const { ws } of [first, early, second, third]) {
    stopSDKConnection("run-large", ws)
  }
  await daemon.stop(true)
  for (const { sent } of [first, early, second, third]) {
    expect(sent.filter((m) => m.type === "diff")).toEqual([
      { type: "diff", diff },
    ])
  }
  expect(third.sent.at(-1)?.changesPending).toBe(false)
}, 20_000)

/** A run whose daemon tells the changes only as `look` does */
async function watchBlind(id: string, look: () => Response) {
  const dir = join(fakes.dir, "results", id)
  mkdirSync(dir, { recursive: true })
  const daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: (request) =>
      /files|diff/.test(request.url) ? look() : Response.json({}),
  })
  setState(fakes, {
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
    runs: [runJson(id, { results_dir: dir })],
  })
  refreshRuns()
  const { sent, ws } = client()
  await startSDKConnection(id, ws)
  expect(sent.at(-1)?.type).not.toBe("diff")
  expect(sent.findLast((m) => m.status)?.changesPending).toBe(true)
  return { dir, daemon, sent, ws }
}
const failed = () => new Response("not yet", { status: 500 })

test("changes that the daemon cannot tell at first are waited for", async () => {
  // The first data and the first poll ask for the files and for the diff
  let looks = 0
  const { daemon, sent, ws } = await watchBlind("run-blind", () =>
    ++looks <= 4 ? failed() : Response.json({ files: [], diff: "" })
  )
  while (!sent.some((m) => m.type === "diff")) await Bun.sleep(20)
  stopSDKConnection("run-blind", ws)
  await daemon.stop(true)
  expect(sent.at(-1)).toEqual({ type: "diff", diff: "" })
}, 20_000)

test("changes that the daemon never tells are not waited for without end", async () => {
  const { daemon, sent, ws } = await watchBlind("run-mute", failed)
  setSystemTime(Date.now() + 31_000)
  while (sent.at(-1)?.changesPending !== false) await Bun.sleep(20)
  stopSDKConnection("run-mute", ws)
  await daemon.stop(true)
}, 20_000)

test("a first look that breaks off does not leave the view waiting", async () => {
  using daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: () => Response.json({ entries: [null] }),
  })
  setState(fakes, {
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
    runs: [runJson("run-broken")],
  })
  refreshRuns()
  const { sent, ws } = client()
  await startSDKConnection("run-broken", ws)
  stopSDKConnection("run-broken", ws)
  const pending = sent.filter((m) => m.status === "ready")
  expect(pending.map((m) => m.changesPending)).toEqual([true, false])
}, 20_000)

test("a run that ends before its changes are known is not waited for", async () => {
  const { dir, daemon, sent, ws } = await watchBlind("run-short", failed)
  await daemon.stop(true)
  writeFileSync(join(dir, "final.patch"), "")
  setState(fakes, {
    runs: [runJson("run-short", { state: "exited", results_dir: dir })],
  })
  const pending = () => sent.findLast((m) => m.status)?.changesPending
  while (pending()) await Bun.sleep(20)
  const late = client()
  await startSDKConnection("run-short", late.ws)
  stopSDKConnection("run-short", ws)
  stopSDKConnection("run-short", late.ws)
  expect(late.sent.some((m) => m.changesPending)).toBe(false)
}, 20_000)

test("a dialog of very many entries is asked for and kept once", async () => {
  // More than a JavaScript call may have arguments.
  const count = 1_100_000
  const line = (seq: number | string) => `{"seq":${seq}}`
  const all = Array.from({ length: count }, (_, seq) => line(seq)).join(",")
  // JavaScript rounds this number down.
  const rounded = line("9007199254740993")
  const asked: (string | null)[] = []
  using daemon = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: (req) => {
      const { pathname, searchParams } = new URL(req.url)
      if (pathname !== "/agent/dialog")
        return Response.json({ diff: "", files: [] })
      asked.push(searchParams.get("since"))
      const entries = asked.length === 1 ? all : rounded
      return new Response(`{"entries":[${entries}]}`)
    },
  })
  setState(fakes, {
    runs: [runJson("run-long")],
    endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
  })
  refreshRuns()
  const sizes: number[] = []
  const ws = {
    send: (json: string) => {
      const message = JSON.parse(json) as Sent & { entries?: unknown[] }
      if (message.type === "dialog") sizes.push(message.entries?.length ?? 0)
    },
  } as unknown as ServerWebSocket<unknown>
  await startSDKConnection("run-long", ws)
  while (asked.length < 4) await Bun.sleep(50)
  stopSDKConnection("run-long", ws)

  expect(asked.slice(0, 2)).toEqual([null, `${count - 1}`])
  expect(sizes).toEqual([count, 1])
}, 30_000)
