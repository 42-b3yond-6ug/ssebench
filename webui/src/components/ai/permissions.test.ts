import { afterEach, beforeEach, describe, expect, test } from "bun:test"
import { act } from "react"
import { chat, FakeAssistant } from "../../testing/assistant"
import { FakeWebSocket, installDom, render } from "../../testing/dom"

installDom()

let assistant: FakeAssistant
beforeEach(() => {
  assistant = new FakeAssistant()
})
afterEach(() => assistant.stop())

/** OpenCode asks to run a tool, as its `permission.asked` event does */
const ask = (id: string, permission = "bash", sessionID = "ses_a") =>
  assistant.emit("permission.asked", {
    id,
    sessionID,
    permission,
    patterns: [`command of ${id}`],
    metadata: {},
    always: [],
  })

const dialog = () => document.querySelector<HTMLElement>("[role=alertdialog]")

async function answer(label: string) {
  const button = [...document.querySelectorAll("button")].find(
    (b) => b.textContent?.trim() === label
  )
  await act(async () => button?.click())
}

async function press(target: Element, key: string) {
  const { KeyboardEvent } = window as unknown as typeof globalThis
  await act(async () => {
    target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }))
  })
}

/** What a browser sends for the second click of a double click */
async function secondClick(label: string) {
  const button = [...document.querySelectorAll("button")].find(
    (b) => b.textContent?.trim() === label
  )
  const { MouseEvent } = window as unknown as typeof globalThis
  await act(async () => {
    button?.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 2 }))
  })
}

const allowed = (id: string) => `/ses_a/permissions/${id} {"allow":true}`
const denied = (id: string) => `/ses_a/permissions/${id} {"allow":false}`

describe("Always Allow", () => {
  test("answers later requests of that type, once and without asking", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await answer("Always Allow")

    await ask("per_2")
    expect(dialog()).toBeNull()
    expect(assistant.calls).toEqual([allowed("per_1"), allowed("per_2")])

    await ask("per_3", "edit")
    expect(dialog()?.textContent).toContain("command of per_3")
  })

  test("answers the requests of that type that were already waiting", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await ask("per_2")
    await ask("per_3", "edit")
    await answer("Always Allow")

    expect(assistant.calls).toEqual([allowed("per_1"), allowed("per_2")])
    expect(dialog()?.textContent).toContain("command of per_3")
  })

  test("covers one conversation, not the next", async () => {
    const { rerender } = await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await answer("Always Allow")

    await rerender(chat({ sessionId: "ses_b" }))
    await ask("per_2", "bash", "ses_b")
    expect(dialog()?.textContent).toContain("command of per_2")
    expect(assistant.calls).toEqual([allowed("per_1")])
  })

  test("asks after all when the automatic answer does not get through", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await answer("Always Allow")

    assistant.replyStatus = 500
    await ask("per_2")
    expect(dialog()?.textContent).toContain("command of per_2")
  })
})

describe("the dialog", () => {
  test("does not take a double click for two answers", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await ask("per_2", "edit")
    await answer("Allow")
    await secondClick("Allow")
    expect(assistant.calls).toEqual([allowed("per_1")])
    expect(dialog()?.textContent).toContain("command of per_2")
  })

  test("does not pass a click under way on to the next request", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await ask("per_2", "edit")
    const pressed = [...document.querySelectorAll("button")].find(
      (b) => b.textContent?.trim() === "Allow"
    )
    // Answered elsewhere between the press and the release of the button
    await assistant.emit("permission.replied", {
      sessionID: "ses_a",
      requestID: "per_1",
      reply: "once",
    })
    await act(async () => pressed?.click())
    expect(assistant.calls).toEqual([])
    expect(dialog()?.textContent).toContain("command of per_2")
  })

  test("says when a subagent asks, and what Always Allow covers then", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    expect(dialog()?.textContent).not.toContain("subagent")
    await answer("Allow")
    await ask("per_2", "bash", "ses_sub")
    expect(dialog()?.textContent).toContain(
      "Asked by a subagent. Always Allow covers this subagent only."
    )
  })

  test("still opens after the assistant reported an error", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await assistant.emit("session.error", {
      sessionID: "ses_a",
      error: { name: "APIError", data: { message: "provider down" } },
    })
    expect(document.body.textContent).toContain("provider down")
    await ask("per_1")
    expect(dialog()?.textContent).toContain("command of per_1")
  })
})

test("leaving a conversation closes a socket that is still connecting", async () => {
  const { rerender } = await render(chat({ sessionId: "ses_a" }))
  await rerender(chat({ sessionId: "ses_b" }))
  expect(FakeWebSocket.live.map((ws) => ws.url.includes("ses_b"))).toEqual([
    true,
  ])
})

describe("Escape", () => {
  test("denies a request from inside its dialog", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    expect(document.activeElement).toBe(dialog())
    await press(dialog()!, "Escape")
    expect(assistant.calls).toEqual([denied("per_1")])
  })

  test("pressed elsewhere on the page leaves the request open", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await ask("per_1")
    await press(document.body, "Escape")
    expect(assistant.calls).toEqual([])
    expect(dialog()).not.toBeNull()
  })
})
