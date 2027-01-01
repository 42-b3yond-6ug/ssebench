import { afterEach, beforeEach, describe, expect, jest, test } from "bun:test"
import { act } from "react"
import { FakeWebSocket, installDom, renderHook } from "../testing/dom"
import { useContainerLogs } from "./useContainerLogs"

installDom()

test("another run's logs start without those of the run before", async () => {
  const hook = await renderHook(useContainerLogs, "run-a")
  const [first] = FakeWebSocket.all
  // Still connecting when the user moves on
  await hook.rerender("run-b")
  const [second] = FakeWebSocket.live
  await act(async () => {
    first.accept()
    first.receive({ type: "log", data: "line of run-a" })
    second.accept()
    second.receive({ type: "log", data: "line of run-b" })
  })
  expect(hook.current().logs).toEqual(["line of run-b"])
  expect(FakeWebSocket.all.length).toBe(2)
})

const log = (ws: FakeWebSocket, ...lines: string[]) =>
  act(async () => lines.forEach((data) => ws.receive({ type: "log", data })))

/** Lets the time pass until the next connection */
async function reconnected(): Promise<FakeWebSocket> {
  await act(async () => void jest.advanceTimersByTime(30000))
  const [ws] = FakeWebSocket.live
  await act(async () => ws.accept())
  return ws
}

describe("a connection that drops", () => {
  beforeEach(() => void jest.useFakeTimers())
  afterEach(() => void jest.useRealTimers())

  test("comes back, and brings what was missed without a gap", async () => {
    const hook = await renderHook(useContainerLogs, "run-a")
    const [first] = FakeWebSocket.all
    await act(async () => first.accept())
    await log(first, "one", "two")
    // The server stops: its own end of the stream, then the connection's
    await act(async () => {
      first.receive({ type: "end", data: { exitCode: 143 } })
      first.finish(1006)
    })
    expect(hook.current().isConnected).toBe(false)

    const second = await reconnected()
    await log(second, "one")
    expect(hook.current().logs).toEqual(["one", "two"])
    await log(second, "two", "three")
    expect(hook.current().logs).toEqual(["one", "two", "three"])
    expect(hook.current().isConnected).toBe(true)
  })

  test("comes back when the new server does not know the run yet", async () => {
    const hook = await renderHook(useContainerLogs, "run-a")
    const [first] = FakeWebSocket.all
    await act(async () => first.accept())
    await log(first, "one")
    await act(async () => first.finish(1006))
    const second = await reconnected()
    await act(async () =>
      second.receive({ type: "error", data: { error: "Run not found" } })
    )
    const third = await reconnected()
    expect(third).not.toBe(second)
    await log(third, "one", "two")
    expect(hook.current().logs).toEqual(["one", "two"])
    expect(hook.current().error).toBeNull()
  })

  test("stays closed when the log is complete", async () => {
    const hook = await renderHook(useContainerLogs, "run-a")
    const [first] = FakeWebSocket.all
    await act(async () => first.accept())
    await log(first, "one")
    await act(async () => {
      first.receive({ type: "end", data: { exitCode: 0 } })
      first.finish(1006)
    })
    await act(async () => void jest.advanceTimersByTime(60000))
    expect(FakeWebSocket.all.length).toBe(1)
    expect(hook.current().logs).toEqual(["one"])
    expect(hook.current().isConnected).toBe(true)
  })

  test("is made again when the log command fails", async () => {
    const hook = await renderHook(useContainerLogs, "run-a")
    const [first] = FakeWebSocket.all
    await act(async () => first.accept())
    await log(first, "one")
    // The server is well and keeps the connection open
    await act(async () => first.receive({ type: "end", data: { exitCode: 1 } }))
    const second = await reconnected()
    expect(second).not.toBe(first)
    await log(second, "one", "two")
    expect(hook.current().logs).toEqual(["one", "two"])
  })

  test("is made again when the run had no line yet", async () => {
    const hook = await renderHook(useContainerLogs, "run-a")
    const [first] = FakeWebSocket.all
    await act(async () => first.accept())
    await act(async () =>
      first.receive({ type: "error", data: { error: "Run not found" } })
    )
    expect(hook.current().error).toBe("Run not found")
    const second = await reconnected()
    expect(second).not.toBe(first)
    await log(second, "one")
    expect(hook.current().logs).toEqual(["one"])
    expect(hook.current().error).toBeNull()
  })

  test("is not made every second when the command fails each time", async () => {
    await renderHook(useContainerLogs, "run-a")
    for (let seconds = 0; seconds < 120; seconds++) {
      const [ws] = FakeWebSocket.live
      if (ws) {
        await act(async () => ws.accept())
        // Its complaint arrives as a line
        await log(ws, "Could not read the logs")
        await act(async () =>
          ws.receive({ type: "end", data: { exitCode: 1 } })
        )
      }
      await act(async () => void jest.advanceTimersByTime(1000))
    }
    expect(FakeWebSocket.all.length).toBeGreaterThan(3)
    expect(FakeWebSocket.all.length).toBeLessThan(12)
  })
})
