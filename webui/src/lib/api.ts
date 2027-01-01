/**
 * API configuration and utilities
 *
 * The API is always same-origin: the production server serves the front end
 * itself, and the Vite dev and preview servers proxy /api to the backend.
 */

import { getAuthToken, notifyAuthRequired, webSocketProtocols } from "./auth"
import { STATIC_SITE, staticFetch, staticSocket } from "./staticSite"

/**
 * Fetch wrapper that adds the access token, if any
 */
export async function apiFetch(
  path: string,
  options?: RequestInit
): Promise<Response> {
  if (STATIC_SITE) return staticFetch(path, options)
  const headers = new Headers(options?.headers)
  const token = getAuthToken()
  if (token) {
    headers.set("Authorization", `Bearer ${token}`)
  }
  const response = await fetch(path, { ...options, headers })
  if (response.status === 401) {
    notifyAuthRequired()
  }
  return response
}

/**
 * Open a WebSocket to an API path on the current origin
 *
 * Uses ws:// for http:// and wss:// for https://
 */
export function openWebSocket(path: string): WebSocket {
  if (STATIC_SITE) return staticSocket(path)
  const { protocol, host } = window.location
  const wsProtocol = protocol === "https:" ? "wss:" : "ws:"
  return new WebSocket(`${wsProtocol}//${host}${path}`, webSocketProtocols())
}

// =============================================================================
// SDK API Functions - Fetch data from SDK daemon via backend proxy
// =============================================================================

import type {
  DeliverableResponse,
  DiffResponse,
  ReviewResponse,
} from "../types/container"
import type {
  Task,
  TaskSource,
  LaunchConfig,
  LaunchStatus,
  LaunchConfigInfo,
  DoctorResult,
} from "../types/launch"

/**
 * Fetch the reference patch. The server reads it on the host, from the run
 * directory once the run is over or from the task's local folder; the diff is
 * empty when neither has it.
 */
export async function fetchReferencePatch(
  containerId: string
): Promise<DiffResponse> {
  const response = await apiFetch(
    `/api/containers/${containerId}/reference/patch`
  )
  if (!response.ok) {
    throw new Error(`Failed to fetch reference patch: ${response.status}`)
  }
  return response.json()
}

/**
 * Fetch the reviewer's note of a run. It is unavailable for a run that is
 * still going and for one nobody reviewed.
 */
export async function fetchDeliverable(
  containerId: string
): Promise<DeliverableResponse> {
  const response = await apiFetch(`/api/containers/${containerId}/deliverable`)
  if (!response.ok) {
    throw new Error(`Failed to fetch the deliverable: ${response.status}`)
  }
  return response.json()
}

export async function fetchReview(
  containerId: string
): Promise<ReviewResponse> {
  const response = await apiFetch(`/api/containers/${containerId}/review`)
  if (!response.ok) {
    throw new Error(`Failed to fetch review: ${response.status}`)
  }
  return response.json()
}

// =============================================================================
// Container Management Functions
// =============================================================================

/**
 * Stop a running container
 * @param containerId Container ID to stop
 * @returns true if stopped successfully
 */
export async function stopContainer(containerId: string): Promise<boolean> {
  const response = await apiFetch(`/api/containers/${containerId}/stop`, {
    method: "POST",
  })
  if (!response.ok) {
    throw new Error(`Failed to stop container: ${response.status}`)
  }
  const data = await response.json()
  return data.stopped
}

/**
 * Remove a stopped container
 * @param containerId Container ID to remove
 * @returns true if removed successfully
 */
export async function removeContainer(containerId: string): Promise<boolean> {
  const response = await apiFetch(`/api/containers/${containerId}/remove`, {
    method: "POST",
  })
  if (!response.ok) {
    throw new Error(`Failed to remove container: ${response.status}`)
  }
  const data = await response.json()
  return data.removed
}

// =============================================================================
// Launch API Functions - Task launcher
// =============================================================================

/**
 * Fetch available tasks from local or remote (task catalog) source
 */
export async function fetchLaunchTasks(source: TaskSource): Promise<Task[]> {
  const response = await apiFetch(`/api/launch/tasks?source=${source}`)
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(data.error || `Failed to fetch tasks: ${response.status}`)
  }
  const data = await response.json()
  return data.tasks || []
}

/**
 * Fetch available models
 */
export async function fetchLaunchModels(): Promise<string[]> {
  const response = await apiFetch("/api/launch/models")
  if (!response.ok) {
    throw new Error(`Failed to fetch models: ${response.status}`)
  }
  const data = await response.json()
  return data.models || []
}

/**
 * Fetch available agents
 */
export async function fetchLaunchAgents(): Promise<string[]> {
  const response = await apiFetch("/api/launch/agents")
  if (!response.ok) {
    throw new Error(`Failed to fetch agents: ${response.status}`)
  }
  const data = await response.json()
  return data.agents || []
}

/**
 * Fetch launch configuration (which task sources are available)
 */
export async function fetchLaunchConfig(): Promise<LaunchConfigInfo> {
  const response = await apiFetch("/api/launch/config")
  if (!response.ok) {
    throw new Error(`Failed to fetch launch config: ${response.status}`)
  }
  return response.json()
}

/**
 * Fetch the CLI's checks, with the provider keys each model lacks
 */
export async function fetchDoctor(): Promise<DoctorResult> {
  const response = await apiFetch("/api/launch/doctor")
  if (!response.ok) {
    throw new Error(`Failed to fetch the CLI's checks: ${response.status}`)
  }
  return response.json()
}

/** The server answered that it did not start the launch */
export class LaunchRefusedError extends Error {}

/**
 * Launch a new benchmark task. Any error but LaunchRefusedError leaves open
 * whether it started: the answer was lost, or is not the server's own.
 */
export async function launchTask(config: LaunchConfig): Promise<LaunchStatus> {
  const response = await apiFetch("/api/launch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  })
  if (!response.ok) {
    const data = await response.json()
    throw new LaunchRefusedError(
      data.error || `Launch failed: ${response.status}`
    )
  }
  return response.json()
}

/**
 * Cancel a specific launch
 */
export async function cancelLaunch(launchId: string): Promise<boolean> {
  const response = await apiFetch("/api/launch/cancel", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ launch_id: launchId }),
  })
  if (!response.ok) {
    throw new Error(`Failed to cancel launch: ${response.status}`)
  }
  const data = await response.json()
  return data.cancelled
}

/**
 * Clear a specific launch entry
 */
export async function clearLaunchEntry(launchId: string): Promise<void> {
  const response = await apiFetch("/api/launch/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ launch_id: launchId }),
  })
  if (!response.ok) {
    throw new Error(`Failed to clear launch entry: ${response.status}`)
  }
}

/**
 * Clear all launch entries
 */
export async function clearAllLaunches(): Promise<void> {
  const response = await apiFetch("/api/launch/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  })
  if (!response.ok) {
    throw new Error(`Failed to clear launches: ${response.status}`)
  }
}
