import { expect, test } from "bun:test"
import { randomBytes } from "node:crypto"
import { connect } from "node:net"
import { join } from "node:path"
import { keepAlive } from "./keepAlive"

/** The opcode of a ping, in the first byte of its frame */
const PING = 0x89

test("an open WebSocket that is silent gets pings", async () => {
  const sockets = keepAlive<undefined>(20)
  using server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch: (request, srv) =>
      srv.upgrade(request) ? undefined : new Response(null, { status: 400 }),
    websocket: {
      open: sockets.add,
      pong: sockets.answered,
      close: sockets.remove,
      message: () => {},
    },
  })

  // A browser's WebSocket does not show the pings that it answers
  const client = connect(Number(server.port), "127.0.0.1")
  const frames: number[] = []
  const pinged = new Promise<void>((resolve) => {
    let upgraded = false
    client.on("data", (data) => {
      if (upgraded) frames.push(Number(data[0]))
      upgraded = true
      if (frames.length === 2) resolve()
    })
  })
  client.write(
    [
      "GET / HTTP/1.1",
      "Host: 127.0.0.1",
      "Upgrade: websocket",
      "Connection: Upgrade",
      `Sec-WebSocket-Key: ${randomBytes(16).toString("base64")}`,
      "Sec-WebSocket-Version: 13",
      "\r\n",
    ].join("\r\n")
  )
  await pinged
  client.destroy()
  expect(frames).toEqual([PING, PING])
})

test("the server ends a client that answers no ping for over two minutes, and no other", async () => {
  // Bun starts the server only when its file is the entry point
  const script = `
    console.log = console.error = () => {}
    const { setInterval } = globalThis
    globalThis.setInterval = (run, ms) => setInterval(run, ms / 1000)
    const { websocket } = (await import(${JSON.stringify(join(import.meta.dir, "index.ts"))})).default
    const client = (answers, buffered = () => 0) => {
      const ws = {
        pings: 0,
        isEnded: false,
        data: { type: "container-logs" },
        close() {},
        getBufferedAmount: buffered,
        ping() {
          ws.pings++
          if (answers) websocket.pong?.(ws, Buffer.alloc(0))
        },
        terminate() {
          ws.isEnded = true
          websocket.close(ws)
        },
      }
      void websocket.open(ws)
      return ws
    }
    const [gone, alive] = [client(false), client(true)]
    // Its answers wait behind what it is still getting, or is not
    let left = 1000
    const slow = client(false, () => left--)
    const stuck = client(false, () => 1000)
    while (alive.pings < 10) await Bun.sleep(5)
    await Bun.write(Bun.stdout, JSON.stringify({ gone, alive, slow, stuck }))
    process.exit(0)`
  const proc = Bun.spawn({
    cmd: [process.execPath, "-e", script],
    env: { PATH: process.env.PATH, PTY_ENABLE_CLEANUP: "false" },
    stdout: "pipe",
    stderr: "inherit",
  })
  const { gone, alive, slow, stuck } = (await new Response(
    proc.stdout
  ).json()) as Record<string, { pings: number; isEnded: boolean }>
  expect(alive.isEnded).toBe(false)
  expect(gone.isEnded).toBe(true)
  expect(slow.isEnded).toBe(false)
  expect(stuck.isEnded).toBe(true)
  // One ping every 45 seconds, and the first may come as soon as it is gone
  expect(gone.pings * 45).toBeGreaterThan(120)
  expect(gone.pings * 45).toBeLessThan(180)
})
