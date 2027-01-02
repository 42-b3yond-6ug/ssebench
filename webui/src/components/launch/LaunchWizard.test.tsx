import { afterEach, beforeEach, describe, expect, test } from "bun:test"
import { act, type ReactNode } from "react"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../../context/useContainers"
import { installDom, render } from "../../testing/dom"
import { NewPanel } from "../modals/NewPanel"
import { LaunchWizard } from "./LaunchWizard"

installDom()

const realFetch = globalThis.fetch

/** What the server answers to a launch of each task, once `answer` is called */
let refused: Record<string, string>
/** Tasks whose launch reaches the server, but whose answer is lost */
let lost: string[]
let launched: string[]
let answer: () => void

beforeEach(() => {
  refused = {}
  lost = []
  launched = []
  const answered = new Promise<void>((resolve) => (answer = resolve))
  const get: Record<string, unknown> = {
    "/api/launch/config": {
      hasLocalBenchmarks: true,
      catalogConfigured: false,
    },
    "/api/launch/models": { models: ["test-model"] },
    "/api/launch/agents": { agents: ["dummy"] },
    "/api/launch/tasks": { tasks: [{ id: "alpha" }, { id: "beta" }] },
    "/api/launch/doctor": { available: false, error: "" },
  }
  globalThis.fetch = (async (path: string, options?: RequestInit) => {
    if (path !== "/api/launch") return Response.json(get[path.split("?")[0]])
    const { task } = JSON.parse(options?.body as string) as { task: string }
    launched.push(task)
    await answered
    if (lost.includes(task)) throw new TypeError("Failed to fetch")
    return refused[task]
      ? Response.json({ error: refused[task] }, { status: 400 })
      : Response.json({ launch_id: task })
  }) as typeof fetch
})
afterEach(() => {
  globalThis.fetch = realFetch
  localStorage.clear()
})

/** The wizard on its review step, with both tasks selected */
async function review(
  wizard = (close: () => void): ReactNode => <LaunchWizard onLaunch={close} />
) {
  let closed = false
  const { container } = await render(wizard(() => (closed = true)))
  const button = (label: string) =>
    [...container.querySelectorAll("button")].find((b) =>
      b.textContent?.trim().startsWith(label)
    )
  /** Click the button once the page shows it */
  const press = async (label: string) => {
    for (let i = 0; i < 200 && !button(label); i++) {
      await act(() => Bun.sleep(5))
    }
    await act(async () => button(label)?.click())
  }
  for (const label of ["alpha", "beta", "Next", "Next", "Next"]) {
    await press(label)
  }
  await press("test-model")
  for (const label of ["Next", "Next", "Next"]) await press(label)
  return { container, press, isClosed: () => closed }
}

describe("launching from the wizard", () => {
  test("a second click starts nothing more, until the wizard has closed", async () => {
    const wizard = await review()
    await wizard.press("Launch 2 Tasks")
    await wizard.press("Launch")
    expect(launched).toEqual(["alpha", "beta"])

    await act(async () => answer())
    expect(wizard.isClosed()).toBe(true)
    await wizard.press("Launch")
    expect(launched).toEqual(["alpha", "beta"])
  })

  test("a refused launch keeps the wizard open, and only that task selected", async () => {
    refused = { beta: "Unknown local task" }
    const wizard = await review()
    await wizard.press("Launch 2 Tasks")
    await act(async () => answer())

    expect(wizard.isClosed()).toBe(false)
    expect(wizard.container.querySelector('[role="alert"]')?.textContent).toBe(
      "Started 1 of 2 tasks. Not started: beta (Unknown local task)."
    )

    refused = {}
    await wizard.press("Launch Task")
    expect(launched).toEqual(["alpha", "beta", "beta"])
    expect(wizard.isClosed()).toBe(true)
  })

  test("a launch whose answer is lost may have started, so it is not offered again", async () => {
    refused = { beta: "Unknown local task" }
    lost = ["alpha"]
    const wizard = await review()
    await wizard.press("Launch 2 Tasks")
    await act(async () => answer())

    expect(wizard.isClosed()).toBe(false)
    expect(wizard.container.querySelector('[role="alert"]')?.textContent).toBe(
      "Not started: beta (Unknown local task). No answer for alpha (Failed to fetch): this may have started, so check the sidebar before you launch it again."
    )

    refused = {}
    await wizard.press("Launch Task")
    expect(launched).toEqual(["alpha", "beta", "beta"])
  })
})

describe("the panel around the wizard", () => {
  const panel = (close: () => void) => (
    <ContainerContext.Provider
      value={
        {
          containers: [],
          // The backend takes its time over the list
          refreshContainers: () => new Promise(() => {}),
        } as unknown as ContainerContextValue
      }
    >
      <NewPanel isOpen onClose={close} defaultTab="launch" />
    </ContainerContext.Provider>
  )

  test("closes as soon as the launch is accepted", async () => {
    const wizard = await review(panel)
    await wizard.press("Launch 2 Tasks")
    expect(wizard.isClosed()).toBe(false)

    await act(async () => answer())
    expect(wizard.isClosed()).toBe(true)
  })

  test("stays open and says why when the launch is refused", async () => {
    refused = { alpha: "Docker is not running", beta: "Docker is not running" }
    const wizard = await review(panel)
    await wizard.press("Launch 2 Tasks")
    await act(async () => answer())

    expect(wizard.isClosed()).toBe(false)
    expect(
      wizard.container.querySelector('[role="alert"]')?.textContent
    ).toContain("Docker is not running")
  })
})
