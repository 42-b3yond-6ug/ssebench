import { expect, test } from "bun:test"
import { act, createElement } from "react"
import { installDom, render } from "../../testing/dom"
import { ChatInput } from "./ChatInput"

installDom()

test("Enter sends the message, but not while an input method uses it", async () => {
  const sent: string[] = []
  await render(
    createElement(ChatInput, {
      value: "你hao",
      onChange: () => {},
      onSend: (message: string) => void sent.push(message),
    })
  )
  const press = (init: KeyboardEventInit) =>
    act(async () => {
      const { KeyboardEvent } = window as unknown as typeof globalThis
      document
        .querySelector("textarea")!
        .dispatchEvent(
          new KeyboardEvent("keydown", { key: "Enter", bubbles: true, ...init })
        )
    })

  await press({ isComposing: true })
  await press({ keyCode: 229 })
  expect(sent).toEqual([])
  await press({ keyCode: 13 })
  expect(sent).toEqual(["你hao"])
})
