import { afterEach, beforeEach, describe, expect, jest, test } from "bun:test"
import { act, createElement } from "react"
import { AIView } from "../layout/AIView"
import type { OpenCodeMessage } from "../../types/opencode"
import {
  assistantContext,
  chat,
  CHAT_RUN,
  FakeAssistant,
} from "../../testing/assistant"
import { FakeWebSocket, installDom, render } from "../../testing/dom"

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

describe("a question from another page", () => {
  test("is shown as a question while the assistant answers", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await assistant.emit("message.updated", {
      sessionID: "ses_a",
      info: { id: "msg_1", role: "user", time: { created: 1 } },
    })
    await part("prt_q", "text", "Why does it crash?", "msg_1")
    await part("prt_1", "text", "Because")
    expect(count("Why does it crash?")).toBe(1)
    expect(count("You")).toBe(1)
    expect(count("OpenCode")).toBe(2) // the connection and the answer
  })
})

/** A tool call that the assistant makes in message msg_2 */
const toolPart = (status: string, output?: string) => ({
  type: "tool",
  id: "prt_t",
  messageID: "msg_2",
  callID: "call_1",
  tool: "bash",
  state: { status, input: { command: "ls" }, output },
})

describe("reading the messages again", () => {
  test("keeps stored text that the events only gave a part of", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await part("prt_msg_2", "text", "")
    await delta("prt_msg_2", "The ans")
    assistant.messages.ses_a = [stored("msg_2", "assistant", "The answer")]
    await completed("msg_1")
    expect(text()).toContain("The answer")
  })

  test("does not bring back what a later read replaced", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    assistant.messages.ses_a = [stored("msg_1", "user", "Question")]
    assistant.holdsReads = true
    await completed("msg_1")
    assistant.holdsReads = false

    assistant.messages.ses_a = [
      stored("msg_1", "user", "Question"),
      stored("msg_2", "assistant", "Answer"),
    ]
    await assistant.finishTurn()
    expect(count("Answer")).toBe(1)
    await act(async () => assistant.heldReads.shift()!())
    expect(count("Answer")).toBe(1)
  })

  test("shows a tool as done when its last event was missed", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await assistant.emit("message.part.updated", {
      sessionID: "ses_a",
      part: toolPart("running"),
    })
    assistant.messages.ses_a = [
      {
        ...stored("msg_2", "assistant", ""),
        parts: [toolPart("completed", "listing")],
      } as unknown as OpenCodeMessage,
    ]
    await completed("msg_2")
    expect(text()).toContain("listing")
  })
})

describe("a new conversation", () => {
  test("keeps the first question the user's", async () => {
    await render(
      assistantContext(createElement(AIView, { containerId: CHAT_RUN }))
    )
    await send("First question")
    await part("prt_u", "text", "First question", "msg_1")
    expect(assistant.calls[1]).toContain("First question")
    expect(count("First question")).toBe(1)
    const authors = [...document.querySelectorAll("span")].filter(
      (e) => e.textContent === "You"
    )
    expect(authors.length).toBe(1)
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

test("a run opens again with its conversation, another run without", async () => {
  assistant.sessions = ["ses_c"]
  assistant.messages.ses_c = [stored("msg_1", "user", "Question in C")]
  const view = (run: string) =>
    assistantContext(createElement(AIView, { key: run, containerId: run }))
  const { rerender } = await render(view(CHAT_RUN))
  const row = [...document.querySelectorAll("button")].find((b) =>
    b.textContent?.includes("Chat ses_c")
  )
  await act(async () => row!.click())
  expect(text()).toContain("Question in C")
  await rerender(view("run-b"))
  expect(text()).not.toContain("Question in C")
  await rerender(view(CHAT_RUN))
  expect(text()).toContain("Question in C")
  // Later tests start without it
  const fresh = [...document.querySelectorAll("button")].find((b) =>
    b.textContent?.includes("New conversation")
  )
  await act(async () => fresh!.click())
})

describe("a conversation opened while its turn goes on", () => {
  const status = (type: string) =>
    assistant.emit("session.status", { sessionID: "ses_a", status: { type } })

  test("says so and takes no message until the turn is over", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await status("busy")
    expect(input().disabled).toBe(true)
    expect(text()).toContain("AI is thinking")
    await status("idle")
    expect(input().disabled).toBe(false)
    expect(text()).not.toContain("AI is thinking")
  })

  test("takes messages again when OpenCode is gone", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await status("busy")
    await assistant.emit("error", {})
    expect(input().disabled).toBe(false)
  })
})

describe("a permission request", () => {
  const ask = (id = "per_1", command = "ls") =>
    assistant.emit("permission.asked", {
      id,
      sessionID: "ses_a",
      permission: "bash",
      patterns: [command],
    })
  const dialog = () => document.querySelector("[role=alertdialog]")?.textContent
  const allow = async () => {
    const button = [...document.querySelectorAll("button")].find(
      (b) => b.textContent?.trim() === "Allow"
    )
    await act(async () => button!.click())
  }

  test("comes back when the answer does not get through", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask()
    assistant.replyStatus = 500
    await allow()
    expect(dialogOpen()).toBe(true)
  })

  test("lets the next one go first when its answer fails", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask("per_1", "first-command")
    await ask("per_2", "second-command")
    assistant.replyStatus = 500
    await allow()
    expect(dialog()).toContain("second-command")
    assistant.replyStatus = 200
    await allow()
    expect(dialog()).toContain("first-command")
  })

  test("closes when OpenCode no longer knows it", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask()
    assistant.replyStatus = 404
    await allow()
    expect(dialogOpen()).toBe(false)
  })

  test("closes when the run is gone", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask()
    assistant.replyStatus = 503
    await allow()
    expect(dialogOpen()).toBe(false)
  })

  test("stays open when the prompt's own request fails", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask()
    await assistant.finishTurn(500)
    expect(dialogOpen()).toBe(true)
  })

  test("closes with its turn", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await send("Question")
    await ask()
    await assistant.finishTurn()
    expect(dialogOpen()).toBe(false)
  })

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
      assistantContext(createElement(AIView, { containerId: CHAT_RUN }))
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

describe("a connection that breaks", () => {
  beforeEach(() => void jest.useFakeTimers())
  afterEach(() => void jest.useRealTimers())

  const events = () =>
    FakeWebSocket.live.find((ws) => ws.url.includes("/events-ws?"))
  const pass = (seconds: number) =>
    act(async () => void jest.advanceTimersByTime(seconds * 1000))

  test("is made again after an outage of any length", async () => {
    await render(chat({ sessionId: "ses_a" }))
    for (let minutes = 0; minutes < 60; minutes++) {
      await act(async () => events()?.finish(1006))
      await pass(60)
    }
    expect(events()).toBeDefined()
  })

  test("is not tried every second while the server has no events", async () => {
    await render(chat({ sessionId: "ses_a" }))
    const tries = () =>
      FakeWebSocket.all.filter((ws) => ws.url.includes("/events-ws?")).length
    for (let seconds = 0; seconds < 120; seconds++) {
      const ws = events()
      if (ws) {
        await act(async () => {
          ws.accept()
          ws.receive({ type: "connection", data: { status: "connected" } })
          ws.finish(1011)
        })
      }
      await pass(1)
    }
    expect(tries()).toBeLessThan(12)
  })

  test("brings the answer that came before the first event", async () => {
    await render(chat({ sessionId: "ses_a" }))
    assistant.messages.ses_a = [stored("msg_2", "assistant", "Meanwhile")]
    await assistant.emit("server.connected", {})
    expect(text()).toContain("Meanwhile")
  })

  test("brings the answer that came in the meantime", async () => {
    await render(chat({ sessionId: "ses_a" }))
    await assistant.emit("server.connected", {})
    await act(async () => events()!.finish(1006))
    assistant.messages.ses_a = [stored("msg_2", "assistant", "Meanwhile")]
    await pass(1)
    await assistant.emit("server.connected", {})
    expect(text()).toContain("Meanwhile")
  })
})

describe("the list of messages", () => {
  /**
   * The box that the styles make scroll; the DOM of the tests has no layout
   * of its own
   */
  function scroller(height: () => number) {
    const box = [
      ...document.querySelectorAll<HTMLElement>(".overflow-y-auto"),
    ].find((e) => e.textContent!.includes("Question"))!
    Object.defineProperty(box, "clientHeight", { value: 100 })
    Object.defineProperty(box, "scrollHeight", { get: height })
    const scrollTo = (top: number) =>
      act(async () => {
        box.scrollTop = top
        const { Event } = window as unknown as typeof globalThis
        box.dispatchEvent(new Event("scroll", { bubbles: true }))
      })
    return { box, scrollTo }
  }

  const backDown = () =>
    document.querySelector<HTMLElement>('button[title="Scroll to bottom"]')

  test("follows an answer until the reader scrolls up", async () => {
    assistant.messages.ses_a = [stored("msg_1", "user", "Question")]
    await render(chat({ sessionId: "ses_a" }))
    let height = 1000
    const { box, scrollTo } = scroller(() => height)
    await part("prt_1", "text", "One ")
    expect(box.scrollTop).toBe(1000)
    await scrollTo(900)
    expect(backDown()).toBeNull()

    // A wheel moves the box a few pixels at a time
    await scrollTo(890)
    height = 1100
    await delta("prt_1", "two ")
    expect(box.scrollTop).toBe(890)

    await act(async () => backDown()!.click())
    expect(box.scrollTop).toBe(1100)
    height = 1200
    await delta("prt_1", "three")
    expect(box.scrollTop).toBe(1200)
  })
})

test("a run without an assistant says why, and can be tried again", async () => {
  assistant.problem = "The LiteLLM proxy does not answer."
  await render(chat({ sessionId: "ses_a" }))
  expect(text()).toContain("The LiteLLM proxy does not answer.")

  assistant.problem = undefined
  const again = [...document.querySelectorAll("button")].find(
    (b) => b.textContent === "Try again"
  )
  await act(async () => again!.click())
  expect(text()).toContain("test-model through the LiteLLM proxy")
})
