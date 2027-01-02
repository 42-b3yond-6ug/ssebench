/**
 * The assistant's conversations: what the web UI asks its OpenCode server
 */

import { listRuns } from "./runner"
import { readLines } from "./lines"
import { AssistantUnavailable } from "./assistantProxy"
import { assistantServer, type AssistantServer } from "./assistantServer"
import {
  createOpencodeClient,
  type Event,
  type OpencodeClient,
} from "@opencode-ai/sdk"

/**
 * In-memory map to track which directory each session was created in
 * This is needed because OpenCode requires the x-opencode-directory header
 * on all operations, not just session creation
 */
const sessionDirectories = new Map<string, string | undefined>()

/**
 * An SDK client for a run's assistant, which is started when it does not run
 *
 * @param containerId Container ID
 * @param directory Optional working directory for OpenCode operations
 * @returns The client, or null when there is no assistant
 */
async function getSDKClient(
  containerId: string,
  directory?: string
): Promise<OpencodeClient | null> {
  try {
    return await clientOf(await assistantServer(containerId), directory)
  } catch {
    // Logged where it failed to start
    return null
  }
}

/** The directory is sent as x-opencode-directory header on all requests */
async function clientOf(
  server: AssistantServer,
  directory?: string
): Promise<OpencodeClient> {
  return createOpencodeClient({
    baseUrl: await server.url(),
    fetch: server.fetch as typeof fetch,
    directory,
    throwOnError: false, // Handle errors ourselves for consistency
  })
}

/**
 * Create a new OpenCode session
 *
 * @param containerId Container ID
 * @param title Optional session title
 * @param workingDir Working directory for the session
 * @returns Session object
 */
export async function createSession(
  containerId: string,
  title?: string,
  workingDir?: string
): Promise<{ data: unknown; status: number }> {
  // Get SDK client with working directory
  // The directory is sent as x-opencode-directory header to tell OpenCode where to work
  const client = await getSDKClient(containerId, workingDir)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    // Create session
    // Note: We pass directory via SDK client config (as header), not in query parameter
    // This tells OpenCode where to work without changing the project context
    const result = await client.session.create({
      body: {
        title: title || "Debug Session",
      },
    })

    if (result.error) {
      console.error("[OpenCode] Session creation error:", result.error)
      return { data: result.error, status: 400 }
    }

    // Validate that we actually got session data
    if (!result.data || typeof result.data !== "object" || !result.data.id) {
      console.error("[OpenCode] Invalid session data:", result.data)
      return {
        data: {
          error: "Failed to create session - invalid response from OpenCode",
        },
        status: 500,
      }
    }

    // Track which directory this session belongs to
    // This is needed for all future operations on this session
    sessionDirectories.set(result.data.id, workingDir)

    console.log(
      `[OpenCode] Session created: ${result.data.id}${workingDir ? ` in ${workingDir}` : ""}`
    )
    return { data: result.data, status: 200 }
  } catch (error) {
    console.error("SDK error in createSession:", error)
    return {
      data: { error: "Failed to create session: " + String(error) },
      status: 500,
    }
  }
}

/**
 * Keep a session's agent from the question tool, which the web UI cannot
 * answer, so that its turn would never end.
 *
 * This adds a rule to the session's own. The `tools` of a prompt would replace
 * them for good, and give a subagent back what it was denied.
 */
async function denyQuestions(
  client: OpencodeClient,
  sessionId: string
): Promise<void> {
  const path = { id: sessionId }
  const session = await client.session.get({ path })
  // The prompt reports a session that is gone
  if (!session.data) return
  // The SDK's types leave the rules out
  const { permission: rules = [] } = session.data as {
    permission?: { permission: string; pattern: string; action: string }[]
  }
  // The last rule that matches decides, and one can name more than one tool
  const rule = rules
    .filter((r) => r.permission === "question" || r.permission.includes("*"))
    .at(-1)
  const isDenied =
    rule?.action === "deny" &&
    rule.pattern === "*" &&
    ["question", "*"].includes(rule.permission)
  if (isDenied) return
  const body = {
    permission: [{ permission: "question", pattern: "*", action: "deny" }],
  }
  const { error } = await client.session.update({ path, body: body as object })
  if (error) throw new Error(`no rule against questions: ${String(error)}`)
}

/**
 * Send a message to a session
 *
 * @param containerId Container ID
 * @param sessionId Session ID
 * @param message Message text to send
 * @returns Assistant response
 */
export async function sendMessage(
  containerId: string,
  sessionId: string,
  message: string,
  directory?: string
): Promise<{ data: unknown; status: number }> {
  // Use provided directory, or look up from cache, or undefined
  const sessionDir = directory || sessionDirectories.get(sessionId)

  console.log(
    `[OpenCode] sendMessage - sessionId: ${sessionId}, directory: ${sessionDir || "none"}, message length: ${message.length}`
  )

  // Get SDK client with the directory
  const client = await getSDKClient(containerId, sessionDir)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    console.log(`[OpenCode] Calling session.prompt for session: ${sessionId}`)

    await denyQuestions(client, sessionId)
    const result = await client.session.prompt({
      path: { id: sessionId },
      body: { parts: [{ type: "text", text: message }] },
    })

    console.log(
      `[OpenCode] session.prompt result:`,
      JSON.stringify(result, null, 2)
    )

    if (result.error) {
      console.error("[OpenCode] Message send error:", result.error)
      return { data: result.error, status: 400 }
    }

    // Return whatever we got - even if empty, the message might still be processing
    return { data: result.data || { status: "sent" }, status: 200 }
  } catch (error) {
    console.error("[OpenCode] SDK error in sendMessage:", error)
    return {
      data: { error: "Failed to send message: " + String(error) },
      status: 500,
    }
  }
}

/**
 * Get all messages in a session
 *
 * @param containerId Container ID
 * @param sessionId Session ID
 * @returns Array of messages
 */
export async function getMessages(
  containerId: string,
  sessionId: string
): Promise<{ data: unknown; status: number }> {
  // Look up the directory this session was created in
  const directory = sessionDirectories.get(sessionId)

  const client = await getSDKClient(containerId, directory)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    const result = await client.session.messages({
      path: { id: sessionId },
    })

    if (result.error) {
      return { data: result.error, status: 400 }
    }

    // Debug: Log raw SDK response to inspect date format
    console.log(
      "[OpenCode] Raw SDK messages response:",
      JSON.stringify(result.data, null, 2)
    )

    return { data: result.data, status: 200 }
  } catch (error) {
    console.error("SDK error in getMessages:", error)
    return {
      data: { error: "Failed to get messages: " + String(error) },
      status: 500,
    }
  }
}

/**
 * Get session details
 *
 * @param containerId Container ID
 * @param sessionId Session ID
 * @returns Session object
 */
export async function getSession(
  containerId: string,
  sessionId: string
): Promise<{ data: unknown; status: number }> {
  // Look up the directory this session was created in
  const directory = sessionDirectories.get(sessionId)

  const client = await getSDKClient(containerId, directory)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    const result = await client.session.messages({
      path: { id: sessionId },
    })

    if (result.error) {
      return { data: result.error, status: 400 }
    }

    return { data: result.data, status: 200 }
  } catch (error) {
    console.error("SDK error in getSession:", error)
    return {
      data: { error: "Failed to get session: " + String(error) },
      status: 500,
    }
  }
}

/**
 * Delete a session
 *
 * @param containerId Container ID
 * @param sessionId Session ID
 * @returns Success boolean
 */
export async function deleteSession(
  containerId: string,
  sessionId: string
): Promise<{ data: unknown; status: number }> {
  // Look up the directory this session was created in
  const directory = sessionDirectories.get(sessionId)

  const client = await getSDKClient(containerId, directory)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    const result = await client.session.delete({
      path: { id: sessionId },
    })

    if (result.error) {
      return { data: result.error, status: 404 }
    }

    // Clean up the directory mapping when session is deleted
    sessionDirectories.delete(sessionId)

    return { data: result.data, status: 200 }
  } catch (error) {
    console.error("SDK error in deleteSession:", error)
    return {
      data: { error: "Failed to delete session: " + String(error) },
      status: 500,
    }
  }
}

/**
 * List all sessions for a container
 *
 * @param containerId Container ID
 * @param directory Optional working directory to filter sessions
 * @returns List of sessions
 */
export async function listSessions(
  containerId: string,
  directory?: string
): Promise<{ data: unknown; status: number }> {
  // IMPORTANT: Use same directory as session creation
  // If directory is provided, get SDK client with that directory
  const client = await getSDKClient(containerId, directory)
  if (!client) {
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: 503,
    }
  }

  try {
    const result = await client.session.list()

    if (result.error) {
      return { data: result.error, status: 400 }
    }

    // Debug: Log what the SDK actually returns
    console.log(
      `[OpenCode] listSessions (directory: ${directory || "none"}):`,
      JSON.stringify(result.data, null, 2)
    )

    return { data: result.data, status: 200 }
  } catch (error) {
    console.error("SDK error in listSessions:", error)
    return {
      data: { error: "Failed to list sessions: " + String(error) },
      status: 500,
    }
  }
}

/**
 * Whether a run's assistant answers, after starting it when it does not run
 *
 * @param containerId Container ID
 */
export async function checkHealth(containerId: string): Promise<{
  healthy: boolean
  /** The assistant's model */
  model?: string
  /** Why there is no assistant, in words for the user */
  problem?: string
  version?: string
  processRunning?: boolean
  pid?: number
  uptime?: number
}> {
  let server: AssistantServer
  let client: OpencodeClient
  try {
    server = await assistantServer(containerId, true)
    client = await clientOf(server)
  } catch (error) {
    const problem =
      error instanceof AssistantUnavailable
        ? error.message
        : "The assistant did not start. The web UI's log says why."
    return { healthy: false, problem, processRunning: false }
  }

  const status = {
    model: server.model,
    processRunning: true,
    pid: server.process.pid,
    uptime: Math.floor((Date.now() - server.startedAt) / 1000),
  }
  try {
    // The SDK has no request for the server's health
    const { data, error } = await client.session.list()
    if (error || !data) return { healthy: false, ...status }
    return { healthy: true, version: data[0]?.version, ...status }
  } catch (error) {
    console.error("Health check error:", error)
    return { healthy: false, ...status }
  }
}

/**
 * Reply to a permission request
 *
 * Uses SDK method: session.postSessionIdPermissionsPermissionId
 *
 * @param containerId Container ID
 * @param sessionId Session ID
 * @param permissionId Permission request ID
 * @param allow Whether to allow the permission
 * @returns Success or error
 */
export async function replyToPermission(
  containerId: string,
  sessionId: string,
  permissionId: string,
  allow: boolean
): Promise<{ data: unknown; status: number }> {
  const logPrefix = `[OpenCode:${containerId.substring(0, 12)}]`

  // Look up the directory this session was created in
  const directory = sessionDirectories.get(sessionId)

  const client = await getSDKClient(containerId, directory)
  if (!client) {
    // 503 tells the client that the request is gone with its run. A server
    // that is only busy still waits for the answer, and a listing that fails
    // says nothing about the run.
    const isGone = await listRuns().then(
      ({ runs }) =>
        !runs.some((r) => r.run_id === containerId && r.state === "running"),
      () => false
    )
    return {
      data: { error: "OpenCode SDK client unavailable" },
      status: isGone ? 503 : 500,
    }
  }

  try {
    console.log(
      `${logPrefix} Replying to permission ${permissionId}: allow=${allow}`
    )

    // Use SDK method to reply to permission
    // response: "once" = allow this once, "always" = always allow, "reject" = deny
    const result = await client.postSessionIdPermissionsPermissionId({
      path: { id: sessionId, permissionID: permissionId },
      body: { response: allow ? "once" : "reject" },
      query: { directory },
    })

    if (result.error) {
      console.error(`${logPrefix} Permission reply error:`, result.error)
      const status = result.response.status === 404 ? 404 : 400
      return { data: result.error, status }
    }

    return { data: result.data ?? { success: true }, status: 200 }
  } catch (error) {
    console.error(`${logPrefix} Error in replyToPermission:`, error)
    return {
      data: { error: "Failed to reply to permission: " + String(error) },
      status: 500,
    }
  }
}

/**
 * The permission requests that wait for an answer, as `permission.asked` events
 *
 * OpenCode sends that event once, so a client that connects later, or again,
 * would never learn of them while the turn waits.
 */
async function openPermissionRequests(
  server: AssistantServer,
  directory?: string
): Promise<Event[]> {
  try {
    const query = directory ? `?${new URLSearchParams({ directory })}` : ""
    const response = await server.fetch(`/permission${query}`, {
      signal: AbortSignal.timeout(5000),
    })
    const requests = (await response.json()) as unknown[]
    return requests.map(
      (properties) =>
        ({ type: "permission.asked", properties }) as unknown as Event
    )
  } catch (error) {
    console.warn("[OpenCode] Cannot list the open permission requests:", error)
    return []
  }
}

/** Whether a session belongs to a subagent, at any depth, of another session */
async function isSubagentOf(
  client: OpencodeClient,
  id: string,
  sessionId: string
): Promise<boolean> {
  let parent: string | undefined = id
  while (parent && parent !== sessionId) {
    const session: { data?: { parentID?: string } } = await client.session.get({
      path: { id: parent },
    })
    parent = session.data?.parentID
  }
  return parent === sessionId
}

/**
 * The state of a session as the event that reports it, for a client that
 * connects in the middle of a turn
 */
async function sessionStatus(
  client: OpencodeClient,
  sessionId: string
): Promise<Event[]> {
  const { data } = await client.session.status()
  // OpenCode lists only the sessions that are at work
  const status = data?.[sessionId] ?? { type: "idle" }
  return data
    ? [{ type: "session.status", properties: { sessionID: sessionId, status } }]
    : []
}

/**
 * OpenCode's event stream. The SDK has one too, but nothing ends it: its
 * connection stays open when nobody reads it any more, and aborting it rejects
 * a promise that nobody can handle, which ends the server.
 */
async function openEventStream(
  server: AssistantServer,
  directory?: string,
  signal?: AbortSignal
): Promise<Response> {
  const response = await server.fetch("/event", {
    headers: directory
      ? { "x-opencode-directory": encodeURIComponent(directory) }
      : {},
    signal,
  })
  if (!response.ok) throw new Error(`No event stream: ${response.status}`)
  return response
}

/** The events of OpenCode's stream, each in one line, until the signal */
async function* readEvents(
  response: Response,
  signal?: AbortSignal
): AsyncGenerator<Event> {
  try {
    for await (const line of readLines(response.body!)) {
      if (line.startsWith("data:")) yield JSON.parse(line.slice(5)) as Event
    }
  } catch (error) {
    if (!signal?.aborted) throw error
  }
}

/**
 * Stream OpenCode session events via SSE
 *
 * Subscribes to OpenCode event stream and yields events.
 * Filters events by sessionId if provided.
 *
 * @param containerId Container ID
 * @param directory Working directory
 * @param sessionId Optional session ID to filter events
 * @param signal Ends the stream and closes its connection
 * @returns AsyncGenerator of events, or null if unavailable
 */
export async function streamSessionEvents(
  containerId: string,
  directory?: string,
  sessionId?: string,
  signal?: AbortSignal
): Promise<AsyncGenerator<Event> | null> {
  const logPrefix = `[OpenCode:${containerId.substring(0, 12)}]`

  try {
    const server = await assistantServer(containerId)
    const client = await clientOf(server, directory)

    console.log(
      `${logPrefix} Subscribing to event stream${sessionId ? ` (session: ${sessionId})` : ""}${directory ? ` (directory: ${directory})` : ""}`
    )

    const response = await openEventStream(server, directory, signal)

    console.log(`${logPrefix} Event stream created successfully`)

    async function* withOpenRequests() {
      for await (const event of readEvents(response, signal)) {
        yield event
        // Only now does the stream deliver, so no request falls in between
        if ((event as { type: string }).type === "server.connected") {
          if (sessionId) yield* await sessionStatus(client, sessionId)
          yield* await openPermissionRequests(server, directory)
        }
      }
    }

    // Create a filtered async generator if sessionId is provided
    async function* filteredStream() {
      try {
        for await (const event of withOpenRequests()) {
          // Filter by sessionId if provided
          if (sessionId) {
            // Not every event type carries a session
            const props = event?.properties as
              | {
                  sessionID?: string
                  part?: { sessionID?: string }
                  message?: { sessionID?: string }
                }
              | undefined
            const eventSessionId =
              props?.sessionID ||
              props?.part?.sessionID ||
              props?.message?.sessionID

            // Only yield events for this session, and its subagents' permission
            // requests: nobody else can answer them, and the turn waits
            if (
              eventSessionId &&
              eventSessionId !== sessionId &&
              !(
                event.type.startsWith("permission.") &&
                (await isSubagentOf(client, eventSessionId, sessionId))
              )
            ) {
              continue
            }
          }

          // Yield the event
          yield event
        }
      } catch (error) {
        console.error(`${logPrefix} Stream error:`, error)
        throw error
      }
    }

    return filteredStream()
  } catch (error) {
    console.error(`${logPrefix} Failed to subscribe to events:`, error)
    return null
  }
}
