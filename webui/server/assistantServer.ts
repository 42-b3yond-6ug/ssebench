/**
 * The OpenCode server behind a run's assistant.
 *
 * The web UI starts one in the run's container and talks to no other: the
 * agent works in the same container and can listen on any port there. So each
 * start makes a new password, and the port is what this very process prints.
 */

import { spawn } from "bun"
import {
  AssistantUnavailable,
  buildAssistantConfig,
  proxyProviderFor,
} from "./assistantProxy"
import { ssebenchPath } from "./config"
import { readLines } from "./lines"
import { containerOutput, endpointOf, execCommand, runnerEnv } from "./runner"
import { resolveRun } from "./runs"
import { isHosted } from "./security"

/** How long OpenCode may take to listen, on a busy host */
const START_TIMEOUT_MS = 30_000
/** How long a start that failed is not tried again, unless the user asks */
const FAILURE_TTL_MS = 30_000
/** How long a server may take to end before its process is killed */
const STOP_TIMEOUT_MS = 5_000

/**
 * Starts OpenCode as the assistant's user, in the tool images. It takes the
 * password and the configuration on standard input, which it also watches: the
 * server ends with it. See images/sandbox/assistant/start.sh.
 */
const START_COMMAND = "/usr/local/bin/ssebench-assistant"
const ASSISTANT_USER = "sse-assistant"

export interface AssistantServer {
  /** The assistant's model */
  model: string
  startedAt: number
  /** Sends a request to the server: to a path of it, or to its `url` */
  fetch: (input: string | Request, init?: RequestInit) => Promise<Response>
  /** Where the server listens, as seen from here */
  url: () => Promise<string>
  process: ReturnType<typeof startProcess>
}

interface Start {
  server: Promise<AssistantServer>
  failedAt?: number
}

/** The start of each container's server, which others can wait for */
const starts = new Map<string, Start>()

/**
 * The server of a run's assistant, started when none runs.
 *
 * @param isAsked Whether to try again at once after a start that failed
 * @throws {AssistantUnavailable} when there is none
 */
export function assistantServer(
  containerId: string,
  isAsked = false
): Promise<AssistantServer> {
  const known = starts.get(containerId)
  const isOver =
    known?.failedAt !== undefined &&
    (isAsked || Date.now() - known.failedAt >= FAILURE_TTL_MS)
  if (known && !isOver) return known.server

  const start: Start = { server: startServer(containerId) }
  starts.set(containerId, start)
  const forget = () => {
    if (starts.get(containerId) === start) starts.delete(containerId)
  }
  start.server.then(
    (server) => server.process.exited.then(forget),
    (error) => {
      console.error(`${logPrefix(containerId)} No assistant:`, error)
      start.failedAt = Date.now()
    }
  )
  return start.server
}

const logPrefix = (containerId: string) =>
  `[OpenCode:${containerId.substring(0, 12)}]`

async function startServer(containerId: string): Promise<AssistantServer> {
  // The assistant runs commands in the container, which a hosted server never allows
  if (isHosted()) {
    throw new AssistantUnavailable("The assistant is off on a hosted server.")
  }
  const run = await resolveRun(containerId)
  if (!run || run.source !== "container") {
    throw new AssistantUnavailable("This run has no container.")
  }
  const provider = await proxyProviderFor(run.id)
  const password = crypto.randomUUID()

  const prefix = logPrefix(containerId)
  console.log(`${prefix} Starting OpenCode with the model ${provider.model}`)
  const proc = startProcess(run.id)
  proc.exited.then((code) => console.log(`${prefix} Ended with status ${code}`))
  proc.stdin.write(
    `${password}\n${JSON.stringify(buildAssistantConfig(provider))}\n`
  )
  proc.stdin.flush()
  void log(proc.stderr, prefix)
  const port = await listeningPort(proc, prefix).catch(async (error) => {
    throw (await whyNoUser(run.id)) ?? error
  })

  const authorization = `Basic ${btoa(`opencode:${password}`)}`
  const url = async () => {
    const endpoint = await endpointOf(run.id, port)
    if (!endpoint) {
      throw new AssistantUnavailable("The run's container cannot be reached.")
    }
    return endpoint
  }
  return {
    model: provider.model,
    startedAt: Date.now(),
    process: proc,
    url,
    async fetch(input, init) {
      const request =
        typeof input === "string"
          ? new Request(new URL(input, await url()).href, init)
          : new Request(input, init)
      request.headers.set("Authorization", authorization)
      // Its port is free once it has ended, for whoever takes it next
      if (proc.exitCode !== null || proc.signalCode !== null) {
        throw new AssistantUnavailable("The assistant's server has ended.")
      }
      // A prompt is answered when its turn is over
      return fetch(request, { timeout: false } as RequestInit)
    },
  }
}

function startProcess(runId: string) {
  return spawn({
    // Neither root, since others on the run network reach the server, nor the
    // agent's user, which could read the key and the conversations
    cmd: execCommand(runId, [START_COMMAND], {
      user: ASSISTANT_USER,
      stdin: true,
    }),
    cwd: ssebenchPath(),
    env: runnerEnv(),
    stdin: "pipe",
    stdout: "pipe",
    stderr: "pipe",
  })
}

/** The port that the server says it listens on */
async function listeningPort(
  proc: ReturnType<typeof startProcess>,
  prefix: string
): Promise<number> {
  const { promise, resolve, reject } = Promise.withResolvers<number>()
  const timer = setTimeout(
    () =>
      reject(
        new AssistantUnavailable(
          `OpenCode did not start within ${START_TIMEOUT_MS / 1000} seconds.`
        )
      ),
    START_TIMEOUT_MS
  )
  void log(proc.stdout, prefix, (line) => {
    const port = /^opencode server listening on \S+:(\d+)$/.exec(line)?.[1]
    if (port) resolve(Number(port))
  }).then(() =>
    reject(
      new AssistantUnavailable(
        "OpenCode did not start in the run's container. The web UI's log says why."
      )
    )
  )
  try {
    return await promise
  } catch (error) {
    proc.kill()
    throw error
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Why the assistant's user is not there, if it is not. The entrypoint hides it
 * while the run is graded (agentUserLock), and older images have none.
 */
async function whyNoUser(runId: string): Promise<AssistantUnavailable | null> {
  const has = `grep -q '^${ASSISTANT_USER}:'`
  const answer = await containerOutput(runId, [
    "sh",
    "-c",
    `if ${has} /etc/passwd; then echo here; elif ${has} /etc/passwd.ssebench 2>/dev/null; then echo hidden; else echo missing; fi`,
  ])
  const state = answer?.trim()
  if (state !== "hidden" && state !== "missing") return null
  return new AssistantUnavailable(
    state === "hidden"
      ? "The run is being graded, and no assistant may run next to that. Try again when the grade is there."
      : "The image of this run has no user for the assistant: an older version of SSEBench built it. Runs started now have one."
  )
}

/** Prints what a process prints, until it ends */
async function log(
  stream: ReadableStream<Uint8Array>,
  prefix: string,
  onLine: (line: string) => void = () => {}
): Promise<void> {
  try {
    for await (const line of readLines(stream)) {
      console.log(`${prefix} ${line}`)
      onLine(line)
    }
  } catch (error) {
    console.error(`${prefix} Cannot read its output:`, error)
  }
}

/** Ends every assistant's server */
export async function stopAssistants(): Promise<void> {
  const stopping = [...starts.values()].map(async ({ server }) => {
    const proc = (await server.catch(() => null))?.process
    if (!proc) return
    await proc.stdin.end()
    const timer = setTimeout(() => proc.kill(), STOP_TIMEOUT_MS)
    await proc.exited
    clearTimeout(timer)
  })
  starts.clear()
  await Promise.all(stopping)
}
