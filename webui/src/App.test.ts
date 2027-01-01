import { afterEach, beforeEach, expect, spyOn, test } from "bun:test"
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
let fetchSpy: { mockRestore: () => void }

beforeEach(() => {
  requested.length = 0
  listing = { containers: [run("run-a"), run("run-b")] }
  const answer = async (input: unknown) => {
    const path = String(input)
    requested.push(path)
    if (path.startsWith("/api/health")) {
      return Response.json({ status: "ok", terminal: false, assistant: true })
    }
    if (path === "/api/containers") {
      return Response.json(listing)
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
