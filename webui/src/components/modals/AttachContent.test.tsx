import { expect, test } from "bun:test"
import { act } from "react"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../../context/useContainers"
import { installDom, render } from "../../testing/dom"
import type { DockerContainer } from "../../types/container"
import { AttachContent } from "./AttachContent"

installDom()

const run = (runId: string, name: string): DockerContainer => ({
  id: runId,
  runId,
  name,
  taskId: `task-${name}`,
  model: "model",
  agent: "agent",
  referenceRun: false,
  status: "running",
  image: "image",
  createdAt: "2026-01-01T00:00:00Z",
  source: "container",
})

test("a container is found by its run ID", async () => {
  const value = {
    containers: [
      run("20260101-aaa", "calm_fox"),
      run("20260101-bbb", "shy_owl"),
    ],
    isLoading: false,
    error: null,
    isAttached: () => false,
    getRecentContainers: () => [],
  } as unknown as ContainerContextValue
  const { container } = await render(
    <ContainerContext.Provider value={value}>
      <AttachContent onAttach={() => {}} onAttachAll={() => {}} />
    </ContainerContext.Provider>
  )

  const input = container.querySelector("input")!
  await act(async () => {
    // React listens to the element's own setter, so set the value below it
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(input),
      "value"
    )!.set!.call(input, "0101-BBB")
    input.dispatchEvent(new window.Event("input", { bubbles: true }))
  })

  expect(container.textContent).toContain("task-shy_owl")
  expect(container.textContent).not.toContain("task-calm_fox")
})
