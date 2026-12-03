/**
 * Defaults of the launch options: those of `ssebench run`, so that an option
 * the user leaves alone is not passed on.
 */

import type { Egress } from "../types/launch"

export const DEFAULT_DIFFICULTY = 2
export const DEFAULT_TIMEOUT_MINUTES = 60
/** The most the server accepts: 7 days */
export const MAX_TIMEOUT_MINUTES = 7 * 24 * 60
export const DEFAULT_EGRESS: Egress = "restricted"

/** Whether a timeout in minutes is one the server accepts */
export function isValidTimeout(minutes: number): boolean {
  return (
    Number.isInteger(minutes) && minutes >= 1 && minutes <= MAX_TIMEOUT_MINUTES
  )
}

/** What the judge of a detect run may spend by default, in US dollars */
export const DEFAULT_JUDGE_BUDGET = 0.5
/** The judge model the docs recommend; there is no default */
export const RECOMMENDED_JUDGE = "google/gemini-3.8-flash"

/** Whether a judge budget in US dollars is one the CLI accepts */
export function isValidJudgeBudget(usd: number): boolean {
  return Number.isFinite(usd) && usd > 0
}
