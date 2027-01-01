import { afterEach, beforeEach, describe, expect, test } from "bun:test"
import { act, createElement } from "react"
import { AIView } from "../layout/AIView"
import type { OpenCodeMessage } from "../../types/opencode"
import { assistantContext, chat, FakeAssistant } from "../../testing/assistant"
import { installDom, render } from "../../testing/dom"

// The events below have the shapes that OpenCode 1.19.6 sends

installDom()

let assistant: FakeAssistant
beforeEach(() => {
  assistant = new FakeAssistant()
})
afterEach(() => assistant.stop())

const text = () => document.body.textContent ?? ""
const count = (word: string) => text().split(word).length - 1
const input = () => document.querySelector("textarea")!
const dialogOpen = () => document.querySelector("[role=alertdialog]") !== null

const part = (id: string, type: string, value: string, messageID = "msg_2") =>
  assistant.emit("message.part.updated", {
    sessionID: "ses_a",
    part: { id, messageID, sessionID: "ses_a", type, text: value },
  })

const delta = (partID: string, value: string) =>
  assistant.emit("message.part.delta", {
    sessionID: "ses_a",
    messageID: "msg_2",
    partID,
    field: "text",
    delta: value,
  })

const completed = (id: string) =>
  assistant.emit("message.updated", {
    sessionID: "ses_a",
    info: { id, role: "assistant", time: { created: 1, completed: 2 } },
  })

function stored(
  id: string,
  role: "user" | "assistant",
  value: string
): OpenCodeMessage {
  return {
    info: { id, sessionID: "ses_a", role, time: { created: 1 } },
    parts: [{ type: "text", id: `prt_${id}`, text: value }],
  } as OpenCodeMessage
}

async function send(message: string) {
  const area = input()
  await act(async () => {
    const proto = Object.getPrototypeOf(area) as object
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(area, message)
    const { Event } = window as unknown as typeof globalThis
    area.dispatchEvent(new Event("input", { bubbles: true }))
  })
  const button = document.querySelector<HTMLElement>(
    'button[title="Send message (Enter)"]'
  )
  await act(async () => button!.click())
}

describe("an answer", () => {
  test("shows its text as it streams", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await part("prt_1", "text", "")
    await delta("prt_1", "Hello ")
    await delta("prt_1", "wor")
    expect(text()).toContain("Hello wor")
    await part("prt_1", "text", "Hello world")
    expect(count("Hello")).toBe(1)
    expect(text()).toContain("Hello world")
  })

  test("keeps streamed reasoning apart from the text", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await part("prt_r", "reasoning", "")
    await part("prt_1", "text", "")
    await delta("prt_r", "secretly pondering")
    await delta("prt_1", "Answer")
    expect(text()).toContain("Answer")
    expect(text()).not.toContain("ponderingAnswer")
    expect(text()).not.toContain("Answersecretly")
  })

  test("is read again when its message completes", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await part("prt_msg_2", "text", "Answer")
    assistant.messages.ses_a = [
      stored("msg_1", "user", "Question"),
      stored("msg_2", "assistant", "Answer"),
    ]
    await completed("msg_2")
    expect(count("Question")).toBe(1)
    expect(count("Answer")).toBe(1)
  })

  test("goes on streaming after a read in the middle of it", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await part("prt_a", "text", "First part. ")
    await part("prt_b", "text", "")
    assistant.messages.ses_a = [
      {
        ...stored("msg_2", "assistant", ""),
        parts: [
          { type: "text", id: "prt_a", text: "First part. " },
          { type: "text", id: "prt_b", text: "" },
        ],
      } as OpenCodeMessage,
    ]
    await completed("msg_1")
    await delta("prt_b", "Second part.")
    expect(count("First part.")).toBe(1)
    expect(count("Second part.")).toBe(1)
  })
})

describe("the input", () => {
  test("waits until the assistant has answered", async () => {
    await render(chat({ sessionId: "ses_a" }))
    expect(input().disabled).toBe(false)
    await send("Question")
    expect(input().disabled).toBe(true)
    await assistant.finishTurn()
    expect(input().disabled).toBe(false)
  })
})

describe("a permission request", () => {
  test("closes when it is answered elsewhere", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await assistant.emit("permission.asked", {
      id: "per_1",
      sessionID: "ses_a",
      permission: "bash",
      patterns: ["ls"],
    })
    expect(dialogOpen()).toBe(true)
    await assistant.emit("permission.replied", {
      sessionID: "ses_a",
      requestID: "per_1",
      reply: "once",
    })
    expect(dialogOpen()).toBe(false)
  })
})

describe("another conversation", () => {
  test("starts without what the previous one left", async () => {
    assistant.sessions = ["ses_a", "ses_b"]
    assistant.messages.ses_b = [stored("msg_9", "user", "Question in B")]
    await render(
      assistantContext(createElement(AIView, { containerId: "run-a" }))
    )
    const open = async (id: string) => {
      const row = [...document.querySelectorAll("button")].find((b) =>
        b.textContent?.includes(`Chat ${id}`)
      )
      await act(async () => row!.click())
    }
    await open("ses_a")
    await send("Question in A")
    await part("prt_1", "text", "Answer in A")
    await assistant.emit("permission.asked", {
      id: "per_1",
      sessionID: "ses_a",
      permission: "bash",
      patterns: ["ls"],
    })
    expect(text()).toContain("Answer in A")

    await open("ses_b")
    assistant.messages.ses_a = [stored("msg_1", "user", "Question in A")]
    await assistant.finishTurn()

    expect(text()).toContain("Question in B")
    expect(text()).not.toContain("Question in A")
    expect(text()).not.toContain("Answer in A")
    expect(dialogOpen()).toBe(false)
  })
})
