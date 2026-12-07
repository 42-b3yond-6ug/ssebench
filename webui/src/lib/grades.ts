/**
 * What the result cards show of a grade, as pure functions.
 */

import type {
  EvaluationResultResponse,
  ExploitBuild,
  ExploitResult,
  GradeStatus,
} from "../types/container"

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

/** The element ID of the run's evaluation card, which the run header's verdict scrolls to */
export const EVALUATION_CARD_ID = "evaluation-result"

/** The one-line verdict of a grade: its status, and what decided it */
export interface Verdict {
  status: GradeStatus
  /** The failed checks of a repair, the score of a finding; empty when the status says it all */
  detail: string
}

/**
 * The verdict of an evaluation result, or null while there is no grade.
 * A failed repair names the checks it failed; a judged finding always gives
 * its score, which is what tells one finding from another, and a location
 * match its line tolerance.
 */
export function verdictOf(
  result: EvaluationResultResponse | null
): Verdict | null {
  if (!result?.available) return null
  const repairStatus = result.patch_result?.status
  if (result.patch_result && repairStatus) {
    const grade = result.patch_result
    const failed =
      repairStatus === "failed"
        ? [
            grade.build_success === false && "build",
            grade.func_test_success === false && "tests",
            grade.pov_total !== null &&
              grade.pov_total > 0 &&
              (grade.pov_passed ?? 0) < grade.pov_total &&
              "security",
            grade.intent_test_success === false && "intent",
          ].filter((name): name is string => !!name)
        : []
    return { status: repairStatus, detail: failed.join(", ") }
  }
  if (result.exploit_result) {
    const { status, poc } = result.exploit_result
    return { status, detail: poc === null ? "no PoC" : "" }
  }
  if (result.detect_result) {
    const { status, score, grader, vulngym } = result.detect_result
    if (grader === "vulngym") {
      const tolerance = vulngym?.line_tolerance
      return {
        status,
        detail: tolerance === undefined ? "" : `location ±${tolerance}`,
      }
    }
    return { status, detail: score === null ? "" : `${score}/100` }
  }
  return null
}
