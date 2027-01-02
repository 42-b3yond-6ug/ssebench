/**
 * Home Page - IDE-style landing page
 *
 * Simple two-card layout: "Attach to Container" and "Launch New Test"
 * Both cards open the unified "New" panel with appropriate default tab.
 */

import { useEffect } from "react"
import { useContainers } from "../context/useContainers"
import { useNewPanel } from "../context/usePanels"
import { useBackendHealth } from "../hooks/useBackendHealth"
import {
  OUTCOME_STYLE,
  runActor,
  runOutcome,
  runSettings,
} from "../lib/runStatus"
import { useServerInfo } from "../lib/serverInfo"
import { STATIC_SITE } from "../lib/staticSite"
import { shortTime } from "../lib/utils"

export function HomePage() {
  const { containers, refreshContainers, attachedContainers, attachContainer } =
    useContainers()
  const { openNewPanel } = useNewPanel()
  const { readOnly } = useServerInfo()
  const { isHealthy, lastCheck, refresh } = useBackendHealth()
  // Both actions need the server; a static showcase has none to lose
  const offline = !STATIC_SITE && lastCheck !== null && !isHealthy

  // Refresh containers on mount
  useEffect(() => {
    refreshContainers()
  }, [refreshContainers])

  // The newest runs, but not those the sidebar already lists
  const attachedIds = new Set(attachedContainers.map((c) => c.id))
  const recentContainers = containers
    .filter((c) => !attachedIds.has(c.id))
    .sort((a, b) => (b.createdAt ?? "").localeCompare(a.createdAt ?? ""))
    .slice(0, 5)

  return (
    <div className="bg-bg flex h-full w-full flex-col items-center overflow-auto bg-[radial-gradient(ellipse_80%_50%_at_50%_-10%,rgb(254_128_25/0.09),transparent_70%)]">
      {/* Main content - centered vertically */}
      <div className="flex w-full min-w-0 flex-1 flex-col items-center justify-center py-12">
        {/* Logo Section */}
        <div className="mb-8 flex flex-col items-center">
          {/* ASCII Art Logo */}
          <pre
            aria-label="SSEBench"
            className="from-gruvbox-yellow to-gruvbox-orange bg-gradient-to-b bg-clip-text text-[6px] leading-tight text-transparent drop-shadow-[0_0_28px_rgb(254_128_25/0.25)] select-none sm:text-[9px] md:text-[11px] lg:text-xs"
          >
            {`
███████╗███████╗███████╗██████╗ ███████╗███╗   ██╗ ██████╗██╗  ██╗
██╔════╝██╔════╝██╔════╝██╔══██╗██╔════╝████╗  ██║██╔════╝██║  ██║
███████╗███████╗█████╗  ██████╔╝█████╗  ██╔██╗ ██║██║     ███████║
╚════██║╚════██║██╔══╝  ██╔══██╗██╔══╝  ██║╚██╗██║██║     ██╔══██║
███████║███████║███████╗██████╔╝███████╗██║ ╚████║╚██████╗██║  ██║
╚══════╝╚══════╝╚══════╝╚═════╝ ╚══════╝╚═╝  ╚═══╝ ╚═════╝╚═╝  ╚═╝
            `.trim()}
          </pre>
        </div>

        {offline && (
          <div
            role="alert"
            className="border-gruvbox-red/40 bg-gruvbox-red/10 text-gruvbox-red-soft mb-6 flex items-center gap-4 rounded-lg border px-4 py-2 text-sm"
          >
            <span>
              Cannot reach the SSEBench server at {window.location.host}
            </span>
            <button
              onClick={refresh}
              className="border-gruvbox-red/40 hover:bg-gruvbox-red/20 rounded border px-2 py-0.5 text-xs font-medium"
            >
              Retry
            </button>
          </div>
        )}

        {/* Action Cards - Side by Side */}
        <div className="flex w-full flex-col justify-center gap-3 px-4 sm:w-auto sm:flex-row sm:gap-4 sm:px-6">
          {/* Launch Card (Primary action) */}
          {!readOnly && (
            <ActionCard
              icon={<LaunchIcon />}
              title="Launch New Test"
              primary
              shortcut="N"
              disabled={offline}
              onClick={() => openNewPanel("launch")}
            />
          )}

          {STATIC_SITE && (
            <p className="text-fg-3 text-sm">
              Choose a run in the sidebar to read its dialog, diff and grade.
            </p>
          )}

          {/* Attach Card (Secondary action); a static showcase attaches every run itself */}
          {!STATIC_SITE && (
            <ActionCard
              icon={<AttachIcon />}
              title={readOnly ? "Browse Runs" : "Attach to Container"}
              shortcut="A"
              detail={
                containers.length > 0
                  ? `${containers.length} run${containers.length === 1 ? "" : "s"}`
                  : undefined
              }
              disabled={offline}
              onClick={() => openNewPanel("attach")}
            />
          )}
        </div>

        {/* Recent Activity Section */}
        {recentContainers.length > 0 && (
          <div className="mt-10 w-full max-w-4xl min-w-0 px-4 md:px-8">
            <div className="mb-3 flex items-baseline justify-between">
              <h3 className="text-fg-3 text-sm font-medium">Latest runs</h3>
              {!STATIC_SITE && containers.length > recentContainers.length && (
                <button
                  onClick={() => openNewPanel("attach")}
                  className="text-fg-4 hover:text-gruvbox-orange text-xs font-medium"
                >
                  All runs ({containers.length}) →
                </button>
              )}
            </div>
            {/* One grid for every row, so the columns line up while the task
                column is only as wide as the longest task ID */}
            <div className="border-border divide-border-subtle bg-bg-1/60 surface-raised divide-y overflow-hidden rounded-xl border md:grid md:grid-cols-[fit-content(16rem)_auto_minmax(0,1fr)_auto_auto] md:gap-x-6">
              {recentContainers.map((container) => {
                const settings = runSettings(container)
                  .filter((setting) => !setting.isDefault)
                  .map((setting) => setting.short)
                  .join(" · ")
                const { model } = runActor(container)
                return (
                  <button
                    key={container.id}
                    onClick={() => attachContainer(container.id)}
                    className="hover:bg-bg-2/60 grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-0.5 px-4 py-3 text-left transition-colors md:col-span-full md:grid-cols-subgrid md:gap-x-6"
                  >
                    {/* Task ID */}
                    <span className="text-gruvbox-yellow min-w-0 truncate font-mono text-sm font-medium md:col-start-1 md:row-start-1">
                      {container.taskId}
                    </span>

                    {/* Kind, hint level, difficulty: a line of their own on a
                        phone, so they never squeeze the model name */}
                    {settings ? (
                      <span className="text-fg-4 col-span-full row-start-3 truncate text-xs md:col-span-1 md:col-start-2 md:row-start-1 md:max-w-40">
                        {settings}
                      </span>
                    ) : (
                      <span className="hidden md:col-start-2 md:row-start-1 md:block" />
                    )}

                    {/* Model and agent */}
                    <span className="text-fg col-start-1 row-start-2 flex min-w-0 text-sm md:col-start-3 md:row-start-1">
                      {model && (
                        <>
                          <span className="truncate">{model}</span>
                          <span className="text-fg-4 px-1">·</span>
                        </>
                      )}
                      <span className="text-fg-3 flex-shrink-0">
                        {container.agent}
                      </span>
                    </span>

                    {/* Grade, or state while it has none */}
                    <span
                      className={`col-start-2 row-start-1 w-[68px] rounded-full py-0.5 text-center text-xs font-medium md:col-start-4 ${
                        OUTCOME_STYLE[runOutcome(container).tone].badge
                      }`}
                      title={runOutcome(container).hint}
                    >
                      {runOutcome(container).label}
                    </span>

                    {/* Time ago */}
                    <span className="text-fg-4 col-start-2 row-start-2 text-right text-xs md:col-start-5 md:row-start-1 md:min-w-16">
                      {container.createdAt && shortTime(container.createdAt)}
                    </span>
                  </button>
                )
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

// Action Card Component
function ActionCard({
  icon,
  title,
  detail,
  primary = false,
  disabled = false,
  shortcut,
  onClick,
}: {
  icon: React.ReactNode
  title: string
  /** A fact about what the action leads to, such as how many runs there are */
  detail?: string
  primary?: boolean
  disabled?: boolean
  /** The key that does the same from anywhere */
  shortcut?: string
  onClick: () => void
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      aria-keyshortcuts={shortcut}
      className={`group surface-raised flex h-16 w-full items-center gap-3 rounded-2xl border px-4 text-left transition-[border-color,box-shadow,translate] outline-none hover:-translate-y-0.5 hover:shadow-lg focus-visible:ring-2 disabled:pointer-events-none disabled:opacity-40 sm:h-20 sm:w-72 ${
        primary
          ? "border-gruvbox-orange/35 bg-gruvbox-orange/[0.06] hover:border-gruvbox-orange/70 focus-visible:ring-gruvbox-orange/60"
          : "border-border bg-bg-1/70 hover:border-fg-4/40 focus-visible:ring-gruvbox-orange/60"
      }`}
    >
      <span
        className={`flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-xl ${
          primary
            ? "bg-gruvbox-orange text-bg-hard shadow-[0_6px_16px_-6px_rgb(254_128_25/0.6)]"
            : "bg-bg-2 text-fg-2"
        }`}
      >
        {icon}
      </span>
      <span className="min-w-0 flex-1">
        <span className="text-fg-0 block truncate text-[15px] font-semibold">
          {title}
        </span>
        {detail && (
          <span className="text-fg-4 block text-[13px]">{detail}</span>
        )}
      </span>
      {shortcut && (
        <kbd
          aria-hidden="true"
          className="text-fg-4 bg-bg-hard/60 ring-border-subtle hidden rounded px-1.5 font-sans text-[11px] ring-1 sm:inline"
        >
          {shortcut}
        </kbd>
      )}
    </button>
  )
}

// Icons (larger for action cards)
function AttachIcon() {
  return (
    <svg
      className="h-5 w-5"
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

function LaunchIcon() {
  return (
    <svg
      className="h-5 w-5"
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
