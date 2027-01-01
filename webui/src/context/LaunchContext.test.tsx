import { describe, expect, test } from "bun:test"
import { act } from "react"
import { FakeWebSocket, installDom, render } from "../testing/dom"
import type { LaunchStatus } from "../types/launch"
import { LaunchProvider } from "./LaunchContext"
import { useLaunchContext, type LaunchContextValue } from "./useLaunchContext"

installDom()

const status = (launch_id: string): LaunchStatus => ({
  launch_id,
  status: "launching",
  command: "",
  taskId: `task-of-${launch_id}`,
  startTime: "2026-01-01T00:00:00Z",
})

describe("the launches after a reconnect", () => {
  test("are those the server has, with each log line once", async () => {
    const seen: LaunchContextValue[] = []
    function Probe() {
      seen.push(useLaunchContext())
      return null
    }
    await render(
      <LaunchProvider>
        <Probe />
      </LaunchProvider>
    )
    /** The server's answer to a client that connects */
    const replay = (...ids: string[]) =>
      act(async () => {
        const ws = FakeWebSocket.live[0]
        ws.accept()
        ws.receive({ type: "snapshot", launch_ids: ids })
        for (const launch_id of ids) {
          ws.receive({ type: "status", launch_id, data: status(launch_id) })
          ws.receive({ type: "log", launch_id, data: "line 1" })
          ws.receive({ type: "log", launch_id, data: "line 2" })
        }
      })
    await replay("a", "b")
    const before = seen.length

    const realSetTimeout = globalThis.setTimeout
    globalThis.setTimeout = ((run: () => void) =>
      realSetTimeout(run, 0)) as typeof setTimeout
    await act(async () => {
      FakeWebSocket.live[0].finish(1006)
      await Bun.sleep(5)
    })
    globalThis.setTimeout = realSetTimeout
    await replay("b")

    const { allLaunches } = seen[seen.length - 1]
    expect(allLaunches.map((l) => l.status.launch_id)).toEqual(["b"])
    expect(allLaunches[0].logs).toEqual(["line 1", "line 2"])
    // A moment without launches would move the bottom panel to Logs again
    expect(seen.slice(before).every((value) => value.hasActiveLaunches)).toBe(
      true
    )
  })
})
