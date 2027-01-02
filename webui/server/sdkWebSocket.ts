/**
 * SDK WebSocket Manager
 *
 * Manages WebSocket connections for SDK data streaming with:
 * - SDK readiness detection with backoff
 * - Adaptive polling (faster when active, slower when idle)
 * - Change detection to minimize broadcasts
 * - Single connection per container serving multiple clients
 */

import { existsSync } from "node:fs"
import { join } from "node:path"
import type { ServerWebSocket } from "bun"
import { getSDKUrl, checkSDKHealth, wasRunning } from "./runner"
import { resolveRun, type ResolvedRun } from "./runs"
import { usesDaemon } from "./runData"
import {
  parseDiffFiles,
  readDiff,
  readDialog,
  awaitsSummary,
  readGrade as readRunGrade,
  readProject,
} from "./pastRuns"
import { gradeOf, resultsDir } from "./results"
import type {
  ProjectInfo,
  ChangedFile,
  DialogEntry,
  EvaluationResultResponse,
} from "../src/types/container"

// =============================================================================
// Configuration
// =============================================================================

/** Polling intervals for adaptive polling */
const POLL_FAST = 1000 // 1s when active (recent changes)
const POLL_NORMAL = 3000 // 3s default
const POLL_SLOW = 10000 // 10s when idle
const IDLE_THRESHOLD = 60000 // 60s to consider idle

/** How many polls the daemon may leave unanswered before the run is looked up again */
const SILENT_POLLS_BEFORE_CHECK = 3

/**
 * How often, and how many times, the directory of a run that is over is read
 * again until the CLI has written its summary, which comes last. On Kubernetes
 * the CLI copies the files only after the container has exited, and for a
 * detect run it waits up to 30 seconds for the proxy to book the judge's calls.
 */
const FILES_RECHECK_MS = 2000
const FILES_RECHECKS = 30

/**
 * How long the clients wait for the first look at the changes. The daemon reads
 * the whole project for it, and one that is large or on a busy machine can take
 * several polls.
 */
const CHANGES_MAX_WAIT_MS = 30_000

/** SDK readiness check configuration */
const SDK_READY_MAX_WAIT_MS = 25 * 60 * 1000 // 25 minutes max wait time

/**
 * The delays between the first checks, then the one between all others. Each
 * check starts two commands, and a container can take minutes to start.
 */
const READINESS_INITIAL_BACKOFF = [1000, 2000]
const SDK_READY_POLL_INTERVAL_MS = 3000

// =============================================================================
// Types
// =============================================================================

/** Connection state for a container */
interface SDKConnection {
  containerId: string
  clients: Set<ServerWebSocket<unknown>>
  status: "connecting" | "ready" | "error"
  sdkUrl: string | null
  /** The run's results directory, which its labels name for good */
  resultsDir: string | null
  errorMessage: string | null

  // Cached data (for change detection)
  project: ProjectInfo | null
  files: ChangedFile[]
  diff: string
  /** Whether the first look at the files and the diff is still to come */
  changesPending: boolean
  /** When the clients stop waiting for it */
  changesDeadline: number
  dialogLastSeq: number
  dialogEntries: DialogEntry[]
  result: EvaluationResultResponse | null

  // Polling state
  pollTimeout: ReturnType<typeof setTimeout> | null
  lastActivity: number // Timestamp of last data change
  isPolling: boolean
  /** Polls in a row that got nothing from the daemon */
  silentPolls: number
  /** Times the directory of the run that is over was read again */
  filesRechecks: number
}

/** WebSocket message types sent to clients */
type SDKWebSocketMessage =
  | { type: "status"; status: "connecting"; retryAttempt?: number }
  | {
      type: "status"
      status: "ready"
      sdkVersion?: string
      /** The files and the diff are still being looked for, and follow */
      changesPending?: boolean
    }
  | { type: "status"; status: "error"; error: string }
  | { type: "project"; data: ProjectInfo }
  | { type: "files"; files: ChangedFile[] }
  | { type: "diff"; diff: string }
  | { type: "dialog"; entries: DialogEntry[]; lastSeq: number }
  | { type: "result"; result: EvaluationResultResponse }
  | { type: "error"; error: string }

// =============================================================================
// State
// =============================================================================

/** Active connections by container ID */
const connections = new Map<string, SDKConnection>()

// =============================================================================
// Utility Functions
// =============================================================================

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/** Send a message, compressed when it is large, as a long dialog or a diff is */
function sendJson(client: ServerWebSocket<unknown>, json: string): void {
  client.send(json, json.length > 1024)
}

function broadcastToClients(
  conn: SDKConnection,
  message: SDKWebSocketMessage
): void {
  const json = JSON.stringify(message)
  for (const client of conn.clients) {
    try {
      sendJson(client, json)
    } catch (error) {
      console.error(
        `[SDK-WS] Failed to send to client for ${conn.containerId}:`,
        error
      )
      conn.clients.delete(client)
    }
  }
}

/** Tell the clients that no changes are on their way, if they still wait */
function endChangesWait(conn: SDKConnection): void {
  if (!conn.changesPending) return
  conn.changesPending = false
  broadcastToClients(conn, {
    type: "status",
    status: "ready",
    changesPending: false,
  })
}

function getAdaptivePollInterval(conn: SDKConnection): number {
  const idleTime = Date.now() - conn.lastActivity

  if (idleTime < 5000) return POLL_FAST // Very active: 1s
  if (idleTime < IDLE_THRESHOLD) return POLL_NORMAL // Normal: 3s
  return POLL_SLOW // Idle: 10s
}

// =============================================================================
// SDK Readiness Check
// =============================================================================

async function waitForSDKReady(conn: SDKConnection): Promise<boolean> {
  const startTime = Date.now()
  let attempt = 0

  while (Date.now() - startTime < SDK_READY_MAX_WAIT_MS) {
    // Check if any clients still connected
    if (conn.clients.size === 0) {
      console.log(
        `[SDK-WS] No clients remaining for ${conn.containerId}, stopping readiness check`
      )
      return false
    }

    // Try to get SDK URL and check health
    const sdkUrl = await getSDKUrl(conn.containerId)
    if (sdkUrl) {
      const healthy = await checkSDKHealth(sdkUrl)
      if (healthy) {
        conn.sdkUrl = sdkUrl
        conn.status = "ready"
        const elapsed = Math.round((Date.now() - startTime) / 1000)
        console.log(
          `[SDK-WS] SDK ready for ${conn.containerId} at ${sdkUrl} (took ${elapsed}s)`
        )
        return true
      }
    }

    // A run can end before its daemon ever answers, and then has only files
    const run = await resolveRun(conn.containerId)
    if (run && !usesDaemon(run)) {
      syncFromFiles(conn, run, true)
      return false
    }

    attempt++
    const elapsed = Math.round((Date.now() - startTime) / 1000)
    const remaining = Math.round(
      (SDK_READY_MAX_WAIT_MS - (Date.now() - startTime)) / 1000
    )

    // Broadcast retry status
    broadcastToClients(conn, {
      type: "status",
      status: "connecting",
      retryAttempt: attempt,
    })

    // Calculate delay: use initial backoff array, then steady polling
    const delay =
      attempt <= READINESS_INITIAL_BACKOFF.length
        ? READINESS_INITIAL_BACKOFF[attempt - 1]
        : SDK_READY_POLL_INTERVAL_MS

    console.log(
      `[SDK-WS] SDK not ready for ${conn.containerId}, attempt ${attempt} (${elapsed}s elapsed, ${remaining}s remaining), next check in ${delay / 1000}s`
    )
    await sleep(delay)
  }

  // Max wait time exceeded
  const elapsed = Math.round((Date.now() - startTime) / 1000)
  conn.status = "error"
  conn.errorMessage = `SDK did not become ready after ${elapsed} seconds (${attempt} attempts)`
  broadcastToClients(conn, {
    type: "status",
    status: "error",
    error: conn.errorMessage,
  })
  console.error(`[SDK-WS] ${conn.errorMessage} for ${conn.containerId}`)
  return false
}

// =============================================================================
// SDK Polling
// =============================================================================

async function fetchSDKData(
  sdkUrl: string,
  endpoint: string
): Promise<unknown | null> {
  try {
    const controller = new AbortController()
    const timeoutId = setTimeout(() => controller.abort(), 5000)

    const response = await fetch(`${sdkUrl}${endpoint}`, {
      signal: controller.signal,
    })

    clearTimeout(timeoutId)

    if (!response.ok) {
      return null
    }

    return await response.json()
  } catch {
    return null
  }
}

/**
 * The highest `seq` of `entries`. The agent writes the dialog, which
 * can have more entries than a call may have arguments.
 */
function lastSeqOf(entries: DialogEntry[]): number {
  return entries.reduce((seq, entry) => Math.max(seq, entry.seq), -1)
}

async function pollSDK(conn: SDKConnection): Promise<void> {
  if (!conn.sdkUrl || conn.clients.size === 0 || conn.isPolling) {
    return
  }

  conn.isPolling = true
  let hasChanges = false

  try {
    // 1. Fetch agent dialog (most frequent updates)
    const dialogData = (await fetchSDKData(
      conn.sdkUrl,
      `/agent/dialog${conn.dialogLastSeq >= 0 ? `?since=${conn.dialogLastSeq}` : ""}`
    )) as { entries?: DialogEntry[] } | null

    // A number too large for JavaScript is rounded, and its entry comes again.
    const newEntries = (dialogData?.entries ?? []).filter(
      (entry) => entry.seq > conn.dialogLastSeq
    )
    if (newEntries.length > 0) {
      hasChanges = true
      conn.dialogEntries = [...conn.dialogEntries, ...newEntries]
      conn.dialogLastSeq = lastSeqOf(newEntries)
      broadcastToClients(conn, {
        type: "dialog",
        entries: newEntries,
        lastSeq: conn.dialogLastSeq,
      })
    }

    // 2. Fetch files and diff (check for changes)
    const [filesData, diffData] = await Promise.all([
      fetchSDKData(conn.sdkUrl, "/files") as Promise<{
        files?: ChangedFile[]
      } | null>,
      fetchSDKData(conn.sdkUrl, "/diff") as Promise<{ diff?: string } | null>,
    ])

    // A daemon that stops answering has gone with its container: what the run
    // left in its directory is all there will be.
    conn.silentPolls =
      dialogData === null && filesData === null && diffData === null
        ? conn.silentPolls + 1
        : 0
    if (conn.silentPolls >= SILENT_POLLS_BEFORE_CHECK) {
      const run = await resolveRun(conn.containerId)
      if (run && !usesDaemon(run)) {
        syncFromFiles(conn, run)
        conn.isPolling = false
        return
      }
    }

    if (filesData?.files) {
      const filesJson = JSON.stringify(filesData.files)
      const cachedFilesJson = JSON.stringify(conn.files)
      if (filesJson !== cachedFilesJson) {
        hasChanges = true
        conn.files = filesData.files
        broadcastToClients(conn, { type: "files", files: filesData.files })
      }
    }

    if (diffData?.diff !== undefined) {
      if (conn.changesPending || diffData.diff !== conn.diff) {
        hasChanges = true
        conn.changesPending = false
        conn.diff = diffData.diff
        broadcastToClients(conn, { type: "diff", diff: diffData.diff })
      }
    } else if (Date.now() > conn.changesDeadline) {
      endChangesWait(conn)
    }

    // 3. Check evaluation result, until it is there and the summary has
    // nothing to add to it
    if (!conn.result?.available || awaitsSummary(conn.result)) {
      const resultData = await gradeOf(
        conn.containerId,
        (await fetchSDKData(
          conn.sdkUrl,
          "/result"
        )) as EvaluationResultResponse | null,
        conn.resultsDir
      )

      if (resultData) {
        // Always update result data (might have partial info before available=true)
        const resultChanged =
          JSON.stringify(resultData) !== JSON.stringify(conn.result)
        if (resultChanged) {
          hasChanges = true
          conn.result = resultData
          broadcastToClients(conn, { type: "result", result: resultData })
        }
      }
    }

    // Update activity timestamp
    if (hasChanges) {
      conn.lastActivity = Date.now()
    }
  } catch (error) {
    console.error(`[SDK-WS] Poll error for ${conn.containerId}:`, error)
  } finally {
    conn.isPolling = false
  }

  // Schedule next poll with adaptive interval
  if (conn.clients.size > 0 && conn.status === "ready") {
    const interval = getAdaptivePollInterval(conn)
    conn.pollTimeout = setTimeout(() => pollSDK(conn), interval)
  }
}

// =============================================================================
// Initial Data Fetch
// =============================================================================

async function fetchInitialData(conn: SDKConnection): Promise<void> {
  const { sdkUrl } = conn
  if (!sdkUrl) return
  conn.changesDeadline = Date.now() + CHANGES_MAX_WAIT_MS

  try {
    // For its first look at the changes the daemon reads the whole project,
    // which takes seconds for a large one. Nothing else waits for it.
    const changes = Promise.all([
      fetchSDKData(sdkUrl, "/files") as Promise<{
        files?: ChangedFile[]
      } | null>,
      fetchSDKData(sdkUrl, "/diff") as Promise<{ diff?: string } | null>,
    ])
    const [projectData, dialogData, resultData, versionData] =
      await Promise.all([
        fetchSDKData(sdkUrl, "/project") as Promise<ProjectInfo | null>,
        fetchSDKData(sdkUrl, "/agent/dialog") as Promise<{
          entries?: DialogEntry[]
        } | null>,
        fetchSDKData(sdkUrl, "/result").then((result) =>
          gradeOf(
            conn.containerId,
            result as EvaluationResultResponse | null,
            conn.resultsDir
          )
        ),
        fetchSDKData(sdkUrl, "/version") as Promise<{
          version?: string
        } | null>,
      ])

    // Broadcast SDK ready status with version
    broadcastToClients(conn, {
      type: "status",
      status: "ready",
      sdkVersion: versionData?.version,
      changesPending: true,
    })

    // Broadcast project info
    if (projectData) {
      conn.project = projectData
      broadcastToClients(conn, { type: "project", data: projectData })
    }

    // Broadcast dialog entries
    if (dialogData?.entries && dialogData.entries.length > 0) {
      conn.dialogEntries = dialogData.entries
      conn.dialogLastSeq = lastSeqOf(dialogData.entries)
      broadcastToClients(conn, {
        type: "dialog",
        entries: dialogData.entries,
        lastSeq: conn.dialogLastSeq,
      })
    }

    // Broadcast result
    if (resultData) {
      conn.result = resultData
      broadcastToClients(conn, { type: "result", result: resultData })
    }

    const [filesData, diffData] = await changes

    // Broadcast files
    if (filesData?.files) {
      conn.files = filesData.files
      broadcastToClients(conn, { type: "files", files: filesData.files })
    }

    // Broadcast diff. Without one the clients go on waiting, for a poll's.
    if (diffData?.diff !== undefined) {
      conn.changesPending = false
      conn.diff = diffData.diff
      broadcastToClients(conn, { type: "diff", diff: diffData.diff })
    }

    conn.lastActivity = Date.now()
  } catch (error) {
    console.error(
      `[SDK-WS] Initial fetch error for ${conn.containerId}:`,
      error
    )
    broadcastToClients(conn, {
      type: "error",
      error: "Failed to fetch initial SDK data",
    })
    endChangesWait(conn)
  }
}

// =============================================================================
// Runs that are over
// =============================================================================

/**
 * Send what the run directory of a run that is over has and the clients do
 * not: everything on `initial`, else only what changed since the last poll of
 * the daemon. The run needs no polling once its summary is there.
 */
function syncFromFiles(
  conn: SDKConnection,
  run: ResolvedRun,
  initial = false
): void {
  const dir = run.resultsDir
  conn.status = "ready"
  if (dir) sendRunFiles(conn, dir, initial)
  // Last, since the page then says what the run did not leave. Before it has
  // everything, a graded run would look like one without a grade.
  if (initial || conn.changesPending) {
    conn.changesPending = false
    broadcastToClients(conn, { type: "status", status: "ready" })
  }
  if (!dir) return

  // The connection's timer, so that the last client leaving stops it
  if (
    (!existsSync(join(dir, "summary.json")) || awaitsSummary(conn.result)) &&
    conn.filesRechecks < FILES_RECHECKS
  ) {
    conn.filesRechecks++
    conn.pollTimeout = setTimeout(
      () => syncFromFiles(conn, run),
      FILES_RECHECK_MS
    )
  }
}

/** The part of syncFromFiles that reads the directory */
function sendRunFiles(
  conn: SDKConnection,
  dir: string,
  initial: boolean
): void {
  const project = readProject(dir)
  if (project && !conn.project) {
    conn.project = project
    broadcastToClients(conn, { type: "project", data: project })
  }

  const diff = readDiff(dir)
  if (diff !== null && (initial || diff !== conn.diff)) {
    conn.diff = diff
    conn.files = parseDiffFiles(diff)
    broadcastToClients(conn, { type: "files", files: conn.files })
    broadcastToClients(conn, { type: "diff", diff })
  }

  const entries = readDialog(dir, conn.dialogLastSeq) ?? []
  if (entries.length > 0) {
    conn.dialogEntries = [...conn.dialogEntries, ...entries]
    conn.dialogLastSeq = lastSeqOf(entries)
    broadcastToClients(conn, {
      type: "dialog",
      entries,
      lastSeq: conn.dialogLastSeq,
    })
  }

  const grade = readRunGrade(dir)
  if (grade && JSON.stringify(grade) !== JSON.stringify(conn.result)) {
    conn.result = grade
    broadcastToClients(conn, { type: "result", result: grade })
  }
}

// =============================================================================
// Public API
// =============================================================================

/**
 * Start SDK WebSocket connection for a container
 */
export async function startSDKConnection(
  containerId: string,
  ws: ServerWebSocket<unknown>
): Promise<void> {
  console.log(`[SDK-WS] Client connecting for container: ${containerId}`)

  // Check if connection already exists for this container
  let conn = connections.get(containerId)
  // An error is what the last look found. Look again for a client that joins.
  const failed = conn?.status === "error" ? conn : undefined

  if (conn && !failed) {
    // Add client to existing connection
    conn.clients.add(ws)
    console.log(
      `[SDK-WS] Added client to existing connection (${conn.clients.size} clients)`
    )

    // The state below leaves out an empty patch, and a client that comes back
    // may still show an older one
    if (conn.status === "ready" && !conn.diff && !conn.changesPending) {
      ws.send(JSON.stringify({ type: "files", files: conn.files }))
      ws.send(JSON.stringify({ type: "diff", diff: "" }))
    }

    // Send current state to new client
    if (conn.status === "ready") {
      // Send cached data
      if (conn.project) {
        sendJson(ws, JSON.stringify({ type: "project", data: conn.project }))
      }
      if (conn.files.length > 0) {
        sendJson(ws, JSON.stringify({ type: "files", files: conn.files }))
      }
      if (conn.diff) {
        sendJson(ws, JSON.stringify({ type: "diff", diff: conn.diff }))
      }
      if (conn.dialogEntries.length > 0) {
        sendJson(
          ws,
          JSON.stringify({
            type: "dialog",
            entries: conn.dialogEntries,
            lastSeq: conn.dialogLastSeq,
          })
        )
      }
      if (conn.result) {
        sendJson(ws, JSON.stringify({ type: "result", result: conn.result }))
      }

      // Last, as in syncFromFiles
      sendJson(
        ws,
        JSON.stringify({
          type: "status",
          status: "ready",
          changesPending: conn.changesPending,
        })
      )
    } else if (conn.status === "connecting") {
      sendJson(ws, JSON.stringify({ type: "status", status: "connecting" }))
    }

    return
  }

  // Create new connection
  conn = {
    containerId,
    clients: new Set([...(failed?.clients ?? []), ws]),
    status: "connecting",
    sdkUrl: null,
    resultsDir: null,
    errorMessage: null,
    project: null,
    files: [],
    diff: "",
    changesPending: true,
    changesDeadline: 0,
    dialogLastSeq: -1,
    dialogEntries: [],
    result: null,
    pollTimeout: null,
    lastActivity: Date.now(),
    isPolling: false,
    silentPolls: 0,
    filesRechecks: 0,
  }
  connections.set(containerId, conn)

  // Send initial connecting status
  broadcastToClients(conn, { type: "status", status: "connecting" })

  // Each of the two commands takes a moment to start. For a run that most
  // likely still has a daemon, the second need not wait for the first.
  if (wasRunning(containerId)) void getSDKUrl(containerId)

  // A run that is over has no daemon; its directory has what the daemon had.
  const run = await resolveRun(containerId)
  if (!run) {
    conn.status = "error"
    conn.errorMessage = "Run not found"
    broadcastToClients(conn, {
      type: "status",
      status: "error",
      error: conn.errorMessage,
    })
    return
  }
  if (!usesDaemon(run)) {
    syncFromFiles(conn, run, true)
    return
  }
  conn.resultsDir = resultsDir(run.labels)

  // Wait for SDK to be ready
  const ready = await waitForSDKReady(conn)
  if (!ready) {
    return
  }

  // Fetch initial data
  await fetchInitialData(conn)

  // Start polling
  const interval = getAdaptivePollInterval(conn)
  conn.pollTimeout = setTimeout(() => pollSDK(conn), interval)
}

/**
 * Stop SDK WebSocket connection for a client
 */
export function stopSDKConnection(
  containerId: string,
  ws: ServerWebSocket<unknown>
): void {
  const conn = connections.get(containerId)
  if (!conn) return

  conn.clients.delete(ws)
  console.log(
    `[SDK-WS] Client disconnected for ${containerId} (${conn.clients.size} remaining)`
  )

  // If no more clients, clean up
  if (conn.clients.size === 0) {
    console.log(
      `[SDK-WS] No clients remaining, cleaning up connection for ${containerId}`
    )

    if (conn.pollTimeout) {
      clearTimeout(conn.pollTimeout)
      conn.pollTimeout = null
    }

    connections.delete(containerId)
  }
}

/**
 * Shutdown all SDK connections (for graceful server shutdown)
 */
export function shutdownAllSDKConnections(): void {
  console.log(`[SDK-WS] Shutting down ${connections.size} connections`)

  for (const conn of connections.values()) {
    if (conn.pollTimeout) {
      clearTimeout(conn.pollTimeout)
    }

    for (const client of conn.clients) {
      try {
        client.close()
      } catch {
        // Ignore close errors
      }
    }
  }

  connections.clear()
}

/**
 * Get stats for debugging
 */
export function getSDKConnectionStats(): {
  totalConnections: number
  connections: Array<{
    containerId: string
    clientCount: number
    status: string
    lastActivity: number
  }>
} {
  return {
    totalConnections: connections.size,
    connections: Array.from(connections.entries()).map(([id, conn]) => ({
      containerId: id,
      clientCount: conn.clients.size,
      status: conn.status,
      lastActivity: conn.lastActivity,
    })),
  }
}
