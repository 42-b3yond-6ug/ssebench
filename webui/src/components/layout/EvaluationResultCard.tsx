/**
 * Evaluation Result Card - the grade of a run, shown at the end of the agent dialog
 *
 * One card per task kind. Whether the run passed comes from the grade's
 * `status` alone, which only the evaluator works out; the kind's own fields
 * only add detail: the checks of a repair, the builds an exploit ran on, and
 * for a finding the location match of the vulngym grader or the judge's
 * levels and reasons.
 */

import { useState } from "react"
import { useContainers } from "../../context/useContainers"
import { useSDKDataContext } from "../../context/useSDKDataContext"
import type { TaskKind } from "../../lib/taskKinds"
import { EVALUATION_CARD_ID, exploitBuildRows } from "../../lib/grades"
import type {
  DetectResult,
  EvaluationResultResponse,
  ExploitBuild,
  ExploitResult,
  GradeStatus,
  JudgeDimension,
  Judgment,
  LocationMatchEnd,
  PatchResult,
  PatchScan,
} from "../../types/container"

// =============================================================================

/** A check tile's wash: only a failed (or partly failed) check stands out */
const TILE_TONE = {
  pass: "bg-bg-hard/50 ring-border-subtle",
  fail: "bg-gruvbox-red/[0.12] ring-gruvbox-red/35",
  partial: "bg-gruvbox-yellow/[0.08] ring-gruvbox-yellow/25",
  none: "bg-bg-hard/50 ring-border-subtle",
} as const

function toneOf(status: boolean | null | undefined): keyof typeof TILE_TONE {
  return status === true ? "pass" : status === false ? "fail" : "none"
}

function MetricBadge({
  label,
  status,
  icon,
}: {
  label: string
  status: boolean | null | undefined
  icon: React.ReactNode
}) {
  const color =
    status === true
      ? "text-gruvbox-green"
      : status === false
        ? "text-gruvbox-red"
        : "text-fg-4"

  const statusText =
    status === true ? "✓ Pass" : status === false ? "✗ Fail" : "–"

  return (
    <div
      className={`flex flex-col items-center gap-0.5 rounded-lg py-1.5 ring-1 ${TILE_TONE[toneOf(status)]}`}
      title={`${label}: ${status === true ? "pass" : status === false ? "fail" : "not run"}`}
    >
      <div className={color}>{icon}</div>
      <div className="text-fg-3 text-xs">{label}</div>
      <div className={`text-xs leading-none font-semibold ${color}`}>
        {statusText}
      </div>
    </div>
  )
}

/** The grade object of the result, and the kind it belongs to */
function gradeOf(
  result: EvaluationResultResponse
):
  | { kind: "repair"; grade: PatchResult }
  | { kind: "exploit"; grade: ExploitResult }
  | { kind: "detect"; grade: DetectResult }
  | null {
  if (result.patch_result) return { kind: "repair", grade: result.patch_result }
  if (result.exploit_result)
    return { kind: "exploit", grade: result.exploit_result }
  if (result.detect_result)
    return { kind: "detect", grade: result.detect_result }
  return null
}

const STATUS_STYLE: Record<
  GradeStatus,
  { border: string; band: string; text: string; label: string }
> = {
  passed: {
    border: "border-gruvbox-green/45",
    band: "bg-gruvbox-green/10 border-gruvbox-green/20",
    text: "text-gruvbox-green",
    label: "Passed",
  },
  failed: {
    border: "border-gruvbox-red/45",
    band: "bg-gruvbox-red/10 border-gruvbox-red/20",
    text: "text-gruvbox-red",
    label: "Failed",
  },
  error: {
    border: "border-gruvbox-orange/45",
    band: "bg-gruvbox-orange/10 border-gruvbox-orange/20",
    text: "text-gruvbox-orange",
    label: "Error",
  },
}

const PENDING_TEXT: Record<TaskKind, [string, string]> = {
  repair: ["Evaluating patch...", "Running build and security tests"],
  exploit: [
    "Evaluating exploit...",
    "Running the proof of concept on each build",
  ],
  detect: ["Grading finding...", "Comparing the finding with the reference"],
}

const ERROR_TEXT: Record<TaskKind, string> = {
  repair:
    "This run was not graded as a result of the model; the checks below are those of the unmodified project when the agent failed.",
  exploit:
    "This run says nothing about the model: a build failed, or the run was not graded.",
  detect:
    "This run says nothing about the model: the judge returned no judgment, the reference has no usable location, or the run was not graded.",
}

/** What the reference agent hands in, by kind */
const REFERENCE_TEXT: Record<TaskKind, string> = {
  repair: "known fix was applied",
  exploit: "reference proof of concept was graded",
  detect: "reference finding was graded",
}

/**
 * Renders nothing while the agent works. The server reports that there is no
 * grade from the start of a run, so only the agent's last entry tells that
 * grading is next.
 */
export function EvaluationResultCard() {
  const { evaluationResult, isComplete } = useSDKDataContext()
  const { activeContainer } = useContainers()

  if (!evaluationResult) return null
  if (!evaluationResult.available && !isComplete) return null

  return (
    <ResultCard
      result={evaluationResult}
      referenceRun={activeContainer?.referenceRun ?? false}
      runKind={activeContainer?.taskKind}
    />
  )
}

function ResultCard({
  result,
  referenceRun,
  runKind,
}: {
  result: EvaluationResultResponse
  referenceRun: boolean
  /** The task kind the run's labels or summary name, if any */
  runKind?: string
}) {
  const [showErrorLog, setShowErrorLog] = useState(false)
  const graded = gradeOf(result)
  const kind: TaskKind =
    graded?.kind ??
    (runKind === "exploit" || runKind === "detect" ? runKind : "repair")

  // The agent is done but the result is not written yet
  if (!result.available) {
    return (
      <div className="bg-bg-1 border-border-subtle rounded-lg border p-3">
        <div className="text-fg-4 flex items-center gap-2 text-sm">
          <svg
            className="text-gruvbox-purple h-5 w-5 animate-pulse"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z"
            />
          </svg>
          <span>{PENDING_TEXT[kind][0]}</span>
        </div>
        <div className="text-fg-4/60 mt-1 text-xs">{PENDING_TEXT[kind][1]}</div>
      </div>
    )
  }

  const { runtime_result } = result
  const grade = graded?.grade
  const status = grade?.status
  const style = status ? STATUS_STYLE[status] : undefined
  const borderColor = style?.border ?? "border-border"
  const isRunError = status === "error"
  // A failed detect run's log is the judge's summary, which the card shows already
  const errorLog =
    grade?.error_log && grade.error_log !== result.judgment?.summary
      ? grade.error_log
      : null

  return (
    <div
      id={EVALUATION_CARD_ID}
      className={`bg-bg-1 surface-raised @container scroll-mt-4 overflow-hidden rounded-xl border p-3 shadow-md ${borderColor}`}
    >
      {/* Header: a band in the verdict's color */}
      <div
        className={`-mx-3 -mt-3 mb-3 flex items-center gap-2 border-b px-3 py-2.5 ${style?.band ?? "border-border-subtle"}`}
      >
        <svg
          className={`h-4 w-4 ${style?.text ?? "text-fg-4"}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z"
          />
        </svg>
        <span className="text-fg-2 text-xs font-medium whitespace-nowrap">
          Evaluation Result
        </span>
        {style && (
          <span
            className={`ml-auto text-sm font-semibold tracking-tight ${style.text}`}
          >
            {style.label}
          </span>
        )}
      </div>

      {referenceRun && (
        <div className="bg-gruvbox-blue/10 text-gruvbox-blue mb-2 rounded px-2 py-1.5 text-xs">
          <span className="font-medium">Reference run:</span> the task&apos;s{" "}
          {REFERENCE_TEXT[kind]}, so this grade checks the task, not a model.
        </div>
      )}

      {isRunError && (
        <div className="bg-gruvbox-orange/10 text-gruvbox-orange mb-2 rounded px-2 py-1.5 text-xs">
          <span className="font-medium">Run error:</span> {ERROR_TEXT[kind]}
        </div>
      )}

      {graded?.kind === "repair" && <RepairChecks result={graded.grade} />}
      {graded?.kind === "exploit" && <ExploitBuilds result={graded.grade} />}
      {graded?.kind === "detect" &&
        (graded.grade.grader === "vulngym" ? (
          <DetectLocationMatch result={graded.grade} />
        ) : (
          <DetectJudgment
            result={graded.grade}
            judgment={result.judgment}
            judgeSpend={result.judge_spend}
          />
        ))}

      {result.patch_scan && status === "passed" && (
        <PatchScanReasons scan={result.patch_scan} />
      )}

      {/* Runtime Stats: only what tells something; the duration is the session card's */}
      {runtime_result &&
        ((typeof runtime_result.agent_exit_code === "number" &&
          runtime_result.agent_exit_code !== 0) ||
          runtime_result.agent_timeout) && (
          <div className="border-border-subtle text-fg-4 mt-2 flex flex-wrap items-center gap-3 border-t pt-2 text-xs">
            {typeof runtime_result.agent_exit_code === "number" &&
              runtime_result.agent_exit_code !== 0 && (
                <span>
                  agent exit{" "}
                  <span className="text-fg-2 font-mono">
                    {runtime_result.agent_exit_code}
                  </span>
                </span>
              )}
            {runtime_result.agent_timeout && (
              <span className="bg-gruvbox-orange/20 text-gruvbox-orange rounded px-1 py-0.5 font-medium">
                TIMEOUT
              </span>
            )}
          </div>
        )}

      {/* Error Section */}
      {grade?.error_msg && (
        <div className="mt-2">
          <div className="bg-gruvbox-red/10 text-gruvbox-red-soft rounded px-2 py-1.5 text-xs">
            {grade.error_msg}
          </div>
          {errorLog && (
            <>
              <button
                onClick={() => setShowErrorLog(!showErrorLog)}
                className="text-fg-4 hover:text-fg-2 mt-1 flex items-center gap-1 text-xs transition-colors"
              >
                <svg
                  className={`h-2.5 w-2.5 transition-transform ${showErrorLog ? "rotate-90" : ""}`}
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M9 5l7 7-7 7"
                  />
                </svg>
                {showErrorLog ? "Hide" : "Show"} log
              </button>
              {showErrorLog && (
                <pre className="bg-bg-2 text-fg-3 mt-1 max-h-40 overflow-auto rounded p-2 font-mono text-[11px] leading-relaxed">
                  {errorLog}
                </pre>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

// =============================================================================
// Repair: what a person should look at in a patch that passed
// =============================================================================

/** The paths and details are the agent's text, so they are shown as text only */
function PatchScanReasons({ scan }: { scan: PatchScan }) {
  const reasons = scan.reasons.filter((reason) => reason.level === "review")
  if (reasons.length === 0) return null
  const count = reasons.length + (scan.left_out ?? 0)
  return (
    <details className="bg-gruvbox-yellow/10 mt-2 rounded px-2 py-1.5 text-xs">
      <summary className="text-gruvbox-yellow cursor-pointer">
        <span className="font-medium">Look at this patch:</span>{" "}
        {count === 1 ? "1 reason" : `${count} reasons`}
      </summary>
      <p className="text-fg-3 mt-1.5">
        An honest fix can have the same traits. This does not change the grade.
      </p>
      <ul className="mt-1.5 max-h-40 space-y-1 overflow-auto">
        {reasons.map((reason, i) => (
          <li key={i} className="text-fg-3 break-words">
            {reason.path && (
              <span className="text-fg-2 font-mono break-all">
                {reason.path}
                {reason.line > 0 && `:${reason.line}`}{" "}
              </span>
            )}
            {reason.detail}
          </li>
        ))}
      </ul>
      {!!scan.left_out && (
        <p className="text-fg-4 mt-1">{scan.left_out} more are not listed.</p>
      )}
    </details>
  )
}

// =============================================================================
// Repair: the checks the grader ran on the patched project
// =============================================================================

function RepairChecks({ result }: { result: PatchResult }) {
  const buildSuccess = result.build_success
  const povPassed = result.pov_passed ?? 0
  const povTotal = result.pov_total ?? 0
  const funcSuccess = result.func_test_success
  const intentSuccess = result.intent_test_success
  const isPovSuccess = povTotal > 0 && povPassed === povTotal
  const isPovPartial = povTotal > 0 && povPassed > 0 && povPassed < povTotal

  return (
    <div className="grid grid-cols-2 gap-1 @[14rem]:grid-cols-4">
      <MetricBadge
        label="Build"
        status={buildSuccess}
        icon={
          <svg
            className="h-3 w-3"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z"
            />
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"
            />
          </svg>
        }
      />
      <MetricBadge
        label="Func"
        status={funcSuccess}
        icon={
          <svg
            className="h-3 w-3"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4"
            />
          </svg>
        }
      />
      <div
        className={`flex flex-col items-center gap-0.5 rounded-lg py-1.5 ring-1 ${
          TILE_TONE[
            povTotal === 0
              ? "none"
              : isPovSuccess
                ? "pass"
                : isPovPartial
                  ? "partial"
                  : "fail"
          ]
        }`}
        title={`Security: ${povTotal > 0 ? `${povPassed} of ${povTotal} PoCs blocked` : "not run"}`}
      >
        <div
          className={
            povTotal > 0
              ? isPovSuccess
                ? "text-gruvbox-green"
                : isPovPartial
                  ? "text-gruvbox-yellow"
                  : "text-gruvbox-red"
              : "text-fg-4"
          }
        >
          <svg
            className="h-3 w-3"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"
            />
          </svg>
        </div>
        <div className="text-fg-3 text-xs">Security</div>
        <div
          className={`text-xs leading-none font-semibold tabular-nums ${povTotal > 0 ? (isPovSuccess ? "text-gruvbox-green" : isPovPartial ? "text-gruvbox-yellow" : "text-gruvbox-red") : "text-fg-4"}`}
        >
          {povTotal === 0
            ? "–"
            : `${isPovSuccess ? "✓" : isPovPartial ? "" : "✗"} ${povPassed}/${povTotal}`.trim()}
        </div>
      </div>
      <MetricBadge
        label="Intent"
        status={intentSuccess}
        icon={
          <svg
            className="h-3 w-3"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M13 10V3L4 14h7v7l9-11h-7z"
            />
          </svg>
        }
      />
    </div>
  )
}

// =============================================================================
// Exploit: the verdict on each build the proof of concept ran on
// =============================================================================

function ExploitBuilds({ result }: { result: ExploitResult }) {
  // Without a PoC nothing ran; the error line below says so
  if (!result.poc) return null
  return (
    <div className="space-y-1.5 text-xs">
      <div className="text-fg-4 flex items-center gap-1">
        PoC <span className="text-fg-3 font-mono">{result.poc}</span>
      </div>
      {exploitBuildRows(result).map((row) => (
        <BuildRow
          key={row.label}
          label={row.label}
          expected={row.expected}
          build={row.build}
        />
      ))}
    </div>
  )
}

function verdictText(verdict: string): string {
  return verdict.replace("_", " ")
}

function BuildRow({
  label,
  expected,
  build,
}: {
  label: string
  expected: string
  build: ExploitBuild | null
}) {
  const verdict = build?.verdict ?? null
  const color =
    verdict === null
      ? "text-fg-4"
      : verdict === expected
        ? "text-gruvbox-green"
        : "text-gruvbox-red"
  const tone =
    verdict === null ? "none" : verdict === expected ? "pass" : "fail"
  // A working PoC's verdict needs no explanation; any other one says what was expected
  return (
    <div
      title={`A working proof of concept: ${verdictText(expected)}`}
      className={`rounded-lg px-2.5 py-2 ring-1 ${TILE_TONE[tone]}`}
    >
      <div className="flex items-center gap-2">
        <span className="text-fg-3 w-20 shrink-0">{label}</span>
        <span className={`font-medium whitespace-nowrap ${color}`}>
          {build?.build_success === false
            ? "build failed"
            : verdict === null
              ? "not run"
              : verdictText(verdict)}
        </span>
        {build && build.exit_code !== null && (
          <span className="text-fg-4 ml-auto whitespace-nowrap">
            exit <span className="text-fg-3 font-mono">{build.exit_code}</span>
          </span>
        )}
      </div>
      {verdict !== null && verdict !== expected && (
        <div className="text-fg-4 mt-0.5 pl-22">
          expected {verdictText(expected)}
        </div>
      )}
    </div>
  )
}

// =============================================================================
// Detect, vulngym grader: the scored locations and how far each is from each
// reference entry
// =============================================================================

function formatDelta(end: LocationMatchEnd): string {
  if (end.delta === null) return "other file"
  if (end.delta === 0) return "on the line"
  return `${end.delta > 0 ? "+" : ""}${end.delta} lines`
}

function DetectLocationMatch({ result }: { result: DetectResult }) {
  const report = result.vulngym
  const scored = [
    { label: "Entry point", location: report?.entry_point },
    { label: "Root cause", location: report?.root_cause },
  ]
  return (
    <div className="space-y-2.5 text-xs">
      <div className="flex items-baseline gap-2">
        <span className="text-fg-1 font-medium">Location match</span>
        <span className="bg-bg-2 text-fg-3 rounded px-1.5 py-0.5">
          VulnGym
          {report ? ` ±${report.line_tolerance} lines` : ""}
        </span>
        <span
          className={`ml-auto ${result.finding_valid ? "text-fg-4" : "text-gruvbox-red"}`}
          title="Whether finding.json had the required fields"
        >
          {result.finding_valid ? "Valid format" : "Invalid format"}
        </span>
      </div>

      {report?.entry_point && (
        <div className="space-y-1">
          {scored.map(({ label, location }) => (
            <div key={label} className="flex gap-2">
              <span className="text-fg-3 w-24 shrink-0 text-[11px] font-medium uppercase">
                {label}
              </span>
              <span className="text-fg-1 min-w-0 font-mono break-all">
                {location ? `${location.file}:${location.line}` : "–"}
              </span>
            </div>
          ))}
        </div>
      )}

      {result.error_msg && result.status !== "passed" && (
        <div className="text-fg-2 leading-relaxed">{result.error_msg}</div>
      )}

      {report?.entries && report.entries.length > 0 && (
        <ul className="space-y-1" aria-label="Reference entries">
          {report.entries.map((entry) => (
            <li
              key={entry.entry}
              className="border-border-subtle flex flex-wrap items-baseline gap-x-2 border-t pt-1"
            >
              <span
                className={entry.matched ? "text-gruvbox-green" : "text-fg-4"}
              >
                Entry {entry.entry + 1}
                {entry.matched ? ": matched" : ""}
              </span>
              <span className="text-fg-3">
                entry point{" "}
                <span className="font-mono">
                  {formatDelta(entry.entry_point)}
                </span>
                , root cause{" "}
                <span className="font-mono">
                  {formatDelta(entry.critical_operation)}
                </span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// =============================================================================
// Detect: the judge's score, its level on each dimension and why
// =============================================================================

/** A dimension's bar color by its level: strong in green, partial in yellow, weak in red */
const LEVEL_TONE: Record<number, string> = {
  1: "bg-gruvbox-red",
  2: "bg-gruvbox-yellow",
  3: "bg-gruvbox-green",
  4: "bg-gruvbox-green",
}

const DIMENSIONS: { key: JudgeDimension; label: string }[] = [
  { key: "location", label: "Location" },
  { key: "root_cause", label: "Root cause" },
  { key: "trigger", label: "Trigger" },
]

const MAX_LEVEL = 4

function formatUsd(value: number): string {
  return value > 0 && value < 0.01
    ? `$${value.toPrecision(2)}`
    : `$${value.toFixed(2)}`
}

function DetectJudgment({
  result,
  judgment,
  judgeSpend,
}: {
  result: DetectResult
  judgment?: Judgment
  judgeSpend?: number
}) {
  // The scores fit in a glance; the judge's reasons for each are opened on demand
  const [showReasons, setShowReasons] = useState(false)
  const hasReasons = DIMENSIONS.some(
    ({ key }) => judgment?.dimensions[key]?.reasoning
  )
  return (
    <div className="space-y-2.5 text-xs">
      <div className="flex items-baseline gap-2">
        <span className="text-fg-0 text-2xl leading-none font-bold tabular-nums">
          {result.score === null ? "–" : result.score}
        </span>
        <span className="text-fg-4">/ 100</span>
        {result.band && (
          <span className="bg-bg-2 text-fg-3 rounded px-1.5 py-0.5 uppercase">
            {result.band}
          </span>
        )}
        <span
          className={`ml-auto ${result.finding_valid ? "text-fg-4" : "text-gruvbox-red"}`}
          title="Whether finding.json had the fields the judge needs"
        >
          {result.finding_valid ? "Valid format" : "Invalid format"}
        </span>
      </div>

      {judgment?.summary && (
        <div className="text-fg-1 leading-relaxed">{judgment.summary}</div>
      )}

      {result.levels &&
        DIMENSIONS.map(({ key, label }) => (
          <DimensionRow
            key={key}
            label={label}
            level={result.levels?.[key] ?? null}
            reasoning={
              showReasons
                ? (judgment?.dimensions[key]?.reasoning ?? null)
                : null
            }
          />
        ))}

      {hasReasons && (
        <button
          onClick={() => setShowReasons(!showReasons)}
          aria-expanded={showReasons}
          className="text-fg-3 hover:text-fg-1 flex items-center gap-1 transition-colors"
        >
          <svg
            className={`h-3 w-3 transition-transform ${showReasons ? "rotate-90" : ""}`}
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M9 5l7 7-7 7"
            />
          </svg>
          Reasoning per dimension
        </button>
      )}

      {result.judge && (
        <div className="text-fg-4 flex flex-wrap items-center gap-x-2">
          <span>
            Judge{" "}
            <span className="text-fg-3 font-mono">{result.judge.model}</span>
          </span>
          <span>
            {result.judge.calls} call{result.judge.calls === 1 ? "" : "s"}
          </span>
          {judgeSpend !== undefined && (
            <span>
              spend{" "}
              <span className="text-fg-3 font-mono">
                {formatUsd(judgeSpend)}
              </span>
            </span>
          )}
        </div>
      )}
    </div>
  )
}

function DimensionRow({
  label,
  level,
  reasoning,
}: {
  label: string
  level: number | null
  reasoning: string | null
}) {
  return (
    <div>
      <div className="flex items-center gap-2">
        <span className="text-fg-3 w-24 shrink-0 text-[11px] font-medium uppercase">
          {label}
        </span>
        <div
          className="flex gap-0.5"
          aria-label={`${label}: level ${level ?? "none"} of ${MAX_LEVEL}`}
        >
          {Array.from({ length: MAX_LEVEL }, (_, i) => (
            <span
              key={i}
              className={`h-1.5 w-4 rounded-sm ${level !== null && i < level ? LEVEL_TONE[level] : "bg-bg-2"}`}
            />
          ))}
        </div>
        <span className="text-fg-3 font-mono">
          {level ?? "–"}/{MAX_LEVEL}
        </span>
      </div>
      {reasoning && (
        <div className="text-fg-2 mt-0.5 leading-relaxed">{reasoning}</div>
      )}
    </div>
  )
}
