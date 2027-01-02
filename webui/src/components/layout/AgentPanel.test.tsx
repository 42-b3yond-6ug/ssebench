import { expect, test } from "bun:test"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../../context/useContainers"
import {
  SDKDataContext,
  type SDKDataContextValue,
} from "../../context/useSDKDataContext"
import { installDom, render } from "../../testing/dom"
import type { DialogEntry } from "../../types/container"
import { AgentDialogContent } from "./AgentPanel"

installDom()

const panel = (status: string, dialogEntries: DialogEntry[]) => (
  <ContainerContext.Provider
    value={
      { activeContainer: { id: "run-a", status } } as ContainerContextValue
    }
  >
    <SDKDataContext.Provider value={{ dialogEntries } as SDKDataContextValue}>
      <AgentDialogContent />
    </SDKDataContext.Provider>
  </ContainerContext.Provider>
)

const message: DialogEntry = {
  seq: 1,
  type: "message",
  ts: "2026-01-01T00:00:00Z",
  role: "assistant",
  content: "Reading the code",
}

test("is live only while the run is", async () => {
  const { container, rerender } = await render(panel("running", [message]))
  const footer = () => container.querySelector("footer")!.textContent
  expect(footer()).toBe("Live")

  await rerender(panel("exited", [message]))
  expect(footer()).toBe("The run ended without a grade")
})

test("does not wait for the agent of a run that is over", async () => {
  const { container, rerender } = await render(panel("running", []))
  expect(container.textContent).toContain("Waiting for agent...")

  await rerender(panel("exited", []))
  expect(container.textContent).not.toContain("Waiting for agent")
  expect(container.textContent).not.toContain("No dialog yet")
})
