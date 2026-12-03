/**
 * Left sidebar - Container tabs and navigation
 *
 * Features:
 * - "+" button opens ContainerSelector modal
 * - Container cards with status indicator
 * - Health indicator and settings at bottom
 */

import { useState, useEffect, useCallback, useRef } from "react"
import { useContainers } from "../../context/useContainers"
import { useBackendHealth } from "../../hooks/useBackendHealth"
import { useServerInfo } from "../../lib/serverInfo"
import {
  useLaunchContext,
  type LaunchEntry,
} from "../../context/useLaunchContext"
import { useNewPanel, useSettingsPanel } from "../../context/usePanels"
import { DetachModal } from "../DetachModal"
import { ResizeHandle } from "../ui/ResizeHandle"
import { stopContainer, removeContainer } from "../../lib/api"
import {
  groupByTask,
  OUTCOME_STYLE,
  runActor,
  runOutcome,
  runSettings,
} from "../../lib/runStatus"
import { STATIC_SITE } from "../../lib/staticSite"
import type { DockerContainer } from "../../types/container"

interface SidebarProps {
  width: number
  onResizeStart: (e: React.MouseEvent) => void
  isResizing: boolean
}

export function Sidebar({ width, onResizeStart, isResizing }: SidebarProps) {
  const [containerToDetach, setContainerToDetach] =
    useState<DockerContainer | null>(null)

  const {
    attachedContainers,
    activeContainerId,
    activeLaunchId,
    currentView,
    setActiveContainer,
    attachContainerDirect,
    detachContainer,
    showHome,
    showLaunch,
    refreshContainers,
  } = useContainers()
  const { openNewPanel } = useNewPanel()
  const { isHealthy, runner, backend, error, lastCheck } = useBackendHealth()
  // Launching and attaching need the server; a static showcase has none to lose
  const offline = !STATIC_SITE && lastCheck !== null && !isHealthy
  const { terminalHint, readOnly } = useServerInfo()
  const {
    allLaunches,
    cancel: cancelLaunch,
    clear: clearLaunch,
  } = useLaunchContext()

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

  const handleDetachClick = (container: DockerContainer) => {
    setContainerToDetach(container)
  }

  const handleDetach = useCallback(() => {
    if (containerToDetach) {
      detachContainer(containerToDetach.id)
      setContainerToDetach(null)
    }
  }, [containerToDetach, detachContainer])

  const handleDetachAndStop = useCallback(async () => {
    if (containerToDetach) {
      try {
        await stopContainer(containerToDetach.id)
        await removeContainer(containerToDetach.id)
      } catch (error) {
        console.error("Failed to stop/remove container:", error)
      }
      detachContainer(containerToDetach.id)
      setContainerToDetach(null)
    }
  }, [containerToDetach, detachContainer])

  const handleDetachCancel = () => {
    setContainerToDetach(null)
  }

  return (
    <>
      <aside
        className="border-border-subtle bg-bg-hard relative flex flex-col border-r"
        style={{ width }}
      >
        {/* Resize handle on right edge */}
        <ResizeHandle
          edge="right"
          onResizeStart={onResizeStart}
          isResizing={isResizing}
        />

        <div className="border-border-subtle border-b px-4 py-3">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-gruvbox-orange text-lg font-bold">SSEBench</h1>
            <HealthIndicator
              isHealthy={isHealthy}
              runner={runner}
              backend={backend}
              error={error}
            />
          </div>
          {terminalHint && (
            <p className="text-gruvbox-yellow mt-2 text-xs">{terminalHint}</p>
          )}
        </div>

        {/* Container list */}
        <div className="flex-1 overflow-y-auto">
          {/* Show launching cards — one per active launch */}
          {allLaunches.length > 0 && (
            <div className="py-2">
              {allLaunches.map((entry) => (
                <LaunchingCard
                  key={entry.status.launch_id}
                  entry={entry}
                  isActive={
                    currentView === "launching" &&
                    activeLaunchId === entry.status.launch_id
                  }
                  onClick={() => showLaunch(entry.status.launch_id)}
                  onCancel={() => cancelLaunch(entry.status.launch_id)}
                  onClear={() => clearLaunch(entry.status.launch_id)}
                />
              ))}
            </div>
          )}

          {attachedContainers.length === 0 && allLaunches.length === 0 ? (
            <p className="text-fg-4 px-4 py-8 text-center text-sm">
              No containers attached
            </p>
          ) : attachedContainers.length > 0 ? (
            <div className={allLaunches.length > 0 ? "" : "py-2"}>
              {groupByTask(attachedContainers).map(([taskId, runs]) => (
                <div key={taskId} className="mb-1">
                  <div
                    className="text-gruvbox-yellow truncate px-4 pt-1.5 pb-0.5 font-mono text-xs"
                    title={taskId}
                  >
                    {taskId}
                  </div>
                  {runs.map((container) => (
                    <ContainerCard
                      key={container.id}
                      container={container}
                      isActive={container.id === activeContainerId}
                      onClick={() => setActiveContainer(container.id)}
                      onDetachClick={() => handleDetachClick(container)}
                    />
                  ))}
                </div>
              ))}
            </div>
          ) : null}
        </div>

        {/* Bottom section */}
        <div className="border-border-subtle mt-auto border-t">
          {/* Home button */}
          <button
            onClick={showHome}
            className={`flex w-full items-center gap-2 px-4 py-3 text-sm transition-colors ${
              currentView === "home"
                ? "bg-bg-1 text-fg-0"
                : "text-fg-4 hover:bg-bg-1 hover:text-fg"
            }`}
          >
            <HomeIcon />
            <span className="font-medium">Home</span>
          </button>

          {/* Launch button - Opens New Panel (Primary action) */}
          {!readOnly && (
            <button
              onClick={() => openNewPanel("launch")}
              disabled={offline}
              title={offline ? "The server cannot be reached" : undefined}
              className="text-fg-4 hover:bg-bg-1 hover:text-gruvbox-orange flex w-full items-center gap-2 px-4 py-3 text-sm transition-colors disabled:pointer-events-none disabled:opacity-40"
            >
              <RocketIcon />
              <span className="font-medium">Launch New Test</span>
            </button>
          )}

          {/* Attach button - Opens New Panel (Secondary action) */}
          {!STATIC_SITE && (
            <button
              onClick={() => openNewPanel("attach")}
              disabled={offline}
              title={offline ? "The server cannot be reached" : undefined}
              className="text-fg-4 hover:bg-bg-1 hover:text-fg flex w-full items-center gap-2 px-4 py-3 text-sm transition-colors disabled:pointer-events-none disabled:opacity-40"
            >
              <ContainerIcon />
              <span className="font-medium">
                {readOnly ? "Browse Runs" : "Attach to Container"}
              </span>
            </button>
          )}

          {/* Divider */}
          <div className="border-border-subtle border-t" />

          <SettingsButton />
        </div>
      </aside>

      {/* Detach confirmation modal */}
      {containerToDetach && (
        <DetachModal
          container={containerToDetach}
          isOpen={true}
          onDetach={handleDetach}
          onDetachAndStop={handleDetachAndStop}
          onCancel={handleDetachCancel}
        />
      )}
    </>
  )
}

/**
 * A run in the list: who ran it and how it went, its settings below
 */
function ContainerCard({
  container,
  isActive,
  onClick,
  onDetachClick,
}: {
  container: DockerContainer
  isActive: boolean
  onClick: () => void
  onDetachClick: () => void
}) {
  const outcome = runOutcome(container)
  const style = OUTCOME_STYLE[outcome.tone]
  const { model, agent } = runActor(container)
  const settings = runSettings(container)

  return (
    <div
      role="button"
      tabIndex={0}
      aria-current={isActive ? "true" : undefined}
      className={`group focus-visible:ring-gruvbox-orange/60 relative mx-2 my-0.5 cursor-pointer rounded-r border-l-2 transition-colors outline-none focus-visible:ring-2 ${style.edge} ${
        isActive ? "bg-bg-2" : "hover:bg-bg-1"
      }`}
      onClick={onClick}
      onKeyDown={(e) => {
        if (
          e.target === e.currentTarget &&
          (e.key === "Enter" || e.key === " ")
        ) {
          e.preventDefault()
          onClick()
        }
      }}
      title={[
        `Run ${container.runId}`,
        container.createdAt && new Date(container.createdAt).toLocaleString(),
        ...settings.map((setting) => setting.long),
      ]
        .filter(Boolean)
        .join("\n")}
    >
      <div className="py-2 pr-2 pl-3">
        <div className="flex items-center justify-between gap-2">
          <span
            className={`min-w-0 truncate text-sm ${isActive ? "text-fg-0" : "text-fg-2"}`}
          >
            {model ?? agent}
          </span>
          <span
            className={`flex-shrink-0 rounded px-1.5 py-0.5 text-[11px] leading-none font-medium transition-opacity ${style.badge} ${
              STATIC_SITE
                ? ""
                : "group-focus-within:opacity-0 group-hover:opacity-0"
            }`}
          >
            {outcome.label}
          </span>
        </div>
        {(model || settings.length > 0) && (
          // The default difficulty is left out for room; the tooltip has it
          <div className="text-fg-4 mt-1 truncate text-xs">
            {[
              ...(model ? [agent] : []),
              ...settings
                .filter((setting) => !setting.isDefault)
                .map((setting) => setting.short),
            ].join(" · ")}
          </div>
        )}
      </div>

      {/* Detach replaces the badge on hover; a static showcase could not attach again */}
      {!STATIC_SITE && (
        <button
          onClick={(e) => {
            e.stopPropagation()
            onDetachClick()
          }}
          className="text-fg-4 hover:bg-gruvbox-red/20 hover:text-gruvbox-red focus-visible:ring-gruvbox-orange/60 absolute top-1.5 right-1.5 rounded p-1 opacity-0 transition-opacity outline-none group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:ring-2"
          title="Detach"
          aria-label={`Detach ${container.taskId} ${agent}`}
        >
          <CloseIcon />
        </button>
      )}
    </div>
  )
}

/**
 * Launching card - shows status of a single launch
 */
function LaunchingCard({
  entry,
  isActive,
  onClick,
  onCancel,
  onClear,
}: {
  entry: LaunchEntry
  isActive?: boolean
  onClick?: () => void
  onCancel: () => Promise<boolean>
  onClear: () => Promise<void>
}) {
  const { status } = entry
  const isLaunching = status.status === "launching"
  const isFailed = status.status === "failed"

  return (
    <div
      onClick={onClick}
      className={`group relative mx-2 my-0.5 cursor-pointer rounded-r border-l-2 transition-all ${
        isActive
          ? "border-l-gruvbox-aqua bg-bg-1"
          : isFailed
            ? "border-l-gruvbox-red bg-gruvbox-red/10 hover:bg-gruvbox-red/15"
            : "border-l-gruvbox-yellow bg-bg-1 hover:bg-bg-2"
      }`}
    >
      {/* Main content */}
      <div className="px-3 py-2">
        {/* Top row: Status label */}
        <div className="flex items-center gap-2">
          {isLaunching && <SpinnerIcon />}
          {isFailed && <ErrorIcon />}
          <span
            className={`text-sm font-medium ${
              isFailed ? "text-gruvbox-red" : "text-gruvbox-yellow"
            }`}
          >
            {isLaunching ? "Launching..." : "Launch Failed"}
          </span>
        </div>

        {/* Task ID */}
        <div className="text-fg-4 mt-0.5 truncate font-mono text-xs">
          {status.taskId}
        </div>

        {/* Error message if failed */}
        {isFailed && status.error && (
          <div className="text-gruvbox-red/80 mt-1 text-xs">{status.error}</div>
        )}
      </div>

      {/* Cancel/Clear button */}
      <button
        onClick={(e) => {
          e.stopPropagation()
          if (isFailed) {
            onClear()
          } else {
            onCancel()
          }
        }}
        className={`absolute top-1 right-1 rounded p-1 opacity-0 transition-all group-hover:opacity-100 ${
          isFailed
            ? "text-fg-4 hover:bg-bg-2 hover:text-fg"
            : "text-fg-4 hover:bg-gruvbox-red/20 hover:text-gruvbox-red"
        }`}
        title={isFailed ? "Dismiss" : "Cancel launch"}
      >
        <CloseIcon />
      </button>
    </div>
  )
}

/**
 * Health indicator
 */
function HealthIndicator({
  isHealthy,
  runner,
  backend,
  error,
}: {
  isHealthy: boolean
  runner: boolean
  backend: string | null
  error: string | null
}) {
  const getTitle = () => {
    if (!isHealthy) return `Backend offline${error ? `: ${error}` : ""}`
    if (!runner) return "Server online, runner unavailable"
    return `Server online, runner backend: ${backend}`
  }

  const getColor = () => {
    if (!isHealthy) return "bg-gruvbox-red"
    if (!runner) return "bg-gruvbox-yellow"
    return "bg-gruvbox-green"
  }

  const getText = () => {
    if (!isHealthy) return "Offline"
    if (!runner) return "No runner"
    return "Ready"
  }

  return (
    <span
      className={`flex items-center gap-1.5 text-xs ${
        !isHealthy
          ? "text-gruvbox-red"
          : !runner
            ? "text-gruvbox-yellow"
            : "text-fg-4"
      }`}
      title={getTitle()}
      role="status"
    >
      <span className={`h-2 w-2 rounded-full ${getColor()}`} />
      {getText()}
    </span>
  )
}

/**
 * Settings button
 */
function SettingsButton() {
  const { openSettings } = useSettingsPanel()

  return (
    <button
      onClick={openSettings}
      className="text-fg-4 hover:bg-bg-1 hover:text-fg flex w-full items-center gap-2 px-4 py-3 text-sm transition-colors"
    >
      <SettingsIcon />
      <span className="font-medium">Settings</span>
    </button>
  )
}

// Icons

function ContainerIcon() {
  return (
    <svg
      className="h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4"
      />
    </svg>
  )
}

function CloseIcon() {
  return (
    <svg
      className="h-3 w-3"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M6 18L18 6M6 6l12 12"
      />
    </svg>
  )
}

function SettingsIcon() {
  return (
    <svg
      className="h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z"
      />
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"
      />
    </svg>
  )
}

function HomeIcon() {
  return (
    <svg
      className="h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6"
      />
    </svg>
  )
}

function RocketIcon() {
  return (
    <svg
      className="h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M13 10V3L4 14h7v7l9-11h-7z"
      />
    </svg>
  )
}

function SpinnerIcon() {
  return (
    <svg
      className="text-gruvbox-yellow h-4 w-4 animate-spin"
      fill="none"
      viewBox="0 0 24 24"
    >
      <circle
        className="opacity-25"
        cx="12"
        cy="12"
        r="10"
        stroke="currentColor"
        strokeWidth="4"
      />
      <path
        className="opacity-75"
        fill="currentColor"
        d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
      />
    </svg>
  )
}

function ErrorIcon() {
  return (
    <svg
      className="text-gruvbox-red h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
      />
    </svg>
  )
}
