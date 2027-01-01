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

test("a client may be silent for two minutes before its terminal ends", async () => {
  // Bun starts the server only when its file is the entry point
  const script = `
    const { websocket } = (await import(${JSON.stringify(join(import.meta.dir, "index.ts"))})).default
    // Bun's own default, in seconds
    await Bun.write(Bun.stderr, String(websocket.idleTimeout ?? 120))
    process.exit(0)`
  const proc = Bun.spawn({
    cmd: [process.execPath, "-e", script],
    env: { PATH: process.env.PATH },
    stdout: "ignore",
    stderr: "pipe",
  })
  const limit = await new Response(proc.stderr).text()
  expect(Number(limit)).toBeGreaterThanOrEqual(120)
})
