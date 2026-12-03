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

  // Keyboard shortcuts: N launches, A attaches, J and K step through the
  // runs in the order the list shows them. Not while typing, nor under a
  // dialog, which has keys of its own.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return
      const target = e.target as HTMLElement | null
      if (
        target?.closest("input, textarea, select, [contenteditable=true]") ||
        document.querySelector('[aria-modal="true"]')
      ) {
        return
      }
      const key = e.key.toLowerCase()
      if (key === "n" && !readOnly && !offline) {
        e.preventDefault()
        openNewPanel("launch")
      } else if (key === "a" && !STATIC_SITE && !offline) {
        e.preventDefault()
        openNewPanel("attach")
      } else if (key === "j" || key === "k") {
        const order = groupByTask(attachedContainers).flatMap(
          ([, runs]) => runs
        )
        if (order.length === 0) return
        const at = order.findIndex((c) => c.id === activeContainerId)
        const next =
          at < 0
            ? 0
            : (at + (key === "j" ? 1 : -1) + order.length) % order.length
        e.preventDefault()
        setActiveContainer(order[next].id)
      }
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [
    readOnly,
    offline,
    openNewPanel,
    attachedContainers,
    activeContainerId,
    setActiveContainer,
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

        {/* Brand and server state */}
        <div className="flex h-14 flex-shrink-0 items-center gap-2.5 px-4">
          <LogoMark />
          <h1 className="text-gruvbox-orange text-[15px] font-semibold tracking-tight">
            SSEBench
          </h1>
          <span className="ml-auto">
            <HealthIndicator
              isHealthy={isHealthy}
              runner={runner}
              backend={backend}
              error={error}
            />
          </span>
        </div>
        {terminalHint && (
          <p className="text-gruvbox-yellow px-4 pb-2 text-xs">
            {terminalHint}
          </p>
        )}

        {/* The two ways in: launch a run, or open one */}
        <div className="flex flex-col gap-1.5 px-3 pb-3">
          {!readOnly && (
            <button
              onClick={() => openNewPanel("launch")}
              disabled={offline}
              aria-keyshortcuts="N"
              title={
                offline ? "The server cannot be reached" : "Launch New Test (N)"
              }
              // Quiet: the home page's card is the solid call to action, and
              // beside a run nothing should outshine the run's grade
              className="bg-bg-1 text-fg-1 ring-gruvbox-orange/35 hover:bg-gruvbox-orange/10 [&_svg]:text-gruvbox-orange flex h-9 w-full items-center gap-2 rounded-lg px-3 text-sm font-semibold ring-1 transition-colors active:scale-[0.98] disabled:pointer-events-none disabled:opacity-40"
            >
              <RocketIcon />
              <span>Launch New Test</span>
              <kbd
                aria-hidden="true"
                className="text-fg-4 bg-bg-hard/60 ml-auto hidden rounded px-1.5 font-sans text-[11px] font-medium md:inline"
              >
                N
              </kbd>
            </button>
          )}
          {!STATIC_SITE && (
            <button
              onClick={() => openNewPanel("attach")}
              disabled={offline}
              aria-keyshortcuts="A"
              title={
                offline
                  ? "The server cannot be reached"
                  : `${readOnly ? "Browse Runs" : "Attach to Container"} (A)`
              }
              className="bg-bg-1 text-fg-2 hover:bg-bg-2 hover:text-fg-0 ring-border-subtle flex h-9 w-full items-center gap-2 rounded-lg px-3 text-sm font-medium ring-1 transition-colors active:scale-[0.98] disabled:pointer-events-none disabled:opacity-40"
            >
              <ContainerIcon />
              <span>{readOnly ? "Browse Runs" : "Attach to Container"}</span>
              <kbd
                aria-hidden="true"
                className="text-fg-4 bg-bg-hard/60 ml-auto hidden rounded px-1.5 font-sans text-[11px] font-medium md:inline"
              >
                A
              </kbd>
            </button>
          )}
        </div>

        {/* Container list */}
        <div className="border-border-subtle flex-1 overflow-y-auto border-t pt-1">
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
            <div className="py-1">
              {groupByTask(attachedContainers).map(([taskId, runs]) => (
                <div key={taskId} className="mb-2">
                  <div
                    className="text-gruvbox-yellow/90 flex items-center gap-2 truncate px-4 pt-2 pb-1 font-mono text-[11px]"
                    title={taskId}
                  >
                    <span className="truncate">{taskId}</span>
                    {runs.length > 1 && (
                      <span className="text-fg-4 font-sans tabular-nums">
                        {runs.length}
                      </span>
                    )}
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

        {/* Home and settings */}
        <div className="border-border-subtle flex gap-1 border-t p-2">
          <button
            onClick={showHome}
            aria-current={currentView === "home" ? "page" : undefined}
            className={`flex h-8 flex-1 items-center gap-2 rounded-md px-2.5 text-sm font-medium transition-colors ${
              currentView === "home"
                ? "bg-bg-2 text-fg-0"
                : "text-fg-4 hover:bg-bg-1 hover:text-fg-1"
            }`}
          >
            <HomeIcon />
            <span>Home</span>
          </button>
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
      className={`group focus-visible:ring-gruvbox-orange/60 relative mx-2 my-px cursor-pointer rounded-lg transition-colors outline-none focus-visible:ring-2 ${
        isActive ? "bg-bg-2 ring-border ring-1" : "hover:bg-bg-1"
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
        `Run ${container.runId}  (J / K: next, previous run)`,
        container.createdAt && new Date(container.createdAt).toLocaleString(),
        ...settings.map((setting) => setting.long),
      ]
        .filter(Boolean)
        .join("\n")}
    >
      {/* The outcome as a bar at the card's edge */}
      <span
        aria-hidden="true"
        className={`absolute top-2 bottom-2 left-0 w-[3px] rounded-full ${style.dot} ${
          isActive ? "opacity-100" : "opacity-70"
        }`}
      />
      <div className="py-2 pr-2 pl-3.5">
        <div className="flex items-center justify-between gap-2">
          <span
            className={`min-w-0 truncate text-[13px] font-medium ${isActive ? "text-fg-0" : "text-fg-1"}`}
          >
            {model ?? agent}
          </span>
          <span
            className={`flex-shrink-0 rounded-full px-2 py-0.5 text-[11px] leading-none font-medium transition-opacity ${style.badge} ${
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
          <div
            className={`mt-0.5 truncate text-xs ${isActive ? "text-fg-3" : "text-fg-4"}`}
          >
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
          className="text-fg-4 hover:bg-gruvbox-red/20 hover:text-gruvbox-red focus-visible:ring-gruvbox-orange/60 absolute top-1.5 right-1.5 rounded-md p-1 opacity-0 transition-opacity outline-none group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:ring-2"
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
      className="text-fg-4 hover:bg-bg-1 hover:text-fg-1 flex h-8 flex-1 items-center gap-2 rounded-md px-2.5 text-sm font-medium transition-colors"
    >
      <SettingsIcon />
      <span>Settings</span>
    </button>
  )
}

/** The brand's mark: a shield, for a security benchmark */
function LogoMark() {
  return (
    <span className="from-gruvbox-orange to-gruvbox-orange-dim flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br shadow-[0_1px_0_rgb(255_255_255/0.3)_inset,0_4px_12px_-4px_rgb(254_128_25/0.6)]">
      <svg
        className="text-bg-hard h-4 w-4"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={2.4}
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M12 3l7 3v5c0 4.5-3 8.2-7 10-4-1.8-7-5.5-7-10V6l7-3z" />
        <path d="M9 12l2 2 4-4" />
      </svg>
    </span>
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
