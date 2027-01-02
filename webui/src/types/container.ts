/**
 * Run types for SSEBench WebUI
 */

/**
 * A run as the server lists it: the container of a run on the backend, or a
 * finished run that only its results directory remembers. `id` is the run ID,
 * whichever backend carries it.
 */
export interface DockerContainer {
  id: string
  name: string
  taskId: string
  model: string
  agent: string
  /** The reference agent applied the task's known fix: the grade rates the task, not a model */
  referenceRun: boolean
  /** The run ID: `--run-id`, or the one the CLI made */
  runId: string
  status: "running" | "exited" | "paused" | "created" | "unknown"
  image: string
  createdAt: string
  /**
   * `container` for a run the backend has; `results` for a finished run read
   * from its run directory, which has no container to stop, open or ask.
   */
  source: "container" | "results"
  /** `repair`, `exploit` or `detect`; absent when the run does not say */
  taskKind?: string
  /** 0 to 5; absent when the run does not say */
  hintLevel?: number
  /** 0 to 4; absent when the run does not say */
  difficulty?: number
  /** The grade's status, once the run has one */
  grade?: GradeStatus
  /** The run passed with a patch that the scan flags for a person */
  needsReview?: true
}

/**
 * API response types
 */
export interface ContainersResponse {
  containers: DockerContainer[]
  /** Why the backend's runs are missing, when the server could not list them */
  runnerError?: string
}

/**
 * SDK API types - Data from SDK daemon inside containers
 */

/** Task description from config.yaml */
export interface TaskDescription {
  issue?: string
  crash_report?: string[]
  bug_description?: string
}

/** Project metadata from SDK /project endpoint */
export interface ProjectInfo {
  /** Below hint level 5, an opaque per-run ID: show the container's task ID instead. */
  id: string
  project: string
  language: string
  source: string
  /** Null below hint level 5. */
  task_description: TaskDescription | null
  poc: string[]
  hint_level?: number
}

/** Changed file from SDK /files endpoint */
export interface ChangedFile {
  path: string
  status: "modified" | "added" | "deleted" | "renamed"
  additions: number
  deletions: number
}

/** SDK /files response */
export interface FilesResponse {
  files: ChangedFile[]
}

/** SDK /diff response */
export interface DiffResponse {
  diff: string
}

/** SDK health check response */
export interface SDKHealthResponse {
  healthy: boolean
  sdkUrl?: string
  reason?: string
}

/** SDK version response */
export interface SDKVersionResponse {
  version: string
}

// =============================================================================
// Agent Dialog Types - Real-time agent conversation log
// =============================================================================

/** Base interface for all dialog entries */
interface DialogEntryBase {
  seq: number
  ts: string
}

/** Session initialization entry */
export interface InitEntry extends DialogEntryBase {
  type: "init"
  data: {
    task: string
    cwd: string
    model: string
    agent: string
  }
}

/** User prompt entry (the task given to the agent) */
export interface PromptEntry extends DialogEntryBase {
  type: "prompt"
  content: string
}

/** Assistant message entry */
export interface MessageEntry extends DialogEntryBase {
  type: "message"
  role: "assistant"
  content: string
  tokens?: {
    in: number
    out: number
  }
}

/** Thinking/reasoning entry (collapsible in UI) */
export interface ThinkingEntry extends DialogEntryBase {
  type: "thinking"
  content: string
}

/** Tool call entry - tracks tool execution status */
export interface ToolEntry extends DialogEntryBase {
  type: "tool"
  tool_id: string
  name: string
  status: "running" | "success" | "error"
  args?: Record<string, unknown>
  result?: string
  error?: string
}

/** Session completion entry */
export interface CompleteEntry extends DialogEntryBase {
  type: "complete"
  status: "success" | "error" | "timeout"
  turns: number
  duration_ms: number
  total_tokens: {
    in: number
    out: number
  }
  message?: string
}

/** Union type for all dialog entries */
export type DialogEntry =
  | InitEntry
  | PromptEntry
  | MessageEntry
  | ThinkingEntry
  | ToolEntry
  | CompleteEntry

/** SDK /agent/dialog response */
export interface DialogResponse {
  entries: DialogEntry[]
}

// =============================================================================
// Evaluation Result Types - Result after agent finishes
// =============================================================================

/** The verdict of a run, which only the evaluator works out */
export type GradeStatus = "passed" | "failed" | "error"

/** Patch evaluation result */
export interface PatchResult {
  /** `error`: not graded, or the agent failed without an answer or while the proxy restarted. Absent from older results. */
  status?: GradeStatus
  build_success: boolean | null
  pov_passed: number | null
  pov_total: number | null
  func_test_success: boolean | null
  intent_test_success: boolean | null
  error_msg: string | null
  error_log: string | null
}

/** One build an exploit run ran the proof of concept on */
export interface ExploitBuild {
  build_success: boolean | null
  /** `triggered`, `not_triggered`, `error` or `timeout` */
  verdict: string | null
  exit_code: number | null
}

/** The grade of an exploit run */
export interface ExploitResult {
  status: GradeStatus
  /** The file name that was graded; null when the agent left no usable file */
  poc: string | null
  /** Null when the build did not run */
  vulnerable: ExploitBuild | null
  patched: ExploitBuild | null
  /** Absent from graders that run no decoy */
  decoy?: ExploitBuild | null
  error_msg: string | null
  error_log: string | null
}

/** The judge's dimensions, each 0 to 4 */
export type JudgeDimension = "location" | "root_cause" | "trigger"

/** How a detect run's finding is graded */
export type DetectGrader = "vulngym" | "judge"

/** One end of a reference entry, as the finding's location compares with it */
export interface LocationMatchEnd {
  file: string
  /** The reference's line, a number or a range such as "120-134" */
  line: number | string
  matched: boolean
  /** The finding's line minus the nearest reference line, 0 inside a range; null when the files differ */
  delta: number | null
}

/** A finding location that the vulngym grader scores */
export interface ScoredLocation {
  file: string
  line: number
  /** Its position in the finding's locations */
  location: number
}

/** What the vulngym grader compared, from detect_result.vulngym */
export interface LocationMatch {
  line_tolerance: number
  /** Absent when the finding lacks an entry point or a root-cause location */
  entry_point?: ScoredLocation
  root_cause?: ScoredLocation
  entries?: {
    entry: number
    matched: boolean
    entry_point: LocationMatchEnd
    critical_operation: LocationMatchEnd
  }[]
  skipped_entries?: number[]
}

/** The grade of a detect run */
export interface DetectResult {
  status: GradeStatus
  /** Absent in a grade from before the vulngym grader, which the judge made */
  grader?: DetectGrader
  finding_valid: boolean
  /** 0 to 100; null when the judge returned nothing */
  score: number | null
  /** `exact`, `close`, `partial` or `miss` */
  band: string | null
  levels: Record<JudgeDimension, number> | null
  judge: { model: string; calls: number; rubric: string } | null
  vulngym?: LocationMatch | null
  error_msg: string | null
  error_log: string | null
}

/** What the judge said, from the run's judge.json */
export interface Judgment {
  summary: string | null
  dimensions: Partial<
    Record<
      JudgeDimension,
      { level: number | null; max: number | null; reasoning: string | null }
    >
  >
  /** The parts of the pass rule the finding missed */
  unmet: string[]
}

/** Runtime statistics */
export interface RuntimeResult {
  agent_duration: number
  agent_timeout: boolean
  evaluator_timeout: boolean
  /** The agent's exit status; absent or null when it was not recorded. */
  agent_exit_code?: number | null
}

/** A reviewer's note on a finished run, from its `post-review.txt` */
export type ReviewResponse =
  { available: true; text: string } | { available: false }

/** A detect run's finding, as the agent wrote it to finding.json */
export interface Finding {
  title?: string
  vulnerability_type?: string
  locations?: {
    file?: string
    function?: string
    line?: number
    role?: string
  }[]
  root_cause?: string
  trigger?: string
  impact?: string
}

/**
 * What an exploit or detect run hands in instead of a patch, as the grader
 * kept it in the run directory: the proof of concept it ran, or the finding
 * it judged. A repair run's deliverable is its diff, so it has none here.
 */
export type DeliverableResponse =
  | { available: true; kind: "exploit"; file: string; text: string }
  | {
      available: true
      kind: "detect"
      file: string
      text: string
      /** Null when the file is not a JSON object */
      finding: Finding | null
    }
  | { available: false }

/** One thing in a patch that a person should look at, or that helps them */
export interface ScanReason {
  level: "review" | "note"
  rule: string
  /** From the patch, like `detail`: text that the agent wrote */
  path: string
  /** 0 for the whole file */
  line: number
  detail: string
}

/** What `ssebench` found in the patch of a repair run; it has no part in the grade */
export interface PatchScan {
  reasons: ScanReason[]
  /** How many more reasons the scan found than it keeps */
  left_out?: number
}

/**
 * SDK /result response, or the run directory's grade. It holds the grade
 * object of the run's task kind; the run directory adds the judgment and the
 * judge's spend of a detect run.
 */
export interface EvaluationResultResponse {
  available: boolean
  patch_result?: PatchResult
  exploit_result?: ExploitResult
  detect_result?: DetectResult
  runtime_result?: RuntimeResult
  judgment?: Judgment
  /** US dollars; present once the run's summary records it */
  judge_spend?: number
  /** Present once the run's summary records one */
  patch_scan?: PatchScan
  /**
   * The run's summary has been looked at; only for a run whose agent failed,
   * since the summary can say that the model is not to blame
   */
  recorded?: true
}

/**
 * Everything the run view needs for one finished run, as the static export
 * writes it to data/runs/<run-id>.json (see server/staticExport.ts).
 */
export interface StaticRunData {
  container: DockerContainer
  project: ProjectInfo | null
  /** The patch the grader applied; null when the run left none */
  diff: string | null
  files: ChangedFile[]
  dialog: DialogEntry[]
  result: EvaluationResultResponse | null
  referencePatch: string
  review: ReviewResponse
  deliverable: DeliverableResponse
  /** The component logs the run directory keeps, as the log view shows them */
  logs: string
}
