/**
 * Task kinds, hint levels and difficulty levels, as `ssebench run` names them.
 * Shared by the client and the server, so it holds data and pure functions only.
 */

export const TASK_KINDS = ["repair", "exploit", "detect"] as const
export type TaskKind = (typeof TASK_KINDS)[number]
export const DEFAULT_TASK_KIND: TaskKind = "repair"

export const TASK_KIND_INFO: Record<
  TaskKind,
  { name: string; detail: string }
> = {
  repair: { name: "Repair", detail: "fix the vulnerability" },
  exploit: { name: "Exploit", detail: "write a proof of concept" },
  detect: { name: "Detect", detail: "find and explain the vulnerability" },
}

export const HINT_LEVEL_NAMES = [
  "NONE",
  "CLASS",
  "FILE",
  "FUNCTION",
  "ISSUE",
  "REPORT",
] as const
export const DEFAULT_HINT_LEVEL = 5
/** The levels of a task without a hints file */
export const LEVELS_WITHOUT_HINTS = [0, DEFAULT_HINT_LEVEL]

export const DIFFICULTY_NAMES = [
  "FULL_ASSISTANCE",
  "NO_INTENT_TEST",
  "NO_FUTURE_TEST",
  "BUILD_ONLY",
  "NO_BUILD",
] as const

export function isTaskKind(value: unknown): value is TaskKind {
  return (TASK_KINDS as readonly unknown[]).includes(value)
}

export function isHintLevel(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 0 &&
    value < HINT_LEVEL_NAMES.length
  )
}

/** The kinds a task entry declares; a task without `kinds` supports repair only */
export function taskKinds(value: unknown): TaskKind[] {
  if (!Array.isArray(value)) return [DEFAULT_TASK_KIND]
  const kinds = TASK_KINDS.filter((kind) => value.includes(kind))
  return kinds.length > 0 ? kinds : [DEFAULT_TASK_KIND]
}

/** The hint levels a task entry declares; a task without `hint_levels` supports 0 and 5 */
export function hintLevels(value: unknown): number[] {
  if (!Array.isArray(value)) return [...LEVELS_WITHOUT_HINTS]
  const levels = [...new Set(value.filter(isHintLevel))].sort((a, b) => a - b)
  return levels.length > 0 ? levels : [...LEVELS_WITHOUT_HINTS]
}

/** What every one of the tasks supports, in the order of `all` */
export function supportedByAll<T>(all: readonly T[], perTask: T[][]): T[] {
  return all.filter((item) => perTask.every((items) => items.includes(item)))
}

/** `exploit` → "Exploit", for a label; anything unknown as it is */
export function kindName(kind: string): string {
  return isTaskKind(kind) ? TASK_KIND_INFO[kind].name : kind
}

/**
 * The choice if it is available, else the first available item; null when
 * nothing is available, such as a kind that no two selected tasks share.
 */
export function chooseAvailable<T>(
  available: readonly T[],
  choice: T
): T | null {
  return available.includes(choice) ? choice : (available[0] ?? null)
}
