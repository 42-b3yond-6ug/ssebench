import { expect, test } from "bun:test"
import { act, createElement } from "react"
import { SettingsProvider } from "../../context/SettingsContext"
import { FakeWebSocket, installDom, render } from "../../testing/dom"

installDom()

test("a new font size keeps the shell", async () => {
  const { TerminalContent } = await import("./TerminalContent")
  await render(
    createElement(
      SettingsProvider,
      null,
      createElement(TerminalContent, {
        containerId: "run-a",
        showToolbar: true,
      })
    )
  )
  const [shell] = FakeWebSocket.live
  await act(async () => shell.accept())
  const larger = document.querySelector<HTMLElement>(
    'button[title="Increase font size"]'
  )
  await act(async () => larger!.click())
  expect(FakeWebSocket.all).toEqual([shell])
  expect(FakeWebSocket.live).toEqual([shell])
})
