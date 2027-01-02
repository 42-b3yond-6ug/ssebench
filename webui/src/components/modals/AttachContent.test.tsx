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

const open = (...containers: DockerContainer[]) =>
  render(
    <ContainerContext.Provider
      value={
        {
          containers,
          isLoading: false,
          error: null,
          isAttached: () => false,
          getRecentContainers: () => [],
        } as unknown as ContainerContextValue
      }
    >
      <AttachContent onAttach={() => {}} onAttachAll={() => {}} />
    </ContainerContext.Provider>
  )

async function search(container: HTMLElement, text: string) {
  const input = container.querySelector("input")!
  await act(async () => {
    // React listens to the element's own setter, so set the value below it
    Object.getOwnPropertyDescriptor(
      Object.getPrototypeOf(input),
      "value"
    )!.set!.call(input, text)
    input.dispatchEvent(new window.Event("input", { bubbles: true }))
  })
}

test("a container is found by its run ID", async () => {
  const { container } = await open(
    run("20260101-aaa", "calm_fox"),
    run("20260101-bbb", "shy_owl")
  )

  await search(container, "0101-BBB")

  expect(container.textContent).toContain("task-shy_owl")
  expect(container.textContent).not.toContain("task-calm_fox")
})

test("a search that only finds runs of another tab leads to them", async () => {
  const { container } = await open(run("20260101-aaa", "calm_fox"), {
    ...run("20260101-bbb", "shy_owl"),
    status: "exited",
  })

  await search(container, "shy_owl")
  expect(container.textContent).toContain('No running runs match "shy_owl"')
  const show = [...container.querySelectorAll("button")].find((b) =>
    b.textContent?.includes("Show 1 in all runs")
  )!
  await act(async () => show.click())
  expect(container.querySelectorAll("[data-run-row]")).toHaveLength(1)

  await search(container, "no such run")
  expect(container.textContent).toContain('No containers match "no such run"')
})
