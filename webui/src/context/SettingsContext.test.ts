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
  changeElsewhere({ centerTabPosition: "left" })
  await act(async () => page.current().setTerminalTheme("dracula"))
  expect(stored()).toMatchObject({
    centerTabPosition: "left",
    terminalTheme: "dracula",
  })
  expect(page.current().centerTabPosition).toBe("left")
})

test("a provider key that an earlier version stored is deleted", async () => {
  changeElsewhere({ anthropicApiKey: "made-up", terminalTheme: "dracula" })
  const page = await open()
  expect(stored()).toEqual({ terminalTheme: "dracula" })
  expect(page.current().terminalTheme).toBe("dracula")
  await act(async () => page.current().setCenterTabPosition("left"))
  expect(localStorage.getItem(KEY)).not.toContain("made-up")
})

test("a page takes over what another page changes", async () => {
  const page = await open()
  changeElsewhere({ centerTabPosition: "left", terminalTheme: "solarized" })
  const { StorageEvent } = window as unknown as typeof globalThis
  await act(async () =>
    window.dispatchEvent(new StorageEvent("storage", { key: KEY }))
  )
  expect(page.current().centerTabPosition).toBe("left")
  expect(page.current().terminalTheme).toBe("solarized")
})
