/**
 * Hook for subscribing to container logs via WebSocket
 *
 * Streams the run container's logs through the server.
 * Unlike LaunchContext logs (which capture Python subprocess output),
 * this streams logs directly from the Docker container.
 */

import { useState, useEffect, useRef, useCallback } from "react"
import { openWebSocket } from "../lib/api"

interface UseContainerLogsReturn {
  logs: string[]
  isConnected: boolean
  error: string | null
  clearLogs: () => void
}

export function useContainerLogs(
  containerId: string | null
): UseContainerLogsReturn {
  const [logs, setLogs] = useState<string[]>([])
  const [isConnected, setIsConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const wsRef = useRef<WebSocket | null>(null)

  // Clear logs when container changes
  const [logsContainerId, setLogsContainerId] = useState(containerId)
  if (containerId !== logsContainerId) {
    setLogsContainerId(containerId)
    setLogs([])
    setError(null)
  }

  useEffect(() => {
    if (!containerId) return

    const wsPath = `/api/containers/${containerId}/logs-ws`
    console.log("[useContainerLogs] Connecting to:", wsPath)

    const ws = openWebSocket(wsPath)
    wsRef.current = ws

    ws.onopen = () => {
      console.log("[useContainerLogs] WebSocket connected")
      setIsConnected(true)
      setError(null)
    }

    ws.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data)

        if (message.type === "log") {
          setLogs((prev) => [...prev, message.data])
        } else if (message.type === "error") {
          console.error("[useContainerLogs] Server error:", message.data?.error)
          setError(message.data?.error)
        } else if (message.type === "end") {
          console.log(
            "[useContainerLogs] Log stream ended, exit code:",
            message.data?.exitCode
          )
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
      setIsConnected(false)
    }

    return () => {
      // Also while it is still connecting: it would bring this run's logs into
      // the next one's
      ws.onopen = null
      ws.onmessage = null
      ws.onerror = null
      ws.onclose = null
      ws.close()
    }
  }, [containerId])

  const clearLogs = useCallback(() => {
    setLogs([])
  }, [])

  return { logs, isConnected: !!containerId && isConnected, error, clearLogs }
}
