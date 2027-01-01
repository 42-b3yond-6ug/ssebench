/**
 * Hook for subscribing to container logs via WebSocket
 *
 * Streams the run container's logs through the server.
 * Unlike LaunchContext logs (which capture Python subprocess output),
 * this streams logs directly from the Docker container.
 */

import { useState, useEffect } from "react"
import { openWebSocket } from "../lib/api"

const MAX_RETRY_MS = 30_000

interface UseContainerLogsReturn {
  logs: string[]
  isConnected: boolean
  error: string | null
}

export function useContainerLogs(
  containerId: string | null
): UseContainerLogsReturn {
  const [logs, setLogs] = useState<string[]>([])
  const [isConnected, setIsConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Clear logs when container changes
  const [logsContainerId, setLogsContainerId] = useState(containerId)
  if (containerId !== logsContainerId) {
    setLogsContainerId(containerId)
    setLogs([])
    setError(null)
    setIsConnected(false)
  }

  useEffect(() => {
    if (!containerId) return

    const wsPath = `/api/containers/${containerId}/logs-ws`
    let ws: WebSocket
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    let steadyTimer: ReturnType<typeof setTimeout> | undefined
    let attempt = 0
    // The run is over and its log complete
    let isComplete = false

    const connect = () => {
      console.log("[useContainerLogs] Connecting to:", wsPath)
      ws = openWebSocket(wsPath)
      // Each connection brings the log from its start. What is on screen stays
      // until the new one has caught up, so the reader keeps their place.
      const lines: string[] = []

      ws.onopen = () => {
        console.log("[useContainerLogs] WebSocket connected")
        setIsConnected(true)
        setError(null)
        // Lines alone do not show that the log works: a command that fails
        // each time may print some first
        steadyTimer = setTimeout(() => (attempt = 0), MAX_RETRY_MS)
      }

      ws.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data)

          if (message.type === "log") {
            lines.push(message.data)
            setLogs((prev) => (lines.length < prev.length ? prev : [...lines]))
          } else if (message.type === "error") {
            console.error(
              "[useContainerLogs] Server error:",
              message.data?.error
            )
            setError(message.data?.error)
            // A server that has just started may not know the run yet
            ws.close()
          } else if (message.type === "end") {
            console.log(
              "[useContainerLogs] Log stream ended, exit code:",
              message.data?.exitCode
            )
            // A server that stops ends the stream too, with another code
            isComplete = message.data?.exitCode === 0
            if (isComplete) setLogs([...lines])
            else ws.close()
          }
        } catch (err) {
          console.error("[useContainerLogs] Failed to parse message:", err)
        }
      }

      ws.onerror = (err) => {
        console.error("[useContainerLogs] WebSocket error:", err)
        setError("WebSocket connection error")
      }

      ws.onclose = () => {
        console.log("[useContainerLogs] WebSocket disconnected")
        clearTimeout(steadyTimer)
        if (isComplete) return
        setIsConnected(false)
        retryTimer = setTimeout(
          connect,
          Math.min(1000 * 2 ** attempt, MAX_RETRY_MS)
        )
        attempt++
      }
    }
    connect()

    return () => {
      clearTimeout(retryTimer)
      clearTimeout(steadyTimer)
      // Also while it is still connecting: it would bring this run's logs into
      // the next one's
      ws.onopen = null
      ws.onmessage = null
      ws.onerror = null
      ws.onclose = null
      ws.close()
    }
  }, [containerId])

  return { logs, isConnected: !!containerId && isConnected, error }
}
