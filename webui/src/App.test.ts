import {
  afterEach,
  beforeEach,
  describe,
  expect,
  jest,
  spyOn,
  test,
} from "bun:test"
import { act, createElement } from "react"
import App from "./App"
import { FakeWebSocket, installDom, render } from "./testing/dom"

installDom()

const run = (id: string) => ({
  id,
  name: id,
  taskId: `task of ${id}`,
  model: `model of ${id}`,
  agent: "dummy",
  status: "running",
  source: "container",
  createdAt: "2026-01-01T00:00:00Z",
})

const requested: string[] = []
/** What the server lists */
let listing: { containers: unknown[]; runnerError?: string }
/** Set to make the server take its time over the list */
let held: Promise<void> | undefined
let fetchSpy: { mockRestore: () => void }

beforeEach(() => {
  requested.length = 0
  listing = { containers: [run("run-a"), run("run-b")] }
  held = undefined
  const answer = async (input: unknown) => {
    const path = String(input)
    requested.push(path)
    if (path.startsWith("/api/health")) {
      return Response.json({ status: "ok", terminal: false, assistant: true })
    }
    if (path === "/api/containers") {
      const now = listing
      await held
      return Response.json(now)
    }
    const [, id, rest] =
      /^\/api\/containers\/([^/]+)\/opencode\/([^?]+)/.exec(path) ?? []
    if (rest === "health") {
      return Response.json({ healthy: true, proxyModel: "test-model" })
    }
    if (rest === "sessions") {
      return Response.json([{ id: `ses_${id}`, title: `Chat in ${id}` }])
    }
    if (rest?.endsWith("/messages")) {
      return Response.json([
        {
          info: { id: "msg_1", role: "user", time: { created: 1 } },
          parts: [{ type: "text", text: `Question in ${id}` }],
        },
      ])
    }
    return Response.json({})
  }
  fetchSpy = spyOn(globalThis, "fetch").mockImplementation(
    answer as typeof fetch
  )
})
afterEach(() => fetchSpy.mockRestore())

const text = () => document.body.textContent ?? ""

async function click(label: string) {
  const target = [
    ...document.querySelectorAll<HTMLElement>("button, [role=button]"),
  ].find((e) => e.textContent?.includes(label))
  await act(async () => target!.click())
}

async function showTab(name: string) {
  const tab = [...document.querySelectorAll<HTMLElement>("button")].find(
    (e) => (e.title || e.textContent) === name
  )
  await act(async () => tab!.click())
}

async function openRun(id: string) {
  await click(`model of ${id}`)
  await act(async () => {
    const ws = FakeWebSocket.live.find((s) => s.url.endsWith(`${id}/sdk-ws`))!
    ws.accept()
    ws.receive({ type: "status", status: "ready" })
    ws.receive({
      type: "project",
      data: { id, project: id, language: "c", source: "/src", poc: [] },
    })
  })
}

test("a run's assistant waits until the AI tab is shown", async () => {
  const assistantAsked = (id: string) =>
    requested.some((path) => path.startsWith(`/api/containers/${id}/opencode`))

  await render(createElement(App))
  await openRun("run-a")
  expect(assistantAsked("run-a")).toBe(false)

  await showTab("AI")
  expect(assistantAsked("run-a")).toBe(true)
  await showTab("Changes")
  expect(text()).toContain("Chat in run-a")

  await openRun("run-b")
  expect(assistantAsked("run-b")).toBe(false)

  requested.length = 0
  await openRun("run-a")
  expect(assistantAsked("run-a")).toBe(false)
})

test("the AI tab shows no conversation of the run that was open before", async () => {
  await render(createElement(App))
  await openRun("run-a")
  await showTab("AI")
  await click("Chat in run-a")
  expect(text()).toContain("Question in run-a")

  await openRun("run-b")
  expect(text()).toContain("Chat in run-b")
  expect(text()).not.toContain("Question in run-a")
  expect(requested).not.toContain(
    "/api/containers/run-b/opencode/sessions/ses_run-a/messages"
  )
})

/** The home page reads the list of runs when it opens */
async function readTheListAgain() {
  await openRun("run-b")
  await click("Home")
}

test("open runs stay when the backend cannot be listed", async () => {
  await render(createElement(App))
  listing = { containers: [], runnerError: "the backend does not answer" }
  await readTheListAgain()
  expect(text()).toContain("model of run-a")
  expect(text()).toContain("model of run-b")
})

test("an open run stays while its container is gone and its results are not there", async () => {
  const start = Date.now()
  const clock = spyOn(Date, "now").mockReturnValue(start)
  try {
    await render(createElement(App))
    listing = { containers: [run("run-b")] }
    await readTheListAgain()
    expect(text()).toContain("model of run-a")

    listing = {
      containers: [
        { ...run("run-a"), status: "exited", source: "results" },
        run("run-b"),
      ],
    }
    await readTheListAgain()
    expect(text()).toContain("model of run-a")

    // One that stays away was removed
    listing = { containers: [run("run-b")] }
    await readTheListAgain()
    clock.mockReturnValue(start + 61_000)
    await readTheListAgain()
    expect(text()).not.toContain("model of run-a")
    expect(text()).toContain("model of run-b")
  } finally {
    clock.mockRestore()
  }
})

describe("the list of runs", () => {
  beforeEach(() => void jest.useFakeTimers())
  afterEach(() => void jest.useRealTimers())

  const pass = (seconds: number) =>
    act(async () => void jest.advanceTimersByTime(seconds * 1000))
  const listings = () => requested.filter((p) => p === "/api/containers").length
  const over = (id: string, grade?: string) => ({
    ...run(id),
    status: "exited",
    source: "results",
    grade,
  })

  test("says how a run ended while the page stays open", async () => {
    await render(createElement(App))
    await openRun("run-a")
    expect(text()).toContain("model of run-bRunning")
    listing = { containers: [over("run-a"), over("run-b", "passed")] }
    await pass(20)
    expect(text()).toContain("model of run-bPassed")
    // The grade can come after the end
    listing = { containers: [over("run-a", "failed"), over("run-b", "passed")] }
    await pass(20)
    expect(text()).toContain("model of run-aFailed")
  })

  test("is not asked for once every run is over", async () => {
    listing = { containers: [over("run-a", "passed")] }
    await render(createElement(App))
    await pass(600)
    const before = listings()
    await pass(3600)
    expect(listings()).toBe(before)
    // Until the user comes back to the page, when it may be out of date
    await act(
      async () =>
        void document.dispatchEvent(new window.Event("visibilitychange"))
    )
    expect(listings()).toBe(before + 1)
  })

  test("is not asked for again before the last answer came", async () => {
    await render(createElement(App))
    let answer = () => {}
    held = new Promise((resolve) => (answer = resolve))
    const before = listings()
    await pass(60)
    expect(listings()).toBe(before + 1)
    await act(async () => answer())
    await pass(20)
    expect(listings()).toBe(before + 2)
  })

  test("says how a run ended whose container is kept, and asks less often", async () => {
    await render(createElement(App))
    // The container goes on running after the grading
    listing = {
      containers: [
        { ...run("run-a"), grade: "passed" },
        { ...run("run-b"), grade: "failed" },
      ],
    }
    await pass(20)
    expect(text()).toContain("model of run-aPassed")
    expect(text()).toContain("model of run-bFailed")
    await pass(600)
    const before = listings()
    // One step at a time: no look starts while another one is under way
    for (let minute = 0; minute < 10; minute++) await pass(60)
    expect(listings()).toBe(before + 10)
  })

  test("is read again when a run was stopped here", async () => {
    await render(createElement(App))
    await openRun("run-a")
    const before = listings()
    await act(async () =>
      document.querySelector<HTMLElement>("[title='Detach']")!.click()
    )
    await click("Detach + Stop")
    expect(listings()).toBe(before + 1)
  })

  test("keeps the newest answer when an older one comes after it", async () => {
    await render(createElement(App))
    let answer = () => {}
    held = new Promise((resolve) => (answer = resolve))
    await pass(20)
    held = undefined
    listing = { containers: [over("run-a", "passed"), run("run-b")] }
    await click("Attach to Container")
    await click("Refresh")
    expect(text()).toContain("model of run-aPassed")
    await act(async () => answer())
    expect(text()).toContain("model of run-aPassed")
  })

  test("leaves the assistant open when the run ends under it", async () => {
    await render(createElement(App))
    await openRun("run-a")
    await showTab("AI")
    await click("Chat in run-a")
    listing = { containers: [over("run-a", "passed")] }
    await pass(20)
    expect(text()).toContain("model of run-aPassed")
    expect(text()).toContain("Question in run-a")
  })
})

describe("a launch that the user watches", () => {
  const launchSocket = () =>
    FakeWebSocket.live.find((s) => s.url.endsWith("/api/launch/ws"))!
  const tell = (...messages: unknown[]) =>
    act(async () => {
      for (const message of messages) launchSocket().receive(message)
    })
  const status = {
    type: "status",
    launch_id: "run-new",
    data: {
      launch_id: "run-new",
      status: "launching",
      command: "",
      taskId: "task of run-new",
      startTime: "2026-01-01T00:00:00Z",
    },
  }

  test("says in the sidebar why it failed, also when it did at once", async () => {
    await render(createElement(App))
    await act(async () => launchSocket().accept())
    const data = { ...status.data, status: "failed", error: "No disk space" }
    await tell(
      { type: "snapshot", launch_ids: ["run-new"] },
      { ...status, data }
    )
    expect(text()).toContain("Launch Failed")
    expect(text()).toContain("No disk space")
  })

  test("becomes its run, also when another page has cleared it", async () => {
    await render(createElement(App))
    await act(async () => launchSocket().accept())
    await tell({ type: "snapshot", launch_ids: ["run-new"] }, status)
    const card = [...document.querySelectorAll<HTMLElement>("span")].find(
      (e) => e.textContent === "Launching..."
    )
    await act(async () => card!.click())
    expect(text()).toContain("Cancel")
    // This page was away while the run started, and another one was not
    listing = { containers: [...listing.containers, run("run-new")] }
    await tell({ type: "snapshot", launch_ids: [] })
    await act(() => Bun.sleep(20))
    expect(text()).not.toContain("Launch not found")
    expect(
      FakeWebSocket.live.some((s) => s.url.endsWith("run-new/sdk-ws"))
    ).toBe(true)
  })
})
