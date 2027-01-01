import { describe, expect, test } from "bun:test"
import { act } from "react"
import { FakeWebSocket, installDom, renderHook } from "../testing/dom"
import { useSDKWebSocket } from "./useSDKWebSocket"

installDom()

const entry = (seq: number) => ({
  type: "message",
  seq,
  ts: "2026-01-01T00:00:00Z",
  role: "assistant",
  content: `entry ${seq}`,
})

/** The server's answer to a new client: the whole dialog so far */
function replay(ws: FakeWebSocket, lastSeq: number) {
  ws.accept()
  ws.receive({ type: "status", status: "ready" })
  ws.receive({
    type: "dialog",
    entries: Array.from({ length: lastSeq + 1 }, (_, seq) => entry(seq)),
    lastSeq,
  })
}

async function watch(containerId: string) {
  const hook = await renderHook(useSDKWebSocket, containerId)
  await act(async () => replay(FakeWebSocket.all[0], 1))
  return hook
}

const seqs = (state: ReturnType<typeof useSDKWebSocket>) =>
  state.dialogEntries.map((e) => e.seq)

describe("the live view of a run", () => {
  test("Refresh opens a new socket that goes on delivering", async () => {
    const hook = await watch("run-a")

    await act(async () => hook.current().reconnect())
    expect(FakeWebSocket.live).toHaveLength(1)
    const [ws] = FakeWebSocket.live
    await act(async () => replay(ws, 2))
    await act(async () =>
      ws.receive({ type: "dialog", entries: [entry(3)], lastSeq: 3 })
    )

    expect(hook.current().status).toBe("ready")
    expect(seqs(hook.current())).toEqual([0, 1, 2, 3])
  })

  test.each([1000, 1006])(
    "a connection the server ends with %d comes back by itself",
    async (code) => {
      const hook = await watch("run-a")

      await act(async () => FakeWebSocket.all[0].finish(code))
      expect(seqs(hook.current())).toEqual([0, 1])
      await act(() => Bun.sleep(1100))

      expect(FakeWebSocket.live).toHaveLength(1)
      await act(async () => replay(FakeWebSocket.live[0], 2))
      expect(seqs(hook.current())).toEqual([0, 1, 2])
    }
  )

  test("a retry left over from one run does not reconnect the next", async () => {
    const hook = await watch("run-a")
    await act(async () => FakeWebSocket.all[0].finish(1006))

    await hook.rerender("run-b")
    await act(() => Bun.sleep(1100))

    expect(FakeWebSocket.all).toHaveLength(2)
    expect(FakeWebSocket.live.map((ws) => ws.url)).toEqual([
      "ws://localhost/api/containers/run-b/sdk-ws",
    ])
  })

  test("leaving a run closes a socket that is still connecting", async () => {
    const hook = await renderHook(useSDKWebSocket, "run-a")
    await hook.rerender("run-b")
    expect(FakeWebSocket.live.map((ws) => ws.url)).toEqual([
      "ws://localhost/api/containers/run-b/sdk-ws",
    ])
  })
})
