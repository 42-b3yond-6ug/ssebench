import { expect, test } from "bun:test"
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
