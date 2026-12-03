/**
 * What the result cards show of a grade, as pure functions.
 */

import type { ExploitBuild, ExploitResult } from "../types/container"

/** The builds of an exploit grade, with the verdict a working proof of concept gets on each */
export const EXPLOIT_BUILDS = [
  { key: "vulnerable", label: "Vulnerable", expected: "triggered" },
  { key: "patched", label: "Patched", expected: "not_triggered" },
  { key: "decoy", label: "Decoy", expected: "triggered" },
] as const

export interface ExploitBuildRow {
  label: string
  expected: string
  /** Null when the build did not run */
  build: ExploitBuild | null
}

/**
 * The rows of an exploit grade. The vulnerable and patched builds always
 * have one, `not run` when null; the decoy only when it ran, since a grade
 * without a PoC, or from a grader that runs none, has `decoy: null` or none.
 */
export function exploitBuildRows(result: ExploitResult): ExploitBuildRow[] {
  return EXPLOIT_BUILDS.filter(
    (b) =>
      b.key !== "decoy" || (result.decoy !== null && result.decoy !== undefined)
  ).map((b) => ({
    label: b.label,
    expected: b.expected,
    build: result[b.key] ?? null,
  }))
}
