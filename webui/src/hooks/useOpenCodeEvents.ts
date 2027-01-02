/**
 * Hook for subscribing to OpenCode events via WebSocket
 *
 * Provides real-time event streaming from OpenCode SDK for message updates,
 * tool execution, permission requests, reasoning, and session status changes.
 */

import { useState, useEffect, useRef, useCallback } from "react"
import { openWebSocket } from "../lib/api"
import type {
  ToolExecution,
  PendingPermission,
  ReasoningContent,
  OpenCodeErrorInfo,
} from "../types/opencode"

interface OpenCodeEvent {
  type: string
  properties: unknown
}

// The event properties this hook reads. The payload arrives as unvalidated
// JSON, so every field is optional.
interface EventTime {
  start?: number
  end?: number
}

interface PartUpdatedProperties {
  delta?: string
  part?: {
    id: string
    messageID: string
    type?: string
    callID?: string
    tool?: string
    text?: string
    time?: EventTime
    state?: {
      status?: ToolExecution["status"]
      input?: Record<string, unknown>
      output?: string
      error?: string
      time?: EventTime
    }
  }
}

/** A piece of a part's text; the part's type comes from its last update */
interface PartDeltaProperties {
  messageID?: string
  partID?: string
  field?: string
  delta?: string
}

/** A text or reasoning part as far as it has streamed */
interface StreamedPart {
  id: string
  messageID: string
  type?: string
  text: string
  time?: EventTime
}

interface MessageUpdatedProperties {
  info?: {
    id: string
    role?: string
    time?: { created?: number; completed?: number }
  }
}

// Older servers send the status as a string, newer ones as an object
interface SessionStatusProperties {
  status?:
    | "idle"
    | "busy"
    | "retry"
    | { type?: "idle" | "busy" | "retry"; attempt?: number; message?: string }
}

interface SessionErrorProperties {
  error?: OpenCodeErrorInfo
}

/** What a retrying session says about why */
export interface SessionRetryDetail {
  attempt?: number
  message?: string
}

interface PermissionAskedProperties {
  id?: string
  sessionID?: string
  permission?: string
  patterns?: string[]
  metadata?: Record<string, unknown>
  always?: unknown
  tool?: { messageID?: string; callID?: string }
}

interface PermissionRepliedProperties {
  requestID?: string
}

interface UseOpenCodeEventsOptions {
  containerId: string
  sessionId: string | null
  directory?: string
  enabled?: boolean
  onMessagePartUpdate?: (
    messageId: string,
    partId: string,
    delta: string,
    fullText: string
  ) => void
  onMessageComplete?: (messageId: string) => void
  /** A message is a question, which another page can have asked */
  onQuestion?: (messageId: string, created: number) => void
  onSessionStatus?: (
    status: "idle" | "busy" | "retry",
    detail?: SessionRetryDetail
  ) => void
  /** The session failed, for example because the provider could not be reached */
  onSessionError?: (error: OpenCodeErrorInfo) => void
  onToolUpdate?: (tool: ToolExecution) => void
  onPermissionAsked?: (permission: PendingPermission) => void
  onPermissionReplied?: (id: string, allow: boolean) => void
  onReasoningUpdate?: (reasoning: ReasoningContent) => void
  onError?: (error: Error) => void
  /**
   * The events flow, for the first time or again after a break. Some may have
   * been missed before that.
   */
  onConnected?: (isFirst: boolean) => void
  /** Called for every raw event received - useful for debugging */
  onRawEvent?: (event: OpenCodeEvent) => void
}

/** Failed connections in a row, over half a minute, that count as an error */
const ATTEMPTS_BEFORE_ERROR = 6

export function useOpenCodeEvents({
  containerId,
  sessionId,
  directory,
  enabled = true,
  onMessagePartUpdate,
  onMessageComplete,
  onQuestion,
  onSessionStatus,
  onSessionError,
  onToolUpdate,
  onPermissionAsked,
  onPermissionReplied,
  onReasoningUpdate,
  onError,
  onConnected,
  onRawEvent,
}: UseOpenCodeEventsOptions) {
  const [isConnected, setIsConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Bumped by reconnect() to rerun the connection effect
  const [connectionAttempt, setConnectionAttempt] = useState(0)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const reconnectAttemptsRef = useRef(0)

  // Store callbacks in refs to avoid dependency issues
  const callbacksRef = useRef({
    onMessagePartUpdate,
    onMessageComplete,
    onQuestion,
    onSessionStatus,
    onSessionError,
    onToolUpdate,
    onPermissionAsked,
    onPermissionReplied,
    onReasoningUpdate,
    onError,
    onConnected,
    onRawEvent,
  })

  // Update refs when callbacks change
  useEffect(() => {
    callbacksRef.current = {
      onMessagePartUpdate,
      onMessageComplete,
      onQuestion,
      onSessionStatus,
      onSessionError,
      onToolUpdate,
      onPermissionAsked,
      onPermissionReplied,
      onReasoningUpdate,
      onError,
      onConnected,
      onRawEvent,
    }
  }, [
    onMessagePartUpdate,
    onMessageComplete,
    onQuestion,
    onSessionStatus,
    onSessionError,
    onToolUpdate,
    onPermissionAsked,
    onPermissionReplied,
    onReasoningUpdate,
    onError,
    onConnected,
    onRawEvent,
  ])

  // Connect when enabled, reconnecting with exponential backoff
  useEffect(() => {
    if (!enabled || !sessionId) return
    let hadEvents = false

    function connect() {
      if (!sessionId) return
      // Per socket: a part whose deltas a dropped socket missed stays as it is
      // until its next update brings the whole text
      const streamed = new Map<string, StreamedPart>()
      const showPart = (part: StreamedPart, delta: string) => {
        streamed.set(part.id, part)
        if (part.type === "reasoning") {
          callbacksRef.current.onReasoningUpdate?.({
            id: part.id,
            messageID: part.messageID,
            text: part.text,
            startTime: part.time?.start,
            endTime: part.time?.end,
          })
        } else {
          callbacksRef.current.onMessagePartUpdate?.(
            part.messageID,
            part.id,
            delta,
            part.text
          )
        }
      }

      // Build WebSocket URL with query parameters
      const params = new URLSearchParams()
      params.set("sessionId", sessionId)
      if (directory) {
        params.set("directory", directory)
      }

      const wsPath = `/api/containers/${containerId}/opencode/events-ws?${params}`

      console.log("[useOpenCodeEvents] Connecting to:", wsPath)

      try {
        const ws = openWebSocket(wsPath)
        wsRef.current = ws

        ws.onopen = () => {
          console.log("[useOpenCodeEvents] WebSocket connected")
          setIsConnected(true)
          setError(null)
        }

        ws.onmessage = (event) => {
          try {
            const message = JSON.parse(event.data)
            const eventType = message.type
            const eventData = message.data

            // Log full event details for debugging
            console.log(`[useOpenCodeEvents] Event received:`, {
              type: eventType,
              data: eventData,
            })

            // Call raw event callback if provided (useful for debugging all events)
            if (callbacksRef.current.onRawEvent) {
              callbacksRef.current.onRawEvent({
                type: eventType,
                properties: eventData?.properties || eventData,
              })
            }

            // Handle connection confirmation
            if (eventType === "connection") {
              console.log("[useOpenCodeEvents] Connection confirmed")
              return
            }

            // Handle error events
            if (eventType === "error") {
              console.error(
                "[useOpenCodeEvents] Server error:",
                eventData.error
              )
              setError(eventData.error || "Unknown error")
              if (callbacksRef.current.onError) {
                callbacksRef.current.onError(
                  new Error(eventData.error || "Unknown error")
                )
              }
              return
            }

            // Handle message.part.updated events
            if (eventType === "message.part.updated") {
              const props = eventData.properties as
                PartUpdatedProperties | undefined

              if (!props?.part) return

              const part = props.part
              const partType = part.type

              // Handle tool part updates
              if (partType === "tool") {
                if (callbacksRef.current.onToolUpdate) {
                  const toolExecution: ToolExecution = {
                    id: part.id,
                    messageID: part.messageID,
                    callID: part.callID || part.id,
                    tool: part.tool || "unknown",
                    status: part.state?.status || "pending",
                    input: part.state?.input,
                    output: part.state?.output,
                    error: part.state?.error,
                    startTime: part.state?.time?.start,
                    endTime: part.state?.time?.end,
                  }
                  callbacksRef.current.onToolUpdate(toolExecution)
                }
                return
              }

              showPart({ ...part, text: part.text || "" }, props.delta || "")
              return
            }

            // Text and reasoning stream as deltas between two updates of the
            // part, the first of which is empty
            if (eventType === "message.part.delta") {
              const props = eventData.properties as
                PartDeltaProperties | undefined
              const part = streamed.get(props?.partID ?? "")
              if (part && props?.field === "text" && props.delta) {
                showPart(
                  { ...part, text: part.text + props.delta },
                  props.delta
                )
              }
              return
            }

            // Handle message.updated events
            if (eventType === "message.updated") {
              const props = eventData.properties as
                MessageUpdatedProperties | undefined

              if (props?.info?.role === "user") {
                callbacksRef.current.onQuestion?.(
                  props.info.id,
                  props.info.time?.created ?? Date.now()
                )
              }
              if (
                callbacksRef.current.onMessageComplete &&
                props?.info?.time?.completed
              ) {
                const messageId = props.info.id
                callbacksRef.current.onMessageComplete(messageId)
              }
              return
            }

            // The first event of OpenCode's own stream
            if (eventType === "server.connected") {
              // Not on open: a server that accepts and has no events would be
              // asked every second
              reconnectAttemptsRef.current = 0
              callbacksRef.current.onConnected?.(!hadEvents)
              hadEvents = true
              return
            }

            // Handle session.status events
            if (eventType === "session.status") {
              const props = eventData.properties as
                SessionStatusProperties | undefined

              const status = props?.status
              if (callbacksRef.current.onSessionStatus && status) {
                if (typeof status === "string") {
                  callbacksRef.current.onSessionStatus(status)
                } else if (status.type) {
                  callbacksRef.current.onSessionStatus(status.type, {
                    attempt: status.attempt,
                    message: status.message,
                  })
                }
              }
              return
            }

            // Handle session.error events (provider errors, unreachable providers)
            if (eventType === "session.error") {
              const props = eventData.properties as
                SessionErrorProperties | undefined
              if (callbacksRef.current.onSessionError && props?.error) {
                callbacksRef.current.onSessionError(props.error)
              }
              return
            }

            // Handle permission.asked or permission.updated events (permission request from AI)
            if (
              eventType === "permission.asked" ||
              eventType === "permission.updated"
            ) {
              const props = eventData.properties as
                PermissionAskedProperties | undefined

              console.log(
                "[useOpenCodeEvents] Permission event raw:",
                JSON.stringify(eventData, null, 2)
              )

              if (callbacksRef.current.onPermissionAsked) {
                // v2 SDK PermissionRequest structure:
                // { id, sessionID, permission (type string), patterns (array), metadata, always, tool? }
                // props IS the PermissionRequest object directly

                if (!props?.id) {
                  console.error(
                    "[useOpenCodeEvents] Could not find permission ID in event:",
                    eventData
                  )
                  return
                }

                const pendingPermission: PendingPermission = {
                  id: props.id,
                  sessionID: props.sessionID || "",
                  permission: props.permission || "unknown", // "permission" field is the type (bash, edit, etc.)
                  patterns: Array.isArray(props.patterns) ? props.patterns : [],
                  metadata: {
                    ...(props.metadata || {}),
                    messageID: props.tool?.messageID,
                    callID: props.tool?.callID,
                    always: props.always,
                  },
                  createdAt: Date.now(),
                }

                console.log(
                  "[useOpenCodeEvents] Created pending permission:",
                  pendingPermission
                )
                callbacksRef.current.onPermissionAsked(pendingPermission)
              }
              return
            }

            // Handle permission.replied events
            if (eventType === "permission.replied") {
              const props = eventData.properties as
                PermissionRepliedProperties | undefined

              console.log(
                "[useOpenCodeEvents] Permission replied:",
                JSON.stringify(props, null, 2)
              )

              if (
                callbacksRef.current.onPermissionReplied &&
                props?.requestID
              ) {
                callbacksRef.current.onPermissionReplied(
                  props.requestID,
                  true // Server confirmed the reply
                )
              }
              return
            }

            // Log unhandled events for debugging (e.g., file.watcher.updated, input.queued)
            console.warn(
              `[useOpenCodeEvents] Unhandled event type: ${eventType}`,
              {
                type: eventType,
                data: eventData,
              }
            )
          } catch (error) {
            console.error(
              "[useOpenCodeEvents] Failed to parse message:",
              error,
              event.data
            )
          }
        }

        ws.onerror = (err) => {
          console.error("[useOpenCodeEvents] WebSocket error:", err)
          setError("Connection error")
        }

        ws.onclose = () => {
          console.log("[useOpenCodeEvents] WebSocket closed")
          setIsConnected(false)
          setError("Connection closed")

          // An outage can last, so the retries do not end, only slow down
          const delay = Math.min(
            1000 * Math.pow(2, reconnectAttemptsRef.current),
            30000
          )
          reconnectAttemptsRef.current++
          console.log(
            `[useOpenCodeEvents] Reconnecting in ${delay}ms (attempt ${reconnectAttemptsRef.current})`
          )
          reconnectTimeoutRef.current = setTimeout(connect, delay)

          // Long enough to tell the user's side that nothing comes
          if (reconnectAttemptsRef.current === ATTEMPTS_BEFORE_ERROR) {
            callbacksRef.current.onError?.(
              new Error("Failed to connect to OpenCode event stream")
            )
          }
        }
      } catch (error) {
        console.error("[useOpenCodeEvents] Failed to create WebSocket:", error)
        setError(String(error))
        if (callbacksRef.current.onError) {
          callbacksRef.current.onError(
            error instanceof Error
              ? error
              : new Error("Failed to create WebSocket")
          )
        }
      }
    }

    connect()

    return () => {
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current)
        reconnectTimeoutRef.current = null
      }
      if (wsRef.current) {
        console.log("[useOpenCodeEvents] Closing WebSocket connection")
        // A closed socket must not schedule a reconnect for a stale session,
        // and one that is still connecting must not deliver events twice
        wsRef.current.onclose = null
        wsRef.current.onmessage = null
        wsRef.current.close()
        wsRef.current = null
      }
      setIsConnected(false)
    }
  }, [containerId, sessionId, directory, enabled, connectionAttempt])

  // Reconnect function exposed to caller
  const reconnect = useCallback(() => {
    reconnectAttemptsRef.current = 0
    setConnectionAttempt((n) => n + 1)
  }, [])

  return { isConnected, error, reconnect }
}
