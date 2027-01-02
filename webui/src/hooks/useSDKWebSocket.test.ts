import { afterEach, beforeEach, describe, expect, jest, test } from "bun:test"
import { act, createElement } from "react"
import { AgentDialogContent } from "../components/layout/AgentPanel"
import { SDKDataProvider } from "../context/SDKDataContext"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../context/useContainers"
import { FakeWebSocket, installDom, render, renderHook } from "../testing/dom"
import { useContainerLogs } from "./useContainerLogs"
import { useSDKWebSocket } from "./useSDKWebSocket"

installDom()
beforeEach(() => void jest.useFakeTimers())
afterEach(() => void jest.useRealTimers())

/** Lets `ms` go by for the retries */
const pass = (ms: number) => act(async () => void jest.advanceTimersByTime(ms))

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
  ws.receive({ type: "status", status: "connecting" })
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
      await pass(1000)

      expect(FakeWebSocket.live).toHaveLength(1)
      await act(async () => replay(FakeWebSocket.live[0], 2))
      expect(seqs(hook.current())).toEqual([0, 1, 2])
    }
  )

  test("the changes count as loading until a diff has come, also over a break", async () => {
    const hook = await renderHook(useSDKWebSocket, "run-a")
    const join = (changesPending: boolean) =>
      act(async () => {
        const [ws] = FakeWebSocket.live
        ws.accept()
        ws.receive({ type: "status", status: "ready", changesPending })
      })
    const pending = () => hook.current().changesPending
    const again = () => act(async () => hook.current().reconnect())

    await join(true)
    expect(pending()).toBe(true)
    await again()
    await join(true)
    expect(pending()).toBe(true)

    const receive = (message: object) =>
      act(async () => FakeWebSocket.live[0].receive(message))
    await receive({ type: "status", status: "ready", changesPending: false })
    expect(pending()).toBe(false)
    await receive({ type: "diff", diff: "PATCH" })
    await again()
    await join(true)
    expect(pending()).toBe(false)
    expect(hook.current().diff).toBe("PATCH")
  })

  test("the changes of each run are waited for", async () => {
    const hook = await renderHook(useSDKWebSocket, "run-a")
    const join = () =>
      act(async () => {
        const [ws] = FakeWebSocket.live
        ws.accept()
        ws.receive({ type: "status", status: "ready", changesPending: true })
      })
    await join()
    await act(async () =>
      FakeWebSocket.live[0].receive({ type: "diff", diff: "PATCH" })
    )
    expect(hook.current().changesPending).toBe(false)

    await hook.rerender("run-b")
    await join()
    expect(hook.current().changesPending).toBe(true)
  })

  const panel = (activeContainer: unknown = null) =>
    render(
      createElement(
        ContainerContext.Provider,
        { value: { activeContainer } as ContainerContextValue },
        createElement(
          SDKDataProvider,
          { containerId: "run-a", children: null },
          createElement(AgentDialogContent)
        )
      )
    )
  const text = () => document.body.textContent

  test("a graded run never passes for one without a grade while it opens", async () => {
    await panel({ id: "run-a", status: "exited" })
    const [ws] = FakeWebSocket.all
    await act(async () => ws.accept())
    // In the order in which the server sends a run that is over
    for (const message of [
      { type: "status", status: "connecting" },
      { type: "files", files: [] },
      { type: "diff", diff: "" },
      { type: "dialog", entries: [entry(0)], lastSeq: 0 },
      {
        type: "result",
        result: { available: true, patch_result: { status: "passed" } },
      },
      { type: "status", status: "ready" },
    ]) {
      await act(async () => ws.receive(message))
      expect(text()).not.toContain("without a grade")
      expect(text()).not.toContain("No agent dialog recorded")
    }
    expect(text()).toContain("entry 0")
    expect(text()).toContain("Passed")
  })

  test("the dialog stays readable while the server is away", async () => {
    await panel()
    await act(async () => replay(FakeWebSocket.all[0], 1))
    expect(text()).toContain("Live")

    await act(async () => FakeWebSocket.all[0].finish(1000))
    await pass(1000)
    // The retry is refused, which a browser reports as an error and a close
    await act(async () => {
      FakeWebSocket.live[0].onerror?.()
      FakeWebSocket.live[0].finish(1006)
    })
    expect(text()).toContain("entry 1")
    expect(text()).toContain("Connection lost, reconnecting...")
    expect(text()).not.toContain("Live")

    await pass(2000)
    // The server is back, and looks for the run's daemon first
    await act(async () => {
      FakeWebSocket.live[0].accept()
      FakeWebSocket.live[0].receive({ type: "status", status: "connecting" })
    })
    expect(text()).toContain("entry 1")
    expect(text()).toContain("Connection lost, reconnecting...")
    await act(async () => replay(FakeWebSocket.live[0], 2))
    expect(text()).toContain("entry 2")
    expect(text()).toContain("Live")
  })

  test("a server that cannot find the run again is asked again", async () => {
    await panel()
    await act(async () => replay(FakeWebSocket.all[0], 1))
    await act(async () => FakeWebSocket.all[0].finish(1000))
    await pass(1000)
    const [ws] = FakeWebSocket.live
    await act(async () => {
      ws.accept()
      ws.receive({ type: "status", status: "connecting" })
      ws.receive({ type: "status", status: "error", error: "Run not found" })
    })
    // A browser reports the close a moment after close()
    await pass(1)
    expect(FakeWebSocket.live).toHaveLength(0)
    expect(text()).toContain("entry 1")
    expect(text()).not.toContain("Run not found")

    await pass(2000)
    await act(async () => replay(FakeWebSocket.live[0], 2))
    expect(text()).toContain("entry 2")
    expect(text()).toContain("Live")
  })

  test("a run that was never found says so", async () => {
    const hook = await renderHook(useSDKWebSocket, "run-a")
    const [ws] = FakeWebSocket.live
    await act(async () => {
      ws.accept()
      ws.receive({ type: "status", status: "connecting" })
      ws.receive({ type: "status", status: "error", error: "Run not found" })
    })
    expect(hook.current().error).toBe("Run not found")
    expect(FakeWebSocket.live).toEqual([ws])
  })

  test("a retry left over from one run does not reconnect the next", async () => {
    const hook = await watch("run-a")
    await act(async () => FakeWebSocket.all[0].finish(1006))

    await hook.rerender("run-b")
    await pass(1000)

    expect(FakeWebSocket.all).toHaveLength(2)
    expect(FakeWebSocket.live.map((ws) => ws.url)).toEqual([
      "ws://localhost/api/containers/run-b/sdk-ws",
    ])
  })

  test("its socket opens before those of the components in it", async () => {
    const Logs = () => {
      useContainerLogs("run-a")
      return null
    }
    const Run = () => {
      useSDKWebSocket("run-a")
      return createElement(Logs)
    }
    await render(createElement(Run))
    const paths = FakeWebSocket.all.map((ws) => ws.url.split("/").pop())
    expect(paths).toEqual(["sdk-ws", "logs-ws"])
  })

  test("leaving a run closes a socket that is still connecting", async () => {
    const hook = await renderHook(useSDKWebSocket, "run-a")
    await hook.rerender("run-b")
    expect(FakeWebSocket.live.map((ws) => ws.url)).toEqual([
      "ws://localhost/api/containers/run-b/sdk-ws",
    ])
  })
})
