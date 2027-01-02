/**
 * Unified SDK WebSocket Hook
 *
 * Provides all SDK data through a single WebSocket connection:
 * - Connection status and SDK readiness
 * - Project metadata
 * - Changed files and diff
 * - Agent dialog entries
 * - Evaluation result
 *
 * Replaces: useSDKData, useAgentDialog, useEvaluationResult
 */

import { useCallback, useLayoutEffect, useRef, useState } from "react"
import { openWebSocket } from "../lib/api"
import type {
  ProjectInfo,
  ChangedFile,
  DialogEntry,
  EvaluationResultResponse,
} from "../types/container"

// =============================================================================
// Types
// =============================================================================

type ConnectionStatus = "connecting" | "ready" | "error" | "disconnected"

interface SDKWebSocketState {
  // Connection state
  status: ConnectionStatus
  retryAttempt: number
  error: string | null
  sdkVersion: string | null

  // SDK data
  project: ProjectInfo | null
  files: ChangedFile[]
  diff: string
  /** Whether the files and the diff are still on their way */
  changesPending: boolean
  dialogEntries: DialogEntry[]
  evaluationResult: EvaluationResultResponse | null

  // Computed properties
  isInitializing: boolean
  sdkReady: boolean
  isComplete: boolean
  totalAdditions: number
  totalDeletions: number
  latestDialogSeq: number
}

interface SDKWebSocketReturn extends SDKWebSocketState {
  /** Manually reconnect the WebSocket */
  reconnect: () => void
}

// =============================================================================
// Initial State
// =============================================================================

const initialState: SDKWebSocketState = {
  status: "disconnected",
  retryAttempt: 0,
  error: null,
  sdkVersion: null,
  project: null,
  files: [],
  diff: "",
  changesPending: false,
  dialogEntries: [],
  evaluationResult: null,
  isInitializing: true,
  sdkReady: false,
  isComplete: false,
  totalAdditions: 0,
  totalDeletions: 0,
  latestDialogSeq: -1,
}

/** The state a container starts from, before its socket reports anything */
function stateFor(containerId: string | null): SDKWebSocketState {
  return containerId ? { ...initialState, status: "connecting" } : initialState
}

// =============================================================================
// Hook
// =============================================================================

export function useSDKWebSocket(
  containerId: string | null
): SDKWebSocketReturn {
  const [state, setState] = useState<SDKWebSocketState>(() =>
    stateFor(containerId)
  )
  const [stateContainerId, setStateContainerId] = useState(containerId)
  if (containerId !== stateContainerId) {
    setStateContainerId(containerId)
    setState(stateFor(containerId))
  }
  // Bumped to replace the socket with a new one
  const [generation, setGeneration] = useState(0)
  const reconnectAttemptRef = useRef(0)
  // Whether this run was ever ready, and so has content to keep on the screen
  const hasLoadedRef = useRef(false)
  const hasDiffRef = useRef(false)

  const reconnect = useCallback(() => {
    reconnectAttemptRef.current = 0
    setState((s) => ({ ...s, status: "connecting", error: null }))
    setGeneration((n) => n + 1)
  }, [])

  // Both are layout effects, which run before the effects of the logs and the
  // terminals: a browser opens the sockets to one host one after the other, and
  // over a slow connection the dialog should not wait for theirs.

  // Retries count per run
  useLayoutEffect(() => {
    reconnectAttemptRef.current = 0
    hasLoadedRef.current = false
    hasDiffRef.current = false
  }, [containerId])

  useLayoutEffect(() => {
    if (!containerId) return
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    // The server sends every new client the whole dialog before its updates,
    // so the first dialog message replaces what an earlier socket delivered.
    let replayed = false

    const wsPath = `/api/containers/${containerId}/sdk-ws`
    console.log(`[useSDKWebSocket] Connecting to: ${wsPath}`)

    const ws = openWebSocket(wsPath)

    ws.onopen = () => {
      console.log("[useSDKWebSocket] WebSocket connected")
    }

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)

        switch (msg.type) {
          case "status":
            if (msg.status === "connecting") {
              setState((s) => ({
                ...s,
                status: "connecting",
                retryAttempt: msg.retryAttempt || 0,
                // After a reconnect, what has loaded stays readable
                isInitializing: !hasLoadedRef.current,
                sdkReady: false,
              }))
            } else if (msg.status === "ready") {
              // Not on open: a server that accepts and then fails would be
              // retried every second for good
              reconnectAttemptRef.current = 0
              // After a reconnect, a diff that has loaded stays readable
              const changesPending =
                !hasDiffRef.current && msg.changesPending === true
              hasLoadedRef.current = true
              setState((s) => ({
                ...s,
                changesPending,
                status: "ready",
                retryAttempt: 0,
                isInitializing: false,
                sdkReady: true,
                // A server that already follows the run leaves it out
                sdkVersion: msg.sdkVersion || s.sdkVersion,
                error: null,
              }))
            } else if (msg.status === "error" && hasLoadedRef.current) {
              // The run was there, so the server cannot see it yet: one that
              // comes back before its backend says "Run not found". It does
              // not look again on this socket; the close event retries.
              console.error("[useSDKWebSocket] Server error:", msg.error)
              ws.close()
            } else if (msg.status === "error") {
              setState((s) => ({
                ...s,
                status: "error",
                error: msg.error || "Unknown error",
                isInitializing: false,
                sdkReady: false,
              }))
            }
            break

          case "project":
            setState((s) => ({
              ...s,
              project: msg.data,
            }))
            break

          case "files":
            setState((s) => {
              const files = msg.files || []
              return {
                ...s,
                files,
                totalAdditions: files.reduce(
                  (sum: number, f: ChangedFile) => sum + f.additions,
                  0
                ),
                totalDeletions: files.reduce(
                  (sum: number, f: ChangedFile) => sum + f.deletions,
                  0
                ),
              }
            })
            break

          case "diff":
            hasDiffRef.current = true
            setState((s) => ({
              ...s,
              diff: msg.diff || "",
              changesPending: false,
            }))
            break

          case "dialog": {
            const isReplay = !replayed
            replayed = true
            setState((s) => {
              const newEntries = msg.entries || []
              const allEntries: DialogEntry[] = isReplay
                ? newEntries
                : [...s.dialogEntries, ...newEntries]

              // Check if session is complete
              const isComplete = allEntries.some((e) => e.type === "complete")

              return {
                ...s,
                dialogEntries: allEntries,
                latestDialogSeq: msg.lastSeq ?? s.latestDialogSeq,
                isComplete,
              }
            })
            break
          }

          case "result":
            setState((s) => ({
              ...s,
              evaluationResult: msg.result,
            }))
            break

          case "error":
            console.error("[useSDKWebSocket] Server error:", msg.error)
            setState((s) => ({
              ...s,
              error: msg.error || "Server error",
            }))
            break

          default:
            console.warn("[useSDKWebSocket] Unknown message type:", msg.type)
        }
      } catch (error) {
        console.error("[useSDKWebSocket] Failed to parse message:", error)
      }
    }

    ws.onerror = (error) => {
      // The close event follows and retries. What has loaded stays readable,
      // so this is no error of the view.
      console.error("[useSDKWebSocket] WebSocket error:", error)
    }

    ws.onclose = (event) => {
      console.log(
        `[useSDKWebSocket] WebSocket closed: code=${event.code}, reason=${event.reason}`
      )
      setState((s) => ({
        ...s,
        status: "disconnected",
      }))

      // Cleanup detaches this handler, so the server or the network ended
      // the connection, whatever the code: a server that shuts down sends
      // 1000. An outage can last, so the retries do not end, only slow down.
      const delay = Math.min(
        1000 * Math.pow(2, reconnectAttemptRef.current),
        30000
      )
      reconnectAttemptRef.current++
      console.log(
        `[useSDKWebSocket] Reconnecting in ${delay}ms (attempt ${reconnectAttemptRef.current})`
      )
      retryTimer = setTimeout(() => {
        setState((s) => ({ ...s, status: "connecting" }))
        setGeneration((n) => n + 1)
      }, delay)
    }

    return () => {
      clearTimeout(retryTimer)
      console.log("[useSDKWebSocket] Cleaning up WebSocket")
      ws.onopen = null
      ws.onmessage = null
      ws.onerror = null
      ws.onclose = null
      ws.close(1000, "Component unmounted")
    }
  }, [containerId, generation])

  return {
    ...state,
    reconnect,
  }
}
