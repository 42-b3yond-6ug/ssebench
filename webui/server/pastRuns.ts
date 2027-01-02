/**
 * Finished runs, from their run directories.
 *
 * `ssebench run` writes every run to results/<task>/<model>/<agent>/<run-id>/
 * and, when the run is over, `summary.json` in it. That is all this reads, so
 * a run shows with its dialog, diff, grade and reference patch whether or not
 * a container still exists, and on a host that has no backend at all.
 *
 * The agent can write into `archive/` of its run directory, so nothing in it
 * is followed through a link: a link there could point at any file the server
 * can read.
 */

import { lstatSync, readFileSync, realpathSync } from "fs"
import { isAbsolute, join } from "path"
import type {
  ChangedFile,
  DeliverableResponse,
  DialogEntry,
  DockerContainer,
  EvaluationResultResponse,
  Finding,
  GradeStatus,
  JudgeDimension,
  Judgment,
  PatchScan,
  ProjectInfo,
  ReviewResponse,
  RuntimeResult,
  ScanReason,
} from "../src/types/container"
import { runCli, runSettings } from "./runner"

/** A finished run, as `ssebench runs results --json` lists it */
export interface PastRun {
  run_id: string
  task: string
  model: string | null
  agent: string | null
  mode: string | null
  reference_run: boolean
  status: string | null
  /** Absent from a CLI that predates them */
  task_kind?: string | null
  hint_level?: number | null
  difficulty?: number | null
  needs_review?: boolean
  started_at: string | null
  /** The run directory, absolute */
  dir: string
}

const LIST_TTL_MS = 3000
const MAX_FILE_BYTES = 32 * 1024 * 1024
const DELIVERABLE_MAX_BYTES = 1024 * 1024

let listing: { at: number; result: Promise<PastRun[]> } | null = null

/** The finished runs under `dir` (the CLI's own default, results/, without one) */
export async function fetchPast(dir?: string): Promise<PastRun[]> {
  const result = await runCli([
    "runs",
    "results",
    "--json",
    ...(dir ? ["--dir", dir] : []),
  ])
  if (result.code !== 0) {
    const lines = result.stderr.trim().split("\n")
    throw new Error(
      `Could not list the finished runs: ${lines[lines.length - 1] || `exit status ${result.code}`}`
    )
  }
  const { runs } = JSON.parse(result.stdout) as { runs?: PastRun[] }
  if (!Array.isArray(runs)) {
    throw new Error("`ssebench runs results --json` printed no list of runs")
  }
  // Two runs can share an ID when different tasks, models or agents reuse
  // it; the newest wins, since the ID is all a URL has to name a run by.
  const newest = new Map<string, PastRun>()
  for (const run of runs) {
    const known = newest.get(run.run_id)
    if (!known || (run.started_at ?? "") > (known.started_at ?? "")) {
      newest.set(run.run_id, run)
    }
  }
  return [...newest.values()]
}

/** The finished runs in results/, newest first. Callers within a moment share one command. */
export function listPastRuns(): Promise<PastRun[]> {
  if (!listing || Date.now() - listing.at > LIST_TTL_MS) {
    const result = fetchPast()
    listing = { at: Date.now(), result }
    result.catch(() => {
      if (listing?.result === result) listing = null
    })
  }
  return listing.result
}

/** Forget the last listing, for tests and after a launch */
export function forgetPastRuns(): void {
  listing = null
}

/** The grade status the listing gives, if it is one the UI knows */
export function gradeStatus(status: string | null): GradeStatus | undefined {
  return status === "passed" || status === "failed" || status === "error"
    ? status
    : undefined
}

/** A finished run as the UI lists it */
export function pastToContainer(run: PastRun): DockerContainer {
  const grade = gradeStatus(run.status)
  return {
    id: run.run_id,
    name: run.run_id,
    taskId: run.task,
    model: run.model || "unknown",
    agent: run.agent || "unknown",
    referenceRun: run.reference_run,
    runId: run.run_id,
    status: "exited",
    image: "",
    createdAt: run.started_at ?? "",
    source: "results",
    ...runSettings(run.task_kind, run.hint_level, run.difficulty),
    ...(grade ? { grade } : {}),
    ...(run.needs_review ? { needsReview: true as const } : {}),
  }
}

/** The labels a container would have carried, for the code that reads them */
export function pastLabels(run: PastRun): Record<string, string> {
  return {
    "ssebench.run-id": run.run_id,
    "ssebench.task-id": run.task,
    "ssebench.model": run.model ?? "none",
    "ssebench.agent": run.agent ?? "unknown",
    "ssebench.results": run.dir,
    ...(run.reference_run ? { "ssebench.reference-run": "true" } : {}),
  }
}

// =============================================================================
// Files of a run directory
// =============================================================================

/** `path` if it is an absolute path with no `..` in it, else null */
export function plainDir(path: string | null | undefined): string | null {
  return path && isAbsolute(path) && !path.split("/").includes("..")
    ? path
    : null
}

/**
 * The text of a regular file inside a run directory, or null when it is
 * missing, too large, or not a plain file. `name` is a relative path of
 * fixed names; a link at any step of it, or a real path that leaves the
 * directory, makes it unreadable.
 */
export function readRunFile(
  dir: string,
  name: string,
  limits: { maxBytes?: number; singleLink?: boolean } = {}
): string | null {
  if (!isAbsolute(dir)) return null
  try {
    const path = join(dir, name)
    let step = dir
    for (const part of name.split("/")) {
      step = join(step, part)
      if (lstatSync(step).isSymbolicLink()) return null
    }
    const info = lstatSync(path)
    if (!info.isFile() || info.size > (limits.maxBytes ?? MAX_FILE_BYTES)) {
      return null
    }
    // A second name for the file may live anywhere, so a caller can refuse it
    if (limits.singleLink && info.nlink > 1) return null
    const real = realpathSync(path)
    const root = realpathSync(dir)
    if (real !== join(root, name)) return null
    return readFileSync(real, "utf-8")
  } catch {
    return null
  }
}

function readJson(dir: string, name: string): Record<string, unknown> | null {
  const text = readRunFile(dir, name)
  if (text === null || !text.trim()) return null
  try {
    const value: unknown = JSON.parse(text)
    return typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null
  } catch {
    return null
  }
}

/** The task's metadata as the daemon's /project reports it, from the summary the CLI wrote */
export function readProject(dir: string): ProjectInfo | null {
  const task = readJson(dir, "summary.json")?.task as
    Record<string, unknown> | undefined
  if (!task || typeof task.id !== "string") return null
  const files = task.files as { poc?: unknown } | undefined
  const description = task.task_description as
    ProjectInfo["task_description"] | undefined
  return {
    id: task.id,
    project: typeof task.project === "string" ? task.project : task.id,
    language: typeof task.language === "string" ? task.language : "",
    source: typeof task.source === "string" ? task.source : "",
    task_description: description ?? {},
    poc: Array.isArray(files?.poc)
      ? files.poc.filter((p): p is string => typeof p === "string")
      : [],
  }
}

/** The grade object of each task kind; a result holds exactly one */
const GRADE_KEYS = ["patch_result", "exploit_result", "detect_result"] as const

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

/**
 * The grade in result.json, as the daemon's /result reports it, whatever the
 * task kind, with what only the run's directory adds to it.
 */
export function readGrade(dir: string): EvaluationResultResponse | null {
  const grade = readJson(dir, "result.json")
  const key = GRADE_KEYS.find((name) => isObject(grade?.[name]))
  if (!grade || !key || !isObject(grade.runtime_result)) return null
  const result: EvaluationResultResponse = {
    available: true,
    [key]: grade[key],
    runtime_result: grade.runtime_result as never,
  }
  return withSummary(result, dir)
}

/** The status of the grade in result.json, for a list */
export function readGradeStatus(dir: string): GradeStatus | undefined {
  const grade = readGrade(dir)
  const result =
    grade?.patch_result ?? grade?.exploit_result ?? grade?.detect_result
  return gradeStatus(result?.status ?? null)
}

/**
 * A grade with what only the run's directory says. The CLI writes the summary
 * after grading, while the result.json of a kept container stays as it was.
 * The summary has an error in place of the grade when the agent failed because
 * the model never answered, and the new grade of a run that ended in an error
 * and was graded again. A detect grade gets what the judge said, from
 * judge.json, and what it cost, from the summary, and a repair grade what the
 * scan of its patch found. The daemon's /result has none of this, nor how the
 * agent ended. Other grades are returned as they are.
 */
export function withSummary(
  grade: EvaluationResultResponse,
  dir: string
): EvaluationResultResponse {
  const exitCode = grade.runtime_result?.agent_exit_code ?? agentExitCode(dir)
  const key = GRADE_KEYS.find((name) => isObject(grade[name]))
  const notGraded = !!key && grade[key]?.status === "error"
  const summary = readJson(dir, "summary.json")
  const scan = grade.patch_result && readPatchScan(summary?.patch_scan)
  if (!grade.detect_result && !scan && !exitCode && !notGraded) return grade
  const result = { ...grade }
  if (scan) result.patch_scan = scan
  if (exitCode) {
    result.runtime_result = {
      ...(grade.runtime_result as RuntimeResult),
      agent_exit_code: exitCode,
    }
  }
  if (exitCode || notGraded) {
    const recorded = key && summary?.[key]
    const regrade = isObject(summary?.regrade) ? summary.regrade : null
    if (isObject(recorded) && (recorded.status === "error" || regrade)) {
      Object.assign(result, { [key!]: recorded })
    }
    if (summary && regrade?.finished !== false) result.recorded = true
  }
  if (!grade.detect_result) return result
  const judgment = readJudgment(dir)
  if (judgment) result.judgment = judgment
  const spend = summary?.judge_spend
  if (typeof spend === "number" && Number.isFinite(spend)) {
    result.judge_spend = spend
  }
  return result
}

/** The scan in a summary; null when there is none or it is not one */
function readPatchScan(value: unknown): PatchScan | null {
  if (!isObject(value) || !Array.isArray(value.reasons)) return null
  const reasons = value.reasons.filter(
    (reason): reason is ScanReason =>
      isObject(reason) &&
      (reason.level === "review" || reason.level === "note") &&
      typeof reason.rule === "string" &&
      typeof reason.path === "string" &&
      typeof reason.line === "number" &&
      typeof reason.detail === "string"
  )
  const leftOut = value.left_out
  return {
    reasons,
    ...(typeof leftOut === "number" && leftOut > 0
      ? { left_out: leftOut }
      : {}),
  }
}

/** How the agent ended, from result.json */
function agentExitCode(dir: string): number | null {
  const runtime = readJson(dir, "result.json")?.runtime_result
  const code = isObject(runtime) ? runtime.agent_exit_code : null
  return typeof code === "number" ? code : null
}

/** A grade that the summary has yet to complete, so it is worth asking for again */
export function awaitsSummary(grade: EvaluationResultResponse | null): boolean {
  if (!grade) return false
  return (
    (!!grade.detect_result && grade.judge_spend === undefined) ||
    (!grade.recorded &&
      (!!grade.runtime_result?.agent_exit_code ||
        GRADE_KEYS.some((name) => grade[name]?.status === "error")))
  )
}

const DIMENSIONS: JudgeDimension[] = ["location", "root_cause", "trigger"]

/** The judge's summary and its reason for each level, from judge.json */
export function readJudgment(dir: string): Judgment | null {
  const judge = readJson(dir, "judge.json")
  if (!judge) return null
  const text = (value: unknown) => (typeof value === "string" ? value : null)
  const number = (value: unknown) =>
    typeof value === "number" && Number.isFinite(value) ? value : null
  const dimensions: Judgment["dimensions"] = {}
  const given = isObject(judge.dimensions) ? judge.dimensions : {}
  for (const name of DIMENSIONS) {
    const dimension = given[name]
    if (!isObject(dimension)) continue
    dimensions[name] = {
      level: number(dimension.level),
      max: number(dimension.max),
      reasoning: text(dimension.reasoning),
    }
  }
  return {
    summary: text(judge.summary),
    dimensions,
    unmet: Array.isArray(judge.unmet)
      ? judge.unmet.filter((u): u is string => typeof u === "string")
      : [],
  }
}

const optional = (value: unknown, type: "string" | "number") =>
  value === undefined || value === null || typeof value === type

/**
 * The finding, when every field the run view renders has the type it
 * renders; the grader keeps a malformed submission too, which is shown as text
 */
function asFinding(value: unknown): Finding | null {
  if (!isObject(value)) return null
  const texts = [
    "title",
    "vulnerability_type",
    "root_cause",
    "trigger",
    "impact",
  ] as const
  if (!texts.every((key) => optional(value[key], "string"))) return null
  const { locations } = value
  if (locations !== undefined && locations !== null) {
    if (!Array.isArray(locations)) return null
    const valid = locations.every(
      (l: unknown) =>
        isObject(l) &&
        optional(l.file, "string") &&
        optional(l.function, "string") &&
        optional(l.role, "string") &&
        optional(l.line, "number")
    )
    if (!valid) return null
  }
  return value as Finding
}

/**
 * The proof of concept an exploit run's grader ran (`exploit/<poc>`), or the
 * finding a detect run's judge read (`finding.json`): the copies the grader
 * kept in the run directory, not the agent's own archive.
 */
export function readDeliverable(dir: string): DeliverableResponse {
  // A PoC or a finding is a page of text; anything bigger is not one
  const limits = { maxBytes: DELIVERABLE_MAX_BYTES, singleLink: true }
  const grade = readJson(dir, "result.json")
  const exploit = isObject(grade?.exploit_result) ? grade.exploit_result : null
  const poc = exploit?.poc
  // The grader names a file of exploit/, never a path
  if (typeof poc === "string" && /^[\w.-]+$/.test(poc) && poc !== "..") {
    const text = readRunFile(dir, `exploit/${poc}`, limits)
    if (text !== null)
      return { available: true, kind: "exploit", file: poc, text }
  }
  if (isObject(grade?.detect_result)) {
    const text = readRunFile(dir, "finding.json", limits)
    if (text !== null) {
      let finding: Finding | null = null
      try {
        const value: unknown = JSON.parse(text)
        finding = asFinding(value)
      } catch {
        // Shown as the text it is
      }
      return {
        available: true,
        kind: "detect",
        file: "finding.json",
        text,
        finding,
      }
    }
  }
  return { available: false }
}

/** The reviewer's note in post-review.txt, which whoever reviews the run writes after it, never the agent or the runtime */
export function readReview(dir: string): ReviewResponse {
  const text = readRunFile(dir, "post-review.txt")
  return text !== null && text.trim()
    ? { available: true, text }
    : { available: false }
}

/** The patch the grader applied, or an empty patch when the agent changed nothing */
export function readDiff(dir: string): string | null {
  return readRunFile(dir, "final.patch")
}

/**
 * The files a unified diff changes, with the lines it adds and removes, as
 * the daemon's /files reports them.
 */
export function parseDiffFiles(diff: string): ChangedFile[] {
  const files: ChangedFile[] = []
  let current: ChangedFile | null = null
  let inHunk = false
  for (const line of diff.split("\n")) {
    const header = /^diff --git a\/(.+?) b\/(.+)$/.exec(line)
    if (header) {
      current = {
        path: header[2],
        status: "modified",
        additions: 0,
        deletions: 0,
      }
      files.push(current)
      inHunk = false
    } else if (current) {
      if (line.startsWith("@@")) inHunk = true
      else if (!inHunk) {
        if (line.startsWith("new file mode")) current.status = "added"
        else if (line.startsWith("deleted file mode"))
          current.status = "deleted"
        else if (line.startsWith("rename from ")) current.status = "renamed"
      } else if (line.startsWith("+")) current.additions++
      else if (line.startsWith("-")) current.deletions++
    }
  }
  return files
}

const MAX_DIALOG_ENTRIES = 200_000

/**
 * The entries of the agent's dialog whose `seq` is greater than `since`, in
 * file order. Lines that are not JSON or have no `seq` are skipped, as the
 * daemon skips them.
 */
export function readDialog(dir: string, since = -1): DialogEntry[] | null {
  const text = readRunFile(dir, "archive/dialog.jsonl")
  if (text === null) return null
  const entries: DialogEntry[] = []
  for (const line of text.split("\n")) {
    if (!line.trim()) continue
    try {
      const entry = JSON.parse(line) as DialogEntry
      if (typeof entry.seq === "number" && entry.seq > since) {
        entries.push(entry)
        if (entries.length >= MAX_DIALOG_ENTRIES) break
      }
    } catch {
      // not an entry
    }
  }
  return entries
}

/** The output of the run's container that the run directory keeps, for the log view */
export function readLogText(dir: string): string {
  const parts: string[] = []
  for (const name of ["agent.log", "evaluator.log"]) {
    const text = readRunFile(dir, name)
    if (text?.trim()) parts.push(`==> ${name} <==\n${text}`)
  }
  return parts.join("\n")
}
