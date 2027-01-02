import { beforeEach, expect, test } from "bun:test"
import { act, createElement } from "react"
import { installDom, renderHook } from "../testing/dom"
import { SettingsProvider } from "./SettingsContext"
import { useSettings } from "./useSettings"

installDom()

const KEY = "ssebench-settings"
const stored = () => JSON.parse(localStorage.getItem(KEY) ?? "{}")
const open = () =>
  renderHook(useSettings, undefined, (node) =>
    createElement(SettingsProvider, null, node)
  )

/** Another page of the same browser changes a setting */
function changeElsewhere(changed: object) {
  localStorage.setItem(KEY, JSON.stringify({ ...stored(), ...changed }))
}

beforeEach(() => localStorage.clear())

test("a change keeps what another page saved", async () => {
  const page = await open()
  changeElsewhere({ anthropicApiKey: "made-up" })
  await act(async () => page.current().setTerminalTheme("dracula"))
  expect(stored()).toMatchObject({
    anthropicApiKey: "made-up",
    terminalTheme: "dracula",
  })
})

test("a change does not bring back a key that another page deleted", async () => {
  changeElsewhere({ anthropicApiKey: "made-up" })
  const page = await open()
  expect(page.current().anthropicApiKey).toBe("made-up")
  changeElsewhere({ anthropicApiKey: null })
  await act(async () => page.current().setTerminalTheme("dracula"))
  expect(stored().anthropicApiKey).toBeNull()
  expect(page.current().anthropicApiKey).toBeNull()
})

test("a page takes over what another page changes", async () => {
  const page = await open()
  changeElsewhere({ anthropicApiKey: "made-up", terminalTheme: "solarized" })
  const { StorageEvent } = window as unknown as typeof globalThis
  await act(async () =>
    window.dispatchEvent(new StorageEvent("storage", { key: KEY }))
  )
  expect(page.current().anthropicApiKey).toBe("made-up")
  expect(page.current().terminalTheme).toBe("solarized")
})
