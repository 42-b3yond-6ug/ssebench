/**
 * Attaches each launch's container once it runs. It lives above the sidebar,
 * which a phone unmounts while its drawer is closed.
 */

import { useEffect, useRef } from "react"
import { useContainers } from "../context/useContainers"
import { useLaunchContext } from "../context/useLaunchContext"

export function useLaunchAutoAttach(): void {
  const {
    containers,
    activeLaunchId,
    currentView,
    attachContainerDirect,
    refreshContainers,
  } = useContainers()
  const { allLaunches, isConnected, clear: clearLaunch } = useLaunchContext()

  // Track which launch_ids we've already started auto-attaching
  const attachedLaunchIds = useRef<Set<string>>(new Set())

  // Auto-attach container when any launch transitions to "running".
  // Uses fresh data from refreshContainers() and attachContainerDirect()
  // to avoid stale closure issues.
  useEffect(() => {
    for (const entry of allLaunches) {
      const { status } = entry
      if (
        status.status === "running" &&
        status.containerId &&
        !attachedLaunchIds.current.has(status.launch_id)
      ) {
        attachedLaunchIds.current.add(status.launch_id)
        const launchId = status.launch_id
        const containerId = status.containerId

        // Capture whether user is currently viewing THIS launch's log
        const isViewingThisLaunch =
          currentView === "launching" && activeLaunchId === launchId

        // Refresh to pick up the new container, using returned fresh data
        refreshContainers().then((freshContainers) => {
          const container = freshContainers.find((c) => c.id === containerId)
          if (container) {
            // switchTo=true if user was watching this launch, false otherwise
            attachContainerDirect(container, isViewingThisLaunch)
          }
          // Always clear the launch entry from the sidebar
          clearLaunch(launchId)
        })
      }
    }
  }, [
    allLaunches,
    currentView,
    activeLaunchId,
    refreshContainers,
    attachContainerDirect,
    clearLaunch,
  ])

  // The first page that sees a launch run clears it for all. One that was away
  // then finds its run by the launch ID, which is the run's ID too.
  const clearedId =
    currentView === "launching" &&
    isConnected &&
    !allLaunches.some((entry) => entry.status.launch_id === activeLaunchId)
      ? activeLaunchId
      : null
  useEffect(() => {
    if (clearedId) refreshContainers()
  }, [clearedId, refreshContainers])
  const run = containers.find((c) => c.id === clearedId)
  useEffect(() => {
    if (run) attachContainerDirect(run, true)
  }, [run, attachContainerDirect])
}
