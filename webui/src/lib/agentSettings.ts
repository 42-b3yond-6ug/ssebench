/**
 * Values of the settings an agent declares in its agent.yaml, which
 * `ssebench run --agent-setting NAME=VALUE` passes on. Shared by the client
 * and the server, which check them as the CLI does.
 */

import type { AgentSetting } from "../types/launch"

/** Whether `value` has the setting's type and is within its bounds */
export function settingAccepts(setting: AgentSetting, value: unknown): boolean {
  if (typeof value !== "number" || !Number.isFinite(value)) return false
  if (setting.type === "integer" && !Number.isInteger(value)) return false
  if (setting.minimum != null && value < setting.minimum) return false
  if (setting.exclusive_minimum != null && value <= setting.exclusive_minimum)
    return false
  if (setting.maximum != null && value > setting.maximum) return false
  return true
}

/** What is wrong with the text typed for a setting, or null; empty text leaves it unset */
export function settingError(
  setting: AgentSetting,
  text: string
): string | null {
  if (text.trim() === "") return null
  if (settingAccepts(setting, Number(text))) return null
  const bounds = [
    setting.minimum != null && `at least ${setting.minimum}`,
    setting.exclusive_minimum != null &&
      `more than ${setting.exclusive_minimum}`,
    setting.maximum != null && `at most ${setting.maximum}`,
  ].filter(Boolean)
  return `Enter ${setting.type === "integer" ? "a whole number" : "a number"}${bounds.length ? `, ${bounds.join(" and ")}` : ""}.`
}

/** The settings that have a value, as numbers; null when one is not valid */
export function settingValues(
  settings: AgentSetting[],
  texts: Record<string, string>
): Record<string, number> | null {
  const values: Record<string, number> = {}
  for (const setting of settings) {
    const text = texts[setting.name] ?? ""
    if (text.trim() === "") continue
    if (settingError(setting, text) !== null) return null
    values[setting.name] = Number(text)
  }
  return values
}
