import { afterEach, beforeEach, describe, expect, test } from "bun:test"
import { act } from "react"
import { installDom, render } from "../../testing/dom"
import { LaunchWizard } from "./LaunchWizard"

installDom()

const realFetch = globalThis.fetch

/** What the server answers to a launch of each task, once `answer` is called */
let refused: Record<string, string>
let launched: string[]
let answer: () => void

beforeEach(() => {
  refused = {}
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
async function review() {
  let closed = false
  const { container } = await render(
    <LaunchWizard onLaunch={() => (closed = true)} />
  )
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
  test("a second click while the server answers starts nothing more", async () => {
    const wizard = await review()
    await wizard.press("Launch 2 Tasks")
    await wizard.press("Launch")
    expect(launched).toEqual(["alpha", "beta"])

    await act(async () => answer())
    expect(wizard.isClosed()).toBe(true)
  })

  test("a refused launch keeps the wizard open, and only that task selected", async () => {
    refused = { beta: "Unknown local task" }
    const wizard = await review()
    await wizard.press("Launch 2 Tasks")
    await act(async () => answer())

    expect(wizard.isClosed()).toBe(false)
    expect(wizard.container.querySelector('[role="alert"]')?.textContent).toBe(
      "Started 1 of 2 tasks. Not started: beta (Unknown local task)"
    )

    refused = {}
    await wizard.press("Launch Task")
    expect(launched).toEqual(["alpha", "beta", "beta"])
    expect(wizard.isClosed()).toBe(true)
  })
})
