import { afterAll, beforeAll, expect, test } from "bun:test"
import { rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import type { ServerWebSocket } from "bun"
import { startContainerLogStream } from "./containerLogs"
import { refreshRuns } from "./runner"
import { createFakes, runJson, setState, type Fakes } from "./testing"

let fakes: Fakes
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
  fakes = createFakes()
  // A CLI whose log output arrives in pieces that end anywhere
  const cli = join(fakes.dir, "cli.ts")
  writeFileSync(
    cli,
    `if (process.argv.includes("logs")) {
  const bytes = Buffer.from("hello world\\n\\nsize \u2500 ok\\nlast")
  const cut = bytes.indexOf(0xe2) + 1
  for (const part of [bytes.subarray(0, 6), bytes.subarray(6, cut), bytes.subarray(cut)]) {
    process.stdout.write(part)
    await Bun.sleep(100)
  }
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
  setState(fakes, { runs: [runJson("run-a")] })
  refreshRuns()
})

afterAll(() => {
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

test("a log line stays whole, however it arrives", async () => {
  const lines: unknown[] = []
  await new Promise<void>((resolve) => {
    const ws = {
      readyState: WebSocket.OPEN,
      send: (json: string) => {
        const { type, data } = JSON.parse(json) as Record<string, unknown>
        if (type === "log") lines.push(data)
        if (type === "end") setTimeout(resolve, 100)
      },
    } as unknown as ServerWebSocket<unknown>
    void startContainerLogStream("run-a", ws)
  })
  expect(lines).toEqual(["hello world", "size \u2500 ok", "last"])
})
