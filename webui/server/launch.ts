/**
 * Launch Module - Task launcher for SSEBench
 *
 * Supports multiple concurrent launches, each tracked independently.
 *
 * Handles:
 * - Fetching available tasks (local/remote), models, and agents
 * - Spawning benchmark subprocesses
 * - Tracking launch status per launch_id
 * - Broadcasting tagged status/log messages over WebSocket
 */

import { spawn, type ServerWebSocket, type Subprocess } from "bun"
import { readdirSync, readFileSync, existsSync } from "fs"
import { join } from "path"
import {
  DEFAULT_HINT_LEVEL,
  DEFAULT_TASK_KIND,
  HINT_LEVEL_NAMES,
  LEVELS_WITHOUT_HINTS,
  isHintLevel,
  isTaskKind,
  taskKinds,
  type TaskKind,
} from "../src/lib/taskKinds"
import type { AgentSetting, RunOptions } from "../src/types/launch"
import { settingAccepts } from "../src/lib/agentSettings"
import { loadCatalogTasks, resolveCatalog, type CatalogTask } from "./catalog"
import { ssebenchPath } from "./config"
import {
  listRuns,
  refreshRuns,
  runCli,
  runnerCommand,
  runnerEnv,
} from "./runner"

// =============================================================================
// Configuration
// =============================================================================

// Read once: the paths below do not change while the server runs.
const SSEBENCH_PATH = ssebenchPath()
export const LOCAL_TASKS_PATH =
  process.env.SSEBENCH_LOCAL_TASKS || join(SSEBENCH_PATH, "datasets", "pilot")
const MODELS_PATH = join(SSEBENCH_PATH, "models")
const AGENTS_PATH = join(SSEBENCH_PATH, "agents")
const PLUGINS_FILE = join(SSEBENCH_PATH, "runtime", "plugins", "plugins.yaml")

/** The agent that applies the task's known fix and makes no model calls */
export const REFERENCE_AGENT = "reference"

// Task catalog for the "Catalog" source, handed to the CLI as --catalog so
// that both read the same one.
export const CATALOG = resolveCatalog(
  process.env,
  join(SSEBENCH_PATH, "datasets", "pilot", "manifest.json")
)

export const CATALOG_NOT_CONFIGURED =
  "Task catalog not configured: set SSEBENCH_CATALOG for the webui server"

// =============================================================================
// Types
// =============================================================================

type Task = CatalogTask

export interface LaunchConfig {
  task: string
  /** Absent for the reference agent, which uses none */
  model?: string
  agent: string
  mode: "sandbox" | "sidecar"
  source: "local" | "remote"
  timeout?: number
  difficulty?: number
  egress?: "restricted" | "open"
  /** Plugins to run instead of those plugins.yaml enables; sandbox mode only */
  plugins?: string[]
  taskKind?: TaskKind
  hintLevel?: number
  /** detect only; `judge` only, since the location match is the CLI's default */
  detectGrader?: "judge"
  /** detect with the judge grader only */
  judgeModel?: string
  /** detect only; US dollars */
  judgeBudget?: number
  /** Values of settings the agent declares, by name */
  agentSettings?: Record<string, number>
}

interface LaunchStatus {
  launch_id: string
  status: "launching" | "running" | "failed"
  containerId?: string
  error?: string
  command: string
  taskId: string
  startTime: string
}

// =============================================================================
// Per-launch state
// =============================================================================

interface LaunchEntry {
  status: LaunchStatus
  process: Subprocess | null
  output: string[]
  containerCheckInterval: ReturnType<typeof setInterval> | null
}

/** Maximum number of log lines to keep per launch */
const MAX_LAUNCH_OUTPUT_LINES = 5000

// =============================================================================
// State — Map of concurrent launches
// =============================================================================

const launches: Map<string, LaunchEntry> = new Map()

/** WebSocket clients subscribed to launch updates */
const launchSubscribers: Set<ServerWebSocket<unknown>> = new Set()

// =============================================================================
// WebSocket broadcast helpers
// =============================================================================

/**
 * Broadcast a status update for a specific launch to all subscribers.
 * Message format: { type: "status", launch_id: string, data: LaunchStatus }
 */
function broadcastStatus(launchId: string): void {
  const entry = launches.get(launchId)
  if (!entry) return

  const message = JSON.stringify({
    type: "status",
    launch_id: launchId,
    data: entry.status,
  })

  for (const ws of launchSubscribers) {
    try {
      ws.send(message)
    } catch (error) {
      console.error("Failed to send status to subscriber:", error)
      launchSubscribers.delete(ws)
    }
  }
}

/**
 * Broadcast a log line for a specific launch to all subscribers.
 * Message format: { type: "log", launch_id: string, data: string }
 */
function broadcastLog(launchId: string, line: string): void {
  const message = JSON.stringify({
    type: "log",
    launch_id: launchId,
    data: line,
  })

  for (const ws of launchSubscribers) {
    try {
      ws.send(message)
    } catch (error) {
      console.error("Failed to send log to subscriber:", error)
      launchSubscribers.delete(ws)
    }
  }
}

/**
 * Broadcast a "cleared" event when a launch is removed.
 * Message format: { type: "cleared", launch_id: string }
 */
function broadcastCleared(launchId: string): void {
  const message = JSON.stringify({
    type: "cleared",
    launch_id: launchId,
  })

  for (const ws of launchSubscribers) {
    try {
      ws.send(message)
    } catch (error) {
      console.error("Failed to send cleared to subscriber:", error)
      launchSubscribers.delete(ws)
    }
  }
}

// =============================================================================
// Container Check (per-launch)
// =============================================================================

function startContainerCheck(launchId: string): void {
  const entry = launches.get(launchId)
  if (!entry || entry.containerCheckInterval) return
  if (entry.status.status !== "launching") return

  console.log(`[launch:${launchId}] Starting container check interval`)

  entry.containerCheckInterval = setInterval(async () => {
    const e = launches.get(launchId)
    if (!e || e.status.status !== "launching") {
      stopContainerCheck(launchId)
      return
    }

    await findRunContainer(launchId)
  }, 2000)
}

/**
 * Look for the container of a launch by the run ID it passed to the CLI and
 * mark the launch running when it exists. Task IDs do not identify a run:
 * other launches, other users and other Compose projects share them.
 */
export async function findRunContainer(launchId: string): Promise<boolean> {
  const entry = launches.get(launchId)
  if (!entry || entry.status.status !== "launching") return false
  try {
    // The list is shared for a moment, and a run that has just started may
    // not be in it yet
    refreshRuns()
    const { runs } = await listRuns()
    const match = runs.find((run) => run.run_id === launchId)
    if (!match) return false
    console.log(
      `[launch:${launchId}] Container ready: ${match.name} (task: ${entry.status.taskId})`
    )
    setLaunchRunning(launchId, match.run_id)
    return true
  } catch (error) {
    console.error(`[launch:${launchId}] Failed to check containers:`, error)
    return false
  }
}

function stopContainerCheck(launchId: string): void {
  const entry = launches.get(launchId)
  if (!entry?.containerCheckInterval) return

  console.log(`[launch:${launchId}] Stopping container check interval`)
  clearInterval(entry.containerCheckInterval)
  entry.containerCheckInterval = null
}

// =============================================================================
// Data Fetching Functions (unchanged)
// =============================================================================

/** A YAML file as a mapping, or null when it is missing or is not one */
function readYamlMapping(path: string): Record<string, unknown> | null {
  try {
    const value = Bun.YAML.parse(readFileSync(path, "utf-8"))
    return typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null
  } catch {
    return null
  }
}

/** A local task, with what its sse/config.yaml says about it */
function localTask(id: string): Task {
  const config = readYamlMapping(
    join(LOCAL_TASKS_PATH, id, "sse", "config.yaml")
  )
  if (!config) {
    return {
      id,
      kinds: [DEFAULT_TASK_KIND],
      hint_levels: [...LEVELS_WITHOUT_HINTS],
    }
  }
  const text = (value: unknown) =>
    typeof value === "string" ? value : undefined
  return {
    id,
    language: text(config.language),
    project: text(config.project),
    kinds: taskKinds(config.kinds),
    // Levels 1 to 4 come from the hints file; 0 and 5 need none
    hint_levels: config.hints
      ? HINT_LEVEL_NAMES.map((_, level) => level)
      : [...LEVELS_WITHOUT_HINTS],
  }
}

export function getLocalTasks(): Task[] {
  if (!existsSync(LOCAL_TASKS_PATH)) {
    return []
  }

  try {
    const entries = readdirSync(LOCAL_TASKS_PATH, { withFileTypes: true })
    return entries
      .filter((e) => e.isDirectory() || e.isSymbolicLink())
      .filter((e) => !e.name.startsWith(".") && e.name !== "generate.sh")
      .map((e) => localTask(e.name))
  } catch (error) {
    console.error("Failed to read local tasks:", error)
    return []
  }
}

export function isCatalogConfigured(): boolean {
  return CATALOG !== null
}

export async function getRemoteTasks(): Promise<Task[]> {
  if (!CATALOG) {
    throw new Error(CATALOG_NOT_CONFIGURED)
  }

  try {
    return await loadCatalogTasks(CATALOG.location)
  } catch (error) {
    console.error("Failed to read the task catalog:", error)
    throw error
  }
}

export function getModels(): string[] {
  if (!existsSync(MODELS_PATH)) {
    return []
  }

  try {
    const files = readdirSync(MODELS_PATH).filter(
      (f) => f.endsWith(".yaml") || f.endsWith(".yml")
    )
    const models: string[] = []

    for (const file of files) {
      const content = readFileSync(join(MODELS_PATH, file), "utf-8")
      const matches = content.matchAll(/model_name:\s*(.+)/g)
      for (const match of matches) {
        const modelName = match[1].trim()
        if (modelName && !models.includes(modelName)) {
          models.push(modelName)
        }
      }
    }

    return models.sort()
  } catch (error) {
    console.error("Failed to read models:", error)
    return []
  }
}

export function getAgents(): string[] {
  if (!existsSync(AGENTS_PATH)) {
    return []
  }

  try {
    const entries = readdirSync(AGENTS_PATH, { withFileTypes: true })
    return entries
      .filter((e) => e.isDirectory())
      .filter((e) => !e.name.startsWith("."))
      .map((e) => e.name)
      .sort()
  } catch (error) {
    console.error("Failed to read agents:", error)
    return []
  }
}

/** `value` if it is a finite number, else undefined */
function finite(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined
}

/**
 * The settings each agent declares in its agent.yaml, for `ssebench run
 * --agent-setting`. Agents that declare none are left out; `ssebench run`
 * validates the file.
 */
export function getAgentSettings(): Record<string, AgentSetting[]> {
  const declared: Record<string, AgentSetting[]> = {}
  for (const agent of getAgents()) {
    const config = readYamlMapping(join(AGENTS_PATH, agent, "agent.yaml"))
    if (!Array.isArray(config?.settings)) continue
    const settings: AgentSetting[] = []
    for (const item of config.settings as unknown[]) {
      if (typeof item !== "object" || item === null) continue
      const s = item as Record<string, unknown>
      if (typeof s.name !== "string" || !SETTING_NAME.test(s.name)) continue
      if (s.type !== "integer" && s.type !== "number") continue
      settings.push({
        name: s.name,
        type: s.type,
        description:
          typeof s.description === "string" ? s.description.trim() : undefined,
        minimum: finite(s.minimum),
        exclusive_minimum: finite(s.exclusive_minimum),
        maximum: finite(s.maximum),
      })
    }
    if (settings.length > 0) declared[agent] = settings
  }
  return declared
}

// =============================================================================
// What the CLI's `run` offers
// =============================================================================

/** Every option; what a CLI from this checkout offers */
export const ALL_RUN_OPTIONS: RunOptions = {
  taskKind: true,
  judge: true,
  detectGrader: true,
  hintLevel: true,
  agentSetting: true,
}

/** The options that the help of `ssebench run` lists */
export function parseRunHelp(help: string): RunOptions {
  return {
    taskKind: /--task-kind\b/.test(help),
    judge: /--judge-model\b/.test(help) && /--judge-budget\b/.test(help),
    detectGrader: /--detect-grader\b/.test(help),
    hintLevel: /--hint-level\b/.test(help),
    agentSetting: /--agent-setting\b/.test(help),
  }
}

let runOptions: Promise<RunOptions> | null = null

/**
 * The options the CLI offers, from `ssebench run --help`, asked once. The
 * server can drive an older CLI (SSEBENCH_CLI), so a launch only offers what
 * that CLI takes. Agent settings also need a backend that can hand them to
 * the run, which `ssebench runs list` says. A CLI that cannot answer offers
 * none of them, and is asked again next time.
 */
export function getRunOptions(): Promise<RunOptions> {
  if (!runOptions) {
    const probe = runCli(["run", "--help"]).then(async (result) => {
      if (result.code !== 0) throw new Error(result.stderr.trim())
      const offered = parseRunHelp(result.stdout)
      if (offered.agentSetting) {
        const backend = await listRuns().catch(() => null)
        offered.agentSetting = backend?.supports_agent_settings === true
      }
      return offered
    })
    runOptions = probe
    probe.catch(() => {
      if (runOptions === probe) runOptions = null
    })
  }
  return runOptions.catch(() => parseRunHelp(""))
}

/** Forget what the CLI offers, for tests */
export function forgetRunOptions(): void {
  runOptions = null
}

export interface PluginInfo {
  name: string
  /** plugins.yaml runs it in every run */
  enabled: boolean
  hook: string
  /** It gets the run's LiteLLM endpoint, key and model */
  llm: boolean
}

/**
 * The plugins that runtime/plugins/plugins.yaml declares, in file order. The
 * file is a flat list of `- name:` entries, and `ssebench run` validates it.
 */
export function getPlugins(): PluginInfo[] {
  if (!existsSync(PLUGINS_FILE)) return []
  try {
    const plugins: PluginInfo[] = []
    for (const line of readFileSync(PLUGINS_FILE, "utf-8").split("\n")) {
      const name = line.match(/^-\s+name:\s*([A-Za-z0-9._-]+)\s*$/)
      if (name) {
        plugins.push({ name: name[1], enabled: false, hook: "", llm: false })
        continue
      }
      const field = line.match(/^\s+(enabled|hook|llm):\s*([A-Za-z0-9-]+)\s*$/)
      const current = plugins[plugins.length - 1]
      if (!field || !current) continue
      if (field[1] === "hook") current.hook = field[2]
      else current[field[1] as "enabled" | "llm"] = field[2] === "true"
    }
    return plugins
  } catch (error) {
    console.error("Failed to read plugins:", error)
    return []
  }
}

export function hasLocalBenchmarks(): boolean {
  return getLocalTasks().length > 0
}

// =============================================================================
// Launch Request Validation
// =============================================================================

const TASK_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
/** As the CLI's agent.yaml schema has it */
const SETTING_NAME = /^[A-Z][A-Z0-9_]*$/
const MAX_TIMEOUT_SECONDS = 7 * 24 * 60 * 60
const MAX_DIFFICULTY = 4

export type LaunchValidation =
  { ok: true; config: LaunchConfig } | { ok: false; error: string }

/**
 * Validate a launch request body. Models, agents and local tasks must be
 * ones this server lists; remote task IDs must be plain identifiers. The
 * task kind and the hint level are passed on only when they are not the
 * defaults, and an option that `runOptions` says the CLI lacks is refused.
 */
export function validateLaunchConfig(
  input: unknown,
  runOptions: RunOptions = ALL_RUN_OPTIONS
): LaunchValidation {
  const fail = (error: string): LaunchValidation => ({ ok: false, error })

  if (typeof input !== "object" || input === null) {
    return fail("Invalid launch request")
  }
  const { task, model, agent, mode, source, timeout, difficulty, egress } =
    input as Record<string, unknown>
  const { plugins, taskKind, hintLevel, judgeModel, judgeBudget } =
    input as Record<string, unknown>
  const { detectGrader } = input as Record<string, unknown>
  const agentSettings = (input as Record<string, unknown>).agentSettings

  if (!task || !agent || !mode || !source) {
    return fail("Missing required fields")
  }
  if (source !== "local" && source !== "remote") {
    return fail("Invalid source: expected local or remote")
  }
  if (mode !== "sandbox" && mode !== "sidecar") {
    return fail("Invalid mode: expected sandbox or sidecar")
  }
  if (typeof agent !== "string" || !getAgents().includes(agent)) {
    return fail("Unknown agent")
  }
  // The reference agent makes no model calls; any model sent is ignored.
  const needsModel = agent !== REFERENCE_AGENT
  if (needsModel) {
    if (!model) return fail("Missing required fields")
    if (typeof model !== "string" || !getModels().includes(model)) {
      return fail("Unknown model")
    }
  }
  if (typeof task !== "string" || !TASK_ID_PATTERN.test(task)) {
    return fail("Invalid task ID")
  }
  // A remote task's kinds and levels are left to the CLI, which refuses
  // those the task does not declare before it starts anything.
  const local =
    source === "local" ? getLocalTasks().find((t) => t.id === task) : undefined
  if (source === "local" && !local) {
    return fail("Unknown local task")
  }
  if (source === "remote" && !isCatalogConfigured()) {
    return fail(CATALOG_NOT_CONFIGURED)
  }

  const config: LaunchConfig = { task, agent, mode, source }
  if (needsModel) config.model = model as string
  if (egress !== undefined && egress !== null) {
    if (egress !== "restricted" && egress !== "open") {
      return fail("Invalid egress: expected restricted or open")
    }
    config.egress = egress
  }
  if (plugins !== undefined && plugins !== null) {
    if (
      !Array.isArray(plugins) ||
      !plugins.every((name) => typeof name === "string")
    ) {
      return fail("Invalid plugins: expected a list of plugin names")
    }
    const known = getPlugins().map((p) => p.name)
    if (!plugins.every((name) => known.includes(name))) {
      return fail("Unknown plugin")
    }
    if (plugins.length > 0 && mode !== "sandbox") {
      return fail("Plugins apply to sandbox mode only")
    }
    if (plugins.length > 0) config.plugins = [...new Set(plugins)]
  }
  if (timeout !== undefined && timeout !== null) {
    if (
      typeof timeout !== "number" ||
      !Number.isInteger(timeout) ||
      timeout <= 0 ||
      timeout > MAX_TIMEOUT_SECONDS
    ) {
      return fail(
        `Invalid timeout: expected whole seconds from 1 to ${MAX_TIMEOUT_SECONDS}`
      )
    }
    config.timeout = timeout
  }
  if (difficulty !== undefined && difficulty !== null) {
    if (
      typeof difficulty !== "number" ||
      !Number.isInteger(difficulty) ||
      difficulty < 0 ||
      difficulty > MAX_DIFFICULTY
    ) {
      return fail(`Invalid difficulty: expected 0 to ${MAX_DIFFICULTY}`)
    }
    config.difficulty = difficulty
  }

  const kind = taskKind ?? DEFAULT_TASK_KIND
  if (!isTaskKind(kind)) {
    return fail("Invalid task kind: expected repair, exploit or detect")
  }
  if (local && !local.kinds?.includes(kind)) {
    return fail(`Task ${task} does not support task kind ${kind}`)
  }
  if (kind !== DEFAULT_TASK_KIND) {
    if (!runOptions.taskKind) return fail("This ssebench has no --task-kind")
    config.taskKind = kind
  }

  const level = hintLevel ?? DEFAULT_HINT_LEVEL
  if (!isHintLevel(level)) {
    return fail("Invalid hint level: expected 0 to 5")
  }
  if (local && !local.hint_levels?.includes(level)) {
    return fail(`Task ${task} does not support hint level ${level}`)
  }
  if (level !== DEFAULT_HINT_LEVEL) {
    if (!runOptions.hintLevel) return fail("This ssebench has no --hint-level")
    config.hintLevel = level
  }

  // A detect run is graded by the location match unless it names the judge;
  // a CLI without --detect-grader judges every detect run.
  if (detectGrader !== undefined && detectGrader !== null) {
    if (detectGrader !== "vulngym" && detectGrader !== "judge") {
      return fail("Unknown detect grader")
    }
    if (kind !== "detect") return fail("Only detect runs have a grader")
    if (!runOptions.detectGrader) {
      return fail("This ssebench has no --detect-grader")
    }
    if (detectGrader === "judge") config.detectGrader = detectGrader
  }
  const judged =
    kind === "detect" &&
    (!runOptions.detectGrader || config.detectGrader === "judge")
  // Only a run graded by the judge has one. Without a model here, the CLI
  // takes SSEBENCH_JUDGE_MODEL, or refuses the run.
  const hasJudge =
    (judgeModel !== undefined && judgeModel !== null) ||
    (judgeBudget !== undefined && judgeBudget !== null)
  if (hasJudge) {
    if (kind !== "detect") return fail("Only detect runs have a judge")
    if (!runOptions.judge) return fail("This ssebench has no --judge-model")
    if (!judged) return fail("Only detect runs graded by the judge have one")
  }
  if (judgeModel !== undefined && judgeModel !== null) {
    if (typeof judgeModel !== "string" || !getModels().includes(judgeModel)) {
      return fail("Unknown judge model")
    }
    config.judgeModel = judgeModel
  }
  if (judgeBudget !== undefined && judgeBudget !== null) {
    if (
      typeof judgeBudget !== "number" ||
      !Number.isFinite(judgeBudget) ||
      judgeBudget <= 0
    ) {
      return fail("Invalid judge budget: expected more than 0 US dollars")
    }
    config.judgeBudget = judgeBudget
  }

  if (agentSettings !== undefined && agentSettings !== null) {
    if (typeof agentSettings !== "object" || Array.isArray(agentSettings)) {
      return fail("Invalid agent settings: expected values by name")
    }
    const entries = Object.entries(agentSettings as Record<string, unknown>)
    if (entries.length > 0 && !runOptions.agentSetting) {
      return fail("This ssebench has no --agent-setting")
    }
    const declared = getAgentSettings()[agent] ?? []
    for (const [name, value] of entries) {
      const setting = declared.find((s) => s.name === name)
      if (!setting) return fail(`Agent ${agent} has no setting ${name}`)
      if (!settingAccepts(setting, value)) {
        return fail(`Invalid value for ${name}`)
      }
    }
    if (entries.length > 0) {
      config.agentSettings = Object.fromEntries(entries) as Record<
        string,
        number
      >
    }
  }
  return { ok: true, config }
}

/**
 * Arguments for `ssebench` that run one benchmark. Values are attached with
 * `=` so none can be read as an option of its own. `runId` labels the run's
 * containers, so the launch can tell them from every other container.
 */
export function buildLaunchArgs(config: LaunchConfig, runId: string): string[] {
  const args = ["run"]
  if (config.model !== undefined) args.push(`--model=${config.model}`)
  args.push(
    `--agent=${config.agent}`,
    `--task=${config.task}`,
    `--mode=${config.mode}`,
    `--run-id=${runId}`,
    "--keep-container"
  )

  if (config.source === "local") {
    args.push(`--local=${LOCAL_TASKS_PATH}`)
  } else if (CATALOG) {
    args.push(`--catalog=${CATALOG.location}`)
  }

  if (config.timeout !== undefined) {
    args.push(`--timeout=${config.timeout}`)
  }

  if (config.difficulty !== undefined) {
    args.push(`--difficulty=${config.difficulty}`)
  }

  if (config.egress !== undefined) {
    args.push(`--egress=${config.egress}`)
  }

  for (const plugin of config.plugins ?? []) {
    args.push(`--plugin=${plugin}`)
  }

  if (config.taskKind !== undefined) {
    args.push(`--task-kind=${config.taskKind}`)
  }
  if (config.hintLevel !== undefined) {
    args.push(`--hint-level=${config.hintLevel}`)
  }
  if (config.detectGrader !== undefined) {
    args.push(`--detect-grader=${config.detectGrader}`)
  }
  if (config.judgeModel !== undefined) {
    args.push(`--judge-model=${config.judgeModel}`)
  }
  if (config.judgeBudget !== undefined) {
    args.push(`--judge-budget=${config.judgeBudget}`)
  }
  for (const [name, value] of Object.entries(config.agentSettings ?? {})) {
    args.push(`--agent-setting=${name}=${value}`)
  }

  return args
}

// =============================================================================
// Launch State Accessors
// =============================================================================

/** Get status of a specific launch */
export function getLaunchStatus(launchId: string): LaunchStatus | null {
  return launches.get(launchId)?.status ?? null
}

/** Get all active launch statuses */
export function getAllLaunchStatuses(): LaunchStatus[] {
  return Array.from(launches.values()).map((e) => e.status)
}

/** Get logs for a specific launch */
export function getLaunchOutput(launchId: string): string[] {
  return launches.get(launchId)?.output ?? []
}

// =============================================================================
// Launch State Mutations
// =============================================================================

/** Update a launch status to "running" with a container ID (once only) */
function setLaunchRunning(launchId: string, containerId: string): void {
  const entry = launches.get(launchId)
  if (!entry) return

  // Only transition from "launching" → "running" once.
  // Guards against concurrent containerCheckInterval ticks.
  if (entry.status.status !== "launching") return

  entry.status.status = "running"
  entry.status.containerId = containerId
  stopContainerCheck(launchId)
  broadcastStatus(launchId)
}

/** Cancel a specific launch */
export function cancelLaunch(launchId: string): boolean {
  const entry = launches.get(launchId)
  if (!entry || entry.status.status !== "launching") return false

  if (entry.process) {
    entry.process.kill()
    entry.process = null
  }

  entry.status.status = "failed"
  entry.status.error = "Cancelled by user"
  stopContainerCheck(launchId)
  broadcastStatus(launchId)
  return true
}

/**
 * Clear a specific launch entry. Clearing a launch that has not reached its
 * container stops it. Once the container exists the run belongs to the
 * container, not to this entry: the CLI keeps running until the container
 * stops, and then writes the run's summary and spend, so it is detached
 * rather than killed.
 */
export function clearLaunchEntry(launchId: string): void {
  const entry = launches.get(launchId)
  if (!entry) return

  stopContainerCheck(launchId)

  if (entry.process && entry.status.status === "launching") {
    try {
      entry.process.kill()
    } catch {
      // already exited
    }
    entry.process = null
  }

  launches.delete(launchId)
  broadcastCleared(launchId)
}

/** Clear all launch entries */
export function clearAllLaunches(): void {
  for (const [launchId] of launches) {
    clearLaunchEntry(launchId)
  }
}

// =============================================================================
// WebSocket Subscription
// =============================================================================

/**
 * Subscribe a WebSocket client to launch updates. It first gets the launches
 * there are, so that a client that reconnects can drop what it had, then the
 * status and the logs of each.
 * Message format: { type: "snapshot", launch_ids: string[] }
 */
export function subscribeToLaunch(ws: ServerWebSocket<unknown>): void {
  launchSubscribers.add(ws)
  ws.send(
    JSON.stringify({ type: "snapshot", launch_ids: [...launches.keys()] })
  )

  // Send current state for all active launches
  for (const [launchId, entry] of launches) {
    try {
      // Send status
      ws.send(
        JSON.stringify({
          type: "status",
          launch_id: launchId,
          data: entry.status,
        })
      )

      // Send existing logs
      for (const log of entry.output) {
        ws.send(
          JSON.stringify({
            type: "log",
            launch_id: launchId,
            data: log,
          })
        )
      }
    } catch (error) {
      console.error("Failed to send initial state to subscriber:", error)
    }
  }

  // Start container check for any active launches
  for (const [launchId, entry] of launches) {
    if (entry.status.status === "launching") {
      startContainerCheck(launchId)
    }
  }
}

/** Unsubscribe a WebSocket client */
export function unsubscribeFromLaunch(ws: ServerWebSocket<unknown>): void {
  launchSubscribers.delete(ws)
}

// =============================================================================
// Launch a Task
// =============================================================================

/**
 * Launch a new benchmark task. Returns immediately with the LaunchStatus.
 * `config` must come from validateLaunchConfig.
 */
export async function launchTask(config: LaunchConfig): Promise<LaunchStatus> {
  const launch_id = crypto.randomUUID()
  // The launch ID is also the run ID that labels the run's containers
  const args = buildLaunchArgs(config, launch_id)
  // For display only; the process is spawned from the argument vector
  const command = [...runnerCommand(), ...args].join(" ")

  // Initialize launch entry
  const status: LaunchStatus = {
    launch_id,
    status: "launching",
    command,
    taskId: config.task,
    startTime: new Date().toISOString(),
  }

  const entry: LaunchEntry = {
    status,
    process: null,
    output: [],
    containerCheckInterval: null,
  }

  launches.set(launch_id, entry)
  broadcastStatus(launch_id)

  // Start container check if there are subscribers
  if (launchSubscribers.size > 0) {
    startContainerCheck(launch_id)
  }

  console.log(`[launch:${launch_id}] Starting: ${command}`)
  console.log(`[launch:${launch_id}] Working directory: ${SSEBENCH_PATH}`)

  try {
    const proc = spawn({
      cmd: [...runnerCommand(), ...args],
      cwd: SSEBENCH_PATH,
      stdout: "pipe",
      stderr: "pipe",
      env: runnerEnv(),
    })

    entry.process = proc

    // Helper to add and broadcast a log line. A detached run keeps writing
    // to its pipes, which are read to the end so it never blocks on them,
    // but its lines belong to no launch any more.
    const addLog = (line: string) => {
      if (launches.get(launch_id) !== entry) return
      entry.output.push(line)
      if (entry.output.length > MAX_LAUNCH_OUTPUT_LINES) {
        entry.output.shift()
      }
      broadcastLog(launch_id, line)
    }

    // Stream stdout
    const stdout = proc.stdout
    if (stdout && typeof stdout !== "number") {
      const reader = stdout.getReader()
      ;(async () => {
        try {
          while (true) {
            const { done, value } = await reader.read()
            if (done) break
            const text = new TextDecoder().decode(value)
            const lines = text.split("\n").filter((l) => l.trim())
            for (const line of lines) {
              console.log(`[launch:${launch_id}:stdout] ${line}`)
              addLog(line)
            }
          }
        } catch {
          // Stream closed
        }
      })()
    }

    // Stream stderr
    const stderr = proc.stderr
    if (stderr && typeof stderr !== "number") {
      const reader = stderr.getReader()
      ;(async () => {
        try {
          while (true) {
            const { done, value } = await reader.read()
            if (done) break
            const text = new TextDecoder().decode(value)
            const lines = text.split("\n").filter((l) => l.trim())
            for (const line of lines) {
              console.log(`[launch:${launch_id}:stderr] ${line}`)
              addLog(line)
            }
          }
        } catch {
          // Stream closed
        }
      })()
    }

    // Monitor process exit
    proc.exited.then(async (exitCode) => {
      console.log(`[launch:${launch_id}] Process exited with code: ${exitCode}`)

      const e = launches.get(launch_id)
      if (e) {
        e.process = null
      }
      if (!e || e.status.status !== "launching") return

      // A run that ended before the periodic check saw its container still
      // has one; only a launch without a container has failed.
      stopContainerCheck(launch_id)
      if (await findRunContainer(launch_id)) return
      if (e.status.status !== "launching") return
      e.status.status = "failed"
      e.status.error =
        exitCode === 0
          ? "The run ended without starting a container"
          : `Process exited with code ${exitCode}`
      broadcastStatus(launch_id)
    })

    return status
  } catch (error) {
    entry.status.status = "failed"
    entry.status.error = error instanceof Error ? error.message : String(error)
    broadcastStatus(launch_id)
    throw error
  }
}
