/**
 * Attach Content - Container selector for New panel
 *
 * Shows filterable list of containers with tab-based filtering by status.
 */

import { useNarrow } from "../../hooks/useNarrow"
import { useState, useMemo, useCallback } from "react"
import { useContainers } from "../../context/useContainers"
import type { DockerContainer } from "../../types/container"
import { removeContainer } from "../../lib/api"
import { useServerInfo } from "../../lib/serverInfo"
import {
  groupByTask,
  OUTCOME_STYLE,
  runActor,
  runOutcome,
  runSettings,
} from "../../lib/runStatus"
import { shortTime } from "../../lib/utils"

interface AttachContentProps {
  onAttach: (id: string) => void
  onAttachAll: (ids: string[]) => void
}

type FilterTab = "running" | "exited" | "all" | "recent"

/** Whether the search finds the run; an empty one finds every run */
function matches(run: DockerContainer, search: string): boolean {
  if (!search) return true
  const searchLower = search.toLowerCase()
  return [
    run.runId,
    run.name,
    run.taskId,
    run.model,
    run.agent,
    run.image,
    run.taskKind ?? "",
  ].some((text) => text.toLowerCase().includes(searchLower))
}

export function AttachContent({ onAttach, onAttachAll }: AttachContentProps) {
  const {
    containers,
    isLoading,
    error,
    refreshContainers,
    isAttached,
    getRecentContainers,
  } = useContainers()

  const { readOnly } = useServerInfo()

  // A read-only server has runs to browse, not to watch; nor does one that
  // runs nothing right now. Null until the user picks a tab.
  // The full hint fits a desktop field; a phone gets the short one
  const narrow = useNarrow()
  const [requestedTab, setActiveTab] = useState<FilterTab | null>(
    readOnly ? "all" : null
  )
  const activeTab: FilterTab =
    requestedTab ??
    (containers.some((c) => c.status === "running") ? "running" : "all")
  const [search, setSearch] = useState("")
  const [pickedId, setSelectedId] = useState<string | null>(null)
  const [removeError, setRemoveError] = useState<string | null>(null)

  // Get containers based on active tab
  const tabContainers = useMemo(() => {
    if (activeTab === "recent") {
      return getRecentContainers()
    }

    if (activeTab === "running") {
      return containers.filter((c) => c.status === "running")
    }

    if (activeTab === "exited") {
      return containers.filter((c) => c.status === "exited")
    }

    return containers // "all"
  }, [activeTab, containers, getRecentContainers])

  // Filter by search, then group the runs of each task together
  const filteredContainers = useMemo(
    () =>
      groupByTask(tabContainers.filter((c) => matches(c, search))).flatMap(
        ([, runs]) => runs
      ),
    [tabContainers, search]
  )

  // What the search would find under All, for a tab that has no match
  const matchesInAll = useMemo(
    () => containers.filter((c) => matches(c, search)).length,
    [containers, search]
  )

  // Count containers by status
  const counts = useMemo(() => {
    return {
      running: containers.filter((c) => c.status === "running").length,
      exited: containers.filter((c) => c.status === "exited").length,
      all: containers.length,
      recent: getRecentContainers().length,
    }
  }, [containers, getRecentContainers])

  // A run the tab or the search hides is no longer selected: the buttons act
  // only on what the list shows
  const selectedId = filteredContainers.some((c) => c.id === pickedId)
    ? pickedId
    : null

  // Attach all acts on what the tab and the search show
  const unattachedIds = useMemo(
    () => filteredContainers.filter((c) => !isAttached(c.id)).map((c) => c.id),
    [filteredContainers, isAttached]
  )

  const selected = containers.find((c) => c.id === selectedId)
  // Only a container that has stopped is offered for removal here
  const canRemove =
    !readOnly &&
    selected?.source === "container" &&
    selected.status === "exited" &&
    !isAttached(selected.id)

  const handleRemove = useCallback(async () => {
    if (!selectedId) return
    setRemoveError(null)
    try {
      await removeContainer(selectedId)
      setSelectedId(null)
      await refreshContainers()
    } catch (err) {
      setRemoveError(
        err instanceof Error ? err.message : "Failed to remove the container"
      )
    }
  }, [selectedId, refreshContainers])

  const handleAttach = useCallback(() => {
    if (selectedId) {
      onAttach(selectedId)
    }
  }, [selectedId, onAttach])

  const handleAttachAll = useCallback(() => {
    onAttachAll(unattachedIds)
  }, [unattachedIds, onAttachAll])

  const handleRowClick = useCallback((container: DockerContainer) => {
    setSelectedId(container.id)
  }, [])

  const handleRowDoubleClick = useCallback(
    (container: DockerContainer) => {
      onAttach(container.id)
    },
    [onAttach]
  )

  return (
    <div className="flex h-full flex-col">
      {/* Header - Search and Refresh */}
      <div className="border-border-subtle flex items-center gap-3 border-b px-4 py-3">
        <div className="relative flex-1">
          <svg
            className="text-fg-4 absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
            />
          </svg>
          <input
            type="text"
            data-autofocus
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              // Down from the filter goes to the first run it left
              if (e.key === "ArrowDown") {
                const first =
                  document.querySelector<HTMLElement>("[data-run-row]")
                if (first) {
                  e.preventDefault()
                  first.focus()
                  first.click()
                }
              }
            }}
            placeholder={
              narrow ? "Filter runs" : "Filter by task, model, agent or run ID"
            }
            aria-label="Filter runs by task, model, agent or run ID"
            title="Filter by task, model, agent or run ID"
            className="bg-bg-hard text-fg placeholder:text-fg-4 focus:ring-gruvbox-orange w-full rounded-lg py-2 pr-10 pl-10 text-sm focus:ring-1 focus:outline-none"
          />
          {search && (
            <button
              onClick={() => setSearch("")}
              className="text-fg-4 hover:text-fg absolute top-1/2 right-3 -translate-y-1/2"
            >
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
                  d="M6 18L18 6M6 6l12 12"
                />
              </svg>
            </button>
          )}
        </div>
        <button
          onClick={refreshContainers}
          disabled={isLoading}
          className="text-fg-4 hover:text-fg text-sm transition-colors disabled:opacity-50"
        >
          {isLoading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      {/* Status Tabs */}
      <div className="border-border-subtle flex border-b">
        {(["running", "exited", "all", "recent"] as const).map((tab) => (
          <button
            key={tab}
            onClick={() => setActiveTab(tab)}
            title={tab === "recent" ? "Previously attached runs" : undefined}
            className={`flex-1 border-b-2 px-2 py-2 text-sm font-medium whitespace-nowrap transition-colors md:px-4 ${
              activeTab === tab
                ? "text-gruvbox-orange border-gruvbox-orange"
                : counts[tab] === 0
                  ? "text-fg-4/70 hover:text-fg-3 border-transparent"
                  : "text-fg-4 hover:text-fg border-transparent"
            }`}
          >
            {tab.charAt(0).toUpperCase() + tab.slice(1)}{" "}
            <span className="text-xs opacity-80">({counts[tab]})</span>
          </button>
        ))}
      </div>

      {/* Container List */}
      <div className="bg-bg-hard flex-1 overflow-y-auto">
        {isLoading && (
          <div className="text-fg-4 flex items-center justify-center py-12">
            <svg
              className="mr-2 h-5 w-5 animate-spin"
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
            Loading containers...
          </div>
        )}

        {error && (
          <div className="p-4">
            <div className="rounded-md bg-red-900/20 p-4 text-red-400">
              <p className="font-medium">Failed to load containers</p>
              <p className="mt-1 text-sm opacity-80">{error}</p>
            </div>
          </div>
        )}

        {!isLoading && !error && tabContainers.length === 0 && (
          <div className="text-fg-4 py-12 text-center">
            <div className="mb-4 text-4xl opacity-20">
              <ContainerIcon />
            </div>
            <p>
              {activeTab === "recent"
                ? "No previously attached runs"
                : "No containers found"}
            </p>
            {activeTab !== "all" && counts.all > 0 && (
              <button
                onClick={() => setActiveTab("all")}
                className="mt-2 text-sm underline hover:no-underline"
              >
                Show all runs
              </button>
            )}
          </div>
        )}

        {!isLoading &&
          !error &&
          tabContainers.length > 0 &&
          filteredContainers.length === 0 && (
            <div className="text-fg-4 py-12 text-center">
              <p>
                {matchesInAll > 0
                  ? `No ${activeTab} runs match "${search}"`
                  : `No containers match "${search}"`}
              </p>
              {matchesInAll > 0 && (
                <button
                  onClick={() => setActiveTab("all")}
                  className="mt-2 mr-4 text-sm underline hover:no-underline"
                >
                  Show {matchesInAll} in all runs
                </button>
              )}
              <button
                onClick={() => setSearch("")}
                className="mt-2 text-sm underline hover:no-underline"
              >
                Clear search
              </button>
            </div>
          )}

        {!isLoading && !error && filteredContainers.length > 0 && (
          <div
            onKeyDown={(e) => {
              // Arrow keys move through the runs; Enter on a run opens it
              const rows = [
                ...e.currentTarget.querySelectorAll<HTMLElement>(
                  "[data-run-row]"
                ),
              ]
              const at = rows.indexOf(document.activeElement as HTMLElement)
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault()
                const next =
                  at < 0
                    ? 0
                    : Math.min(
                        rows.length - 1,
                        Math.max(0, at + (e.key === "ArrowDown" ? 1 : -1))
                      )
                rows[next]?.focus()
                rows[next]?.click()
              } else if (e.key === "Enter" && at >= 0) {
                e.preventDefault()
                onAttach(rows[at].dataset.runRow!)
              }
            }}
          >
            {/* The runs of a task under one header, as in the sidebar */}
            {filteredContainers.map((container, index) => (
              <div key={container.id}>
                {filteredContainers[index - 1]?.taskId !== container.taskId && (
                  <div className="bg-bg-1 border-border-subtle text-gruvbox-yellow sticky top-0 z-10 border-b px-4 py-1.5 font-mono text-xs">
                    <HighlightMatch text={container.taskId} search={search} />
                  </div>
                )}
                <ContainerRow
                  container={container}
                  isAttached={isAttached(container.id)}
                  isSelected={selectedId === container.id}
                  onClick={handleRowClick}
                  onDoubleClick={handleRowDoubleClick}
                  searchTerm={search}
                />
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Footer - Selection info and action button */}
      <div className="border-border-subtle bg-bg-1 border-t px-4 py-3">
        <div className="flex items-center justify-between">
          <div className="text-fg-4 text-sm">
            {selectedId ? (
              <span className="text-fg">
                Selected:{" "}
                <span className="text-gruvbox-yellow font-mono">
                  {containers.find((c) => c.id === selectedId)?.taskId ||
                    selectedId}
                </span>
              </span>
            ) : (
              <span className="hidden md:inline">Select a run to attach</span>
            )}
          </div>
          <div className="flex items-center gap-3">
            {removeError && (
              <span className="text-gruvbox-red text-xs">{removeError}</span>
            )}
            {canRemove && (
              <button
                onClick={handleRemove}
                className="border-gruvbox-red text-gruvbox-red hover:bg-gruvbox-red/10 rounded-lg border px-4 py-2 text-sm font-medium transition-colors"
              >
                Remove
              </button>
            )}
            <button
              onClick={handleAttachAll}
              disabled={unattachedIds.length === 0}
              className={`rounded-lg border px-4 py-2 text-sm font-medium whitespace-nowrap transition-colors ${
                unattachedIds.length > 0
                  ? "border-border text-fg-3 hover:text-fg-0 hover:bg-bg-2"
                  : "border-border-subtle text-fg-4 cursor-not-allowed"
              }`}
            >
              Attach all
              {unattachedIds.length > 0 && ` (${unattachedIds.length})`}
            </button>
            <button
              onClick={handleAttach}
              disabled={!selectedId}
              className={`rounded-lg px-6 py-2 text-sm font-medium transition-colors ${
                selectedId
                  ? "bg-gruvbox-orange text-bg-hard hover:bg-gruvbox-orange/90"
                  : "bg-bg-2 text-fg-4 cursor-not-allowed"
              }`}
            >
              Attach
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

// Container row component
function ContainerRow({
  container,
  isAttached,
  isSelected,
  onClick,
  onDoubleClick,
  searchTerm,
}: {
  container: DockerContainer
  isAttached: boolean
  isSelected: boolean
  onClick: (container: DockerContainer) => void
  onDoubleClick: (container: DockerContainer) => void
  searchTerm: string
}) {
  const outcome = runOutcome(container)
  const { model, agent } = runActor(container)

  return (
    <button
      onClick={() => onClick(container)}
      onDoubleClick={() => onDoubleClick(container)}
      aria-pressed={isSelected}
      data-run-row={container.id}
      className={`focus-visible:ring-gruvbox-orange/60 border-border-subtle grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-0.5 border-b px-4 py-2.5 text-left transition-colors outline-none focus-visible:ring-2 focus-visible:ring-inset md:flex md:gap-4 ${
        isSelected
          ? "bg-gruvbox-orange/15 hover:bg-gruvbox-orange/20"
          : "hover:bg-bg-1"
      }`}
    >
      {/* Kind, hint level, difficulty */}
      <span
        className="text-fg-3 col-start-1 row-start-2 truncate text-xs md:w-[176px] md:flex-shrink-0"
        title={runSettings(container)
          .map((setting) => setting.long)
          .join("\n")}
      >
        {/* Every setting, for comparing runs; the default difficulty recedes */}
        {runSettings(container).map((setting, i) => (
          <span
            key={setting.short}
            className={setting.isDefault ? "text-fg-4" : "text-fg-2"}
          >
            {i > 0 && " · "}
            {setting.short}
          </span>
        ))}
      </span>

      {/* Model and agent */}
      <span className="col-start-1 row-start-1 flex min-w-0 flex-1 items-baseline text-sm">
        {model && (
          <>
            <span className="text-fg truncate">
              <HighlightMatch text={model} search={searchTerm} />
            </span>
            <span className="text-fg-4 px-1">·</span>
          </>
        )}
        <span className={`flex-shrink-0 ${model ? "text-fg-3" : "text-fg"}`}>
          <HighlightMatch text={agent} search={searchTerm} />
        </span>
        {isAttached && (
          <span
            className="bg-bg-2 text-fg-3 ml-2 flex-shrink-0 rounded-full px-2 text-[11px]"
            title="Open in the sidebar"
          >
            attached
          </span>
        )}
      </span>

      {/* When it started */}
      <span
        className="text-fg-4 col-start-2 row-start-2 text-right text-xs tabular-nums md:w-[112px] md:flex-shrink-0"
        title={
          container.createdAt
            ? `${new Date(container.createdAt).toLocaleString()}\nRun ${container.runId}`
            : `Run ${container.runId}`
        }
      >
        {container.createdAt && shortTime(container.createdAt)}
      </span>

      {/* Grade, or state while it has none */}
      <span
        className={`col-start-2 row-start-1 w-[68px] flex-shrink-0 rounded-full py-0.5 text-center text-xs font-medium ${OUTCOME_STYLE[outcome.tone].badge}`}
        title={outcome.hint}
      >
        {outcome.label}
      </span>
    </button>
  )
}

// Highlight matching search text
function HighlightMatch({ text, search }: { text: string; search: string }) {
  if (!search) return <>{text}</>

  const lowerText = text.toLowerCase()
  const lowerSearch = search.toLowerCase()
  const index = lowerText.indexOf(lowerSearch)

  if (index === -1) return <>{text}</>

  return (
    <>
      {text.slice(0, index)}
      <span className="bg-gruvbox-yellow/30 text-gruvbox-yellow">
        {text.slice(index, index + search.length)}
      </span>
      {text.slice(index + search.length)}
    </>
  )
}

function ContainerIcon() {
  return (
    <svg
      className="mx-auto h-8 w-8"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={1.5}
        d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4"
      />
    </svg>
  )
}
