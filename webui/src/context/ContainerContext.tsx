/**
 * Container Context - Global state for Docker container management
 *
 * Provides:
 * - List of available SSEBench containers (from API)
 * - Attached containers (tabs the user has opened)
 * - Active container ID (current tab)
 * - Actions to attach, detach, and switch containers
 * - Current view state (home, launch, or container)
 */

import { useState, useCallback, useEffect, useRef, type ReactNode } from "react"
import type { DockerContainer, ContainersResponse } from "../types/container"
import { apiFetch } from "../lib/api"
import { STATIC_SITE } from "../lib/staticSite"
import { ContainerContext, type ViewType } from "./useContainers"

/** Recent container entry with timestamp */
interface RecentContainer {
  id: string
  timestamp: number
}

// LocalStorage key for recent containers
const RECENT_CONTAINERS_KEY = "ssebench:recentContainers"

/**
 * How long an open run may be missing from the list before it counts as
 * removed. The CLI removes a run's container first and writes its summary, by
 * which the list finds it from then on, up to 30 seconds later.
 */
const MISSING_MS = 60_000

/** How often the list is read again while a run goes on */
const REFRESH_MS = 15_000
/** How often it is read once all runs are over: a grade can come after the end */
const LAST_REFRESHES = 4
/** Every how many of those times it is read while only graded runs are kept */
const KEPT_REFRESH = 4

/** `next`, or `prev` when it says the same, so that nothing renders again */
function unlessSame<T>(prev: T, next: T): T {
  return JSON.stringify(prev) === JSON.stringify(next) ? prev : next
}

// Load recent containers from localStorage
function loadRecentContainers(): RecentContainer[] {
  try {
    const stored = localStorage.getItem(RECENT_CONTAINERS_KEY)
    if (!stored) return []
    return JSON.parse(stored)
  } catch {
    return []
  }
}

// Save recent containers to localStorage
function saveRecentContainers(recent: RecentContainer[]) {
  try {
    localStorage.setItem(RECENT_CONTAINERS_KEY, JSON.stringify(recent))
  } catch (err) {
    console.error("Failed to save recent containers:", err)
  }
}

// Track a container as recently accessed
function trackRecentContainer(id: string) {
  const recent = loadRecentContainers()

  // Remove existing entry if present
  const filtered = recent.filter((r) => r.id !== id)

  // Add to front with current timestamp
  const updated = [{ id, timestamp: Date.now() }, ...filtered]

  // Keep only last 10
  const trimmed = updated.slice(0, 10)

  saveRecentContainers(trimmed)
}

export function ContainerProvider({ children }: { children: ReactNode }) {
  const [containers, setContainers] = useState<DockerContainer[]>([])
  const [attachedContainers, setAttachedContainers] = useState<
    DockerContainer[]
  >([])
  const [activeContainerId, setActiveContainerId] = useState<string | null>(
    null
  )
  const [currentView, setCurrentView] = useState<ViewType>("home")
  const [activeLaunchId, setActiveLaunchId] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Since when each run that was listed once is missing from the list
  const missingSinceRef = useRef(new Map<string, number | null>())
  // Counts the requests for the list, and which one the page shows
  const askedRef = useRef(0)
  const shownRef = useRef(0)

  // Derive active container from ID
  const activeContainer =
    attachedContainers.find((c) => c.id === activeContainerId) || null

  const fetchContainers = useCallback(async (): Promise<DockerContainer[]> => {
    const asked = ++askedRef.current
    const response = await apiFetch("/api/containers")

    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`)
    }

    const data: ContainersResponse = await response.json()
    // The answer to a later request can come first
    if (asked < shownRef.current) return data.containers
    shownRef.current = asked
    setContainers((prev) => unlessSame(prev, data.containers))

    const listed = new Map(data.containers.map((c) => [c.id, c]))
    const removed = new Set<string>()
    // Without its backend, the server does not know which runs are live
    if (!data.runnerError) {
      const missingSince = missingSinceRef.current
      for (const id of listed.keys()) missingSince.set(id, null)
      for (const [id, since] of missingSince) {
        if (listed.has(id)) continue
        if (since === null) missingSince.set(id, Date.now())
        else if (Date.now() - since >= MISSING_MS) removed.add(id)
      }
    }

    // Update attached containers with fresh data (status might have changed)
    setAttachedContainers((prev) =>
      unlessSame(
        prev,
        prev
          .filter((attached) => !removed.has(attached.id))
          .map((attached) => listed.get(attached.id) ?? attached)
      )
    )
    setActiveContainerId((prevId) =>
      prevId && removed.has(prevId) ? null : prevId
    )

    return data.containers
  }, [])

  const refreshContainers = useCallback(async (): Promise<
    DockerContainer[]
  > => {
    setIsLoading(true)
    setError(null)
    try {
      return await fetchContainers()
    } catch (err) {
      const message =
        err instanceof Error ? err.message : "Failed to fetch containers"
      setError(message)
      console.error("Failed to fetch containers:", err)
      return []
    } finally {
      setIsLoading(false)
    }
  }, [fetchContainers])

  // The state of the runs changes without the page having a part in it. The
  // next look makes up for one that fails.
  const hasLiveRun = [...containers, ...attachedContainers].some(
    (c) => c.status !== "exited" && !c.grade
  )
  const hasKeptRun = containers.some((c) => c.status !== "exited")
  useEffect(() => {
    if (STATIC_SITE) return
    let times = 0
    // A busy host can take longer for the list than the time between two looks
    let isLooking = false
    const look = async () => {
      if (document.hidden || isLooking) return
      isLooking = true
      await fetchContainers().catch(() => {})
      isLooking = false
    }
    const timer = setInterval(() => {
      times++
      if (hasLiveRun || times <= LAST_REFRESHES) look()
      else if (!hasKeptRun) clearInterval(timer)
      else if (times % KEPT_REFRESH === 0) look()
    }, REFRESH_MS)
    document.addEventListener("visibilitychange", look)
    return () => {
      clearInterval(timer)
      document.removeEventListener("visibilitychange", look)
    }
  }, [hasLiveRun, hasKeptRun, fetchContainers])

  const attachContainer = useCallback(
    (id: string) => {
      // Track in recent containers
      trackRecentContainer(id)

      // Check if already attached
      const existingIndex = attachedContainers.findIndex((c) => c.id === id)
      if (existingIndex !== -1) {
        // Already attached, just switch to it
        setActiveContainerId(id)
        setActiveLaunchId(null)
        setCurrentView("container")
        return
      }

      // Find container in available list
      const container = containers.find((c) => c.id === id)
      if (!container) {
        console.error("Container not found:", id)
        return
      }

      // Add to attached list and make active
      setAttachedContainers((prev) => [...prev, container])
      setActiveContainerId(id)
      setActiveLaunchId(null)
      setCurrentView("container")
    },
    [containers, attachedContainers]
  )

  const attachContainerDirect = useCallback(
    (container: DockerContainer, switchTo: boolean) => {
      trackRecentContainer(container.id)

      // Add to attached list if not already there (functional update — no stale closure)
      setAttachedContainers((prev) => {
        if (prev.some((c) => c.id === container.id)) return prev
        return [...prev, container]
      })

      if (switchTo) {
        setActiveContainerId(container.id)
        setActiveLaunchId(null)
        setCurrentView("container")
      }
    },
    []
  )

  const detachContainer = useCallback(
    (id: string) => {
      const index = attachedContainers.findIndex((c) => c.id === id)
      if (index === -1) return

      // Remove from attached list
      const newAttached = attachedContainers.filter((c) => c.id !== id)
      setAttachedContainers(newAttached)

      // If this was the active container, switch to previous or next
      if (activeContainerId === id) {
        if (newAttached.length === 0) {
          setActiveContainerId(null)
          setCurrentView("home")
        } else if (index > 0) {
          // Switch to previous tab
          setActiveContainerId(newAttached[index - 1].id)
        } else {
          // Was first tab, switch to new first (which was previously second)
          setActiveContainerId(newAttached[0].id)
        }
      }
    },
    [attachedContainers, activeContainerId]
  )

  const setActiveContainer = useCallback(
    (id: string | null) => {
      if (id === null) {
        // Switch to home
        setActiveContainerId(null)
        setActiveLaunchId(null)
        setCurrentView("home")
      } else if (attachedContainers.some((c) => c.id === id)) {
        // Switch to attached container
        setActiveContainerId(id)
        setActiveLaunchId(null)
        setCurrentView("container")
      }
    },
    [attachedContainers]
  )

  const showHome = useCallback(() => {
    setActiveContainerId(null)
    setActiveLaunchId(null)
    setCurrentView("home")
  }, [])

  const showLaunch = useCallback((launchId: string) => {
    setActiveContainerId(null)
    setActiveLaunchId(launchId)
    setCurrentView("launching")
  }, [])

  const isAttached = useCallback(
    (id: string) => {
      return attachedContainers.some((c) => c.id === id)
    },
    [attachedContainers]
  )

  const getRecentContainers = useCallback(() => {
    const recent = loadRecentContainers()

    // Map to full container objects, filtering out containers that no longer exist
    const recentContainers = recent
      .map((r) => containers.find((c) => c.id === r.id))
      .filter((c): c is DockerContainer => c !== undefined)

    return recentContainers
  }, [containers])

  // Initial fetch on mount — auto-attach all running containers
  useEffect(() => {
    const init = async () => {
      const freshContainers = await refreshContainers()

      // Auto-attach all running containers so the user sees them on page load/refresh.
      // A static showcase has no way to attach later, so it attaches every run.
      const running = STATIC_SITE
        ? freshContainers
        : freshContainers.filter((c) => c.status === "running")
      if (running.length > 0) {
        setAttachedContainers((prev) => {
          const existingIds = new Set(prev.map((c) => c.id))
          const toAdd = running.filter((c) => !existingIds.has(c.id))
          return toAdd.length > 0 ? [...prev, ...toAdd] : prev
        })
      }
    }
    init()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <ContainerContext.Provider
      value={{
        containers,
        attachedContainers,
        activeContainerId,
        activeContainer,
        currentView,
        activeLaunchId,
        isLoading,
        error,
        attachContainer,
        attachContainerDirect,
        detachContainer,
        setActiveContainer,
        isAttached,
        refreshContainers,
        showHome,
        showLaunch,
        getRecentContainers,
      }}
    >
      {children}
    </ContainerContext.Provider>
  )
}
