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
  const {
    containers,
    refreshContainers,
    getRecentContainers,
    attachContainer,
  } = useContainers()
  const { openNewPanel } = useNewPanel()
  const { readOnly } = useServerInfo()
  const { isHealthy, lastCheck, refresh } = useBackendHealth()
  // Both actions need the server; a static showcase has none to lose
  const offline = !STATIC_SITE && lastCheck !== null && !isHealthy

  // Refresh containers on mount
  useEffect(() => {
    refreshContainers()
  }, [refreshContainers])

  // The runs this browser opened last, else the newest runs there are
  const opened = getRecentContainers()
  const recentContainers = (
    opened.length > 0
      ? opened
      : [...containers].sort((a, b) =>
          (b.createdAt ?? "").localeCompare(a.createdAt ?? "")
        )
  ).slice(0, 5)

  return (
    <div className="bg-bg flex h-full w-full flex-col items-center overflow-auto">
      {/* Main content - centered vertically */}
      <div className="flex flex-1 flex-col items-center justify-center py-12">
        {/* Logo Section */}
        <div className="mb-10 flex flex-col items-center">
          {/* ASCII Art Logo */}
          <pre
            aria-label="SSEBench"
            className="text-gruvbox-aqua text-[7px] leading-tight select-none sm:text-xs md:text-sm lg:text-base"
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
            className="border-gruvbox-red/40 bg-gruvbox-red/10 text-gruvbox-red mb-6 flex items-center gap-4 rounded-lg border px-4 py-2 text-sm"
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
        <div className="flex flex-wrap justify-center gap-6 px-6">
          {/* Launch Card (Primary action) */}
          {!readOnly && (
            <ActionCard
              icon={<LaunchIcon />}
              title="Launch New Test"
              primary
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
          <div className="mt-12 w-full max-w-4xl px-4 md:px-8">
            <h3 className="text-fg-3 mb-3 text-sm font-medium">
              {opened.length > 0 ? "Recent" : "Latest runs"}
            </h3>
            <div className="border-border-subtle divide-border-subtle divide-y rounded-lg border">
              {recentContainers.map((container) => (
                <button
                  key={container.id}
                  onClick={() => attachContainer(container.id)}
                  className="hover:bg-bg-1 flex w-full items-center gap-3 px-4 py-3 text-left transition-colors md:gap-6"
                >
                  {/* Task ID */}
                  <span className="text-gruvbox-yellow w-32 flex-shrink-0 truncate font-mono text-sm font-medium md:w-[200px]">
                    {container.taskId}
                  </span>

                  {/* Kind, hint level, difficulty */}
                  <span className="text-fg-4 hidden w-[184px] flex-shrink-0 truncate font-mono text-xs lg:block">
                    {runSettings(container)
                      .map((setting) => setting.short)
                      .join(" · ")}
                  </span>

                  {/* Model and agent */}
                  <span className="text-fg min-w-0 flex-1 truncate text-sm">
                    {runActor(container).model && (
                      <>
                        {runActor(container).model}
                        <span className="text-fg-4"> · </span>
                      </>
                    )}
                    <span className="text-fg-3">{container.agent}</span>
                  </span>

                  {/* Grade, or state while it has none */}
                  <span
                    className={`w-[68px] flex-shrink-0 rounded px-2 py-1 text-center text-xs font-medium ${
                      OUTCOME_STYLE[runOutcome(container).tone].badge
                    }`}
                  >
                    {runOutcome(container).label}
                  </span>

                  {/* Time ago */}
                  <span className="text-fg-4 hidden min-w-[100px] flex-shrink-0 text-right text-xs sm:block">
                    {container.createdAt && shortTime(container.createdAt)}
                  </span>
                </button>
              ))}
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
  onClick,
}: {
  icon: React.ReactNode
  title: string
  /** A fact about what the action leads to, such as how many runs there are */
  detail?: string
  primary?: boolean
  disabled?: boolean
  onClick: () => void
}) {
  const accent = primary ? "text-gruvbox-orange" : "text-fg-3"
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className={`group bg-bg-hard/40 flex h-44 w-64 flex-col items-center justify-center gap-4 rounded-xl border p-6 transition-colors outline-none focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-40 ${
        primary
          ? "border-gruvbox-orange/40 hover:border-gruvbox-orange hover:bg-gruvbox-orange/5 focus-visible:ring-gruvbox-orange/60"
          : "border-border hover:border-fg-4 hover:bg-bg-1 focus-visible:ring-gruvbox-orange/60"
      }`}
    >
      <div className={accent}>{icon}</div>
      <div className="text-center">
        <h2 className="text-fg-0 text-lg font-semibold">{title}</h2>
        {/* The line is kept when empty, so cards side by side stay aligned */}
        <p className="text-fg-4 mt-1 h-5 text-sm">{detail}</p>
      </div>
    </button>
  )
}

// Icons (larger for action cards)
function AttachIcon() {
  return (
    <svg
      className="h-12 w-12"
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

function LaunchIcon() {
  return (
    <svg
      className="h-12 w-12"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={1.5}
        d="M13 10V3L4 14h7v7l9-11h-7z"
      />
    </svg>
  )
}
