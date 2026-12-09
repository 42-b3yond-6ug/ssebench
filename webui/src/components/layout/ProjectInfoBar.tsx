/**
 * Project Info Bar - Top bar showing key project information
 *
 * Displays:
 * - Language icon + Task ID
 * - Source code folder location
 * - Model name
 * - Agent name
 * - "More Details" button
 * - SDK version (right side)
 */

import { useState } from "react"
import { useSDKDataContext } from "../../context/useSDKDataContext"
import { useContainers } from "../../context/useContainers"
import { useDock } from "../dock/useDock"
import { useNarrow } from "../../hooks/useNarrow"
import { ProjectInfoModal } from "../modals/ProjectInfoModal"
import { VendorIcon } from "../icons/VendorIcon"
import { getVendorFromName } from "../../lib/modelUtils"
import { languageName } from "../../lib/languages"
import { OUTCOME_STYLE, runActor, runSettings } from "../../lib/runStatus"
import { EVALUATION_CARD_ID, verdictOf } from "../../lib/grades"
import type { GradeStatus } from "../../types/container"

const VERDICT_LABEL: Record<GradeStatus, string> = {
  passed: "Passed",
  failed: "Failed",
  error: "Error",
}
import {
  type SimpleIcon,
  siC,
  siCplusplus,
  siDotnet,
  siGnubash,
  siGo,
  siJavascript,
  siKotlin,
  siOpenjdk,
  siPhp,
  siPython,
  siRuby,
  siRust,
  siScala,
  siSwift,
  siTypescript,
} from "simple-icons"

export function ProjectInfoBar() {
  const { project, sdkVersion, isInitializing, evaluationResult } =
    useSDKDataContext()
  const { activeContainer } = useContainers()
  const { isDockVisible, toggleDock } = useDock()
  const verdict = verdictOf(evaluationResult)
  const narrow = useNarrow()
  const actor = activeContainer ? runActor(activeContainer) : null

  // The grade card is the last thing in the dialog panel
  const showGrade = () => {
    if (!isDockVisible("left")) toggleDock("left")
    requestAnimationFrame(() =>
      document
        .getElementById(EVALUATION_CARD_ID)
        ?.scrollIntoView({ behavior: "smooth", block: "start" })
    )
  }
  const [isModalOpen, setIsModalOpen] = useState(false)

  // Show loading state while initializing
  if (isInitializing) {
    return (
      <div className="border-border-subtle bg-bg-1 flex h-10 items-center gap-3 border-b px-4">
        <div className="bg-bg-2 h-4 w-32 animate-pulse rounded" />
        <div className="bg-border-subtle h-4 w-px" />
        <div className="bg-bg-2 h-4 w-40 animate-pulse rounded" />
        <div className="bg-border-subtle h-4 w-px" />
        <div className="bg-bg-2 h-4 w-24 animate-pulse rounded" />
        <div className="bg-border-subtle h-4 w-px" />
        <div className="bg-bg-2 h-4 w-28 animate-pulse rounded" />
        <div className="flex-1" />
        <div className="bg-bg-2 h-4 w-24 animate-pulse rounded" />
      </div>
    )
  }

  if (!project) {
    return null
  }

  // The daemon gives the agent an opaque ID below hint level 5; the label has the real one.
  const taskId = activeContainer?.taskId || project.id
  const verdictButton = verdict && (
    <button
      onClick={showGrade}
      title="Show the evaluation result"
      className={`flex h-7 flex-shrink-0 items-center gap-2 rounded-full px-3 text-xs font-semibold whitespace-nowrap transition-[filter] hover:brightness-125 ${OUTCOME_STYLE[verdict.status].badge}`}
    >
      <span
        aria-hidden="true"
        className={`h-1.5 w-1.5 rounded-full ${OUTCOME_STYLE[verdict.status].dot}`}
      />
      {VERDICT_LABEL[verdict.status]}
      {verdict.detail && (
        <span className="font-normal opacity-80">{verdict.detail}</span>
      )}
    </button>
  )
  const separator = (
    <div className="bg-border-subtle hidden h-4 w-px flex-shrink-0 md:block" />
  )

  return (
    <>
      <div className="border-border-subtle bg-bg-hard flex h-12 items-center gap-3 overflow-hidden border-b px-4 text-sm whitespace-nowrap">
        <div className="flex min-w-0 flex-1 items-center gap-3 overflow-hidden">
          {/* Language Icon + Task ID */}
          <div className="flex min-w-0 items-center gap-2">
            <div
              title={languageName(project.language)}
              className="flex-shrink-0"
            >
              <LanguageIcon language={project.language} />
            </div>
            <span
              className="text-gruvbox-yellow truncate font-mono text-[13px] font-semibold"
              title={taskId}
            >
              {taskId}
            </span>
          </div>

          {/* On a narrow screen the verdict follows the task, before anything is cut */}
          <div className="md:hidden">{verdictButton}</div>

          {separator}

          {/* Source code folder */}
          <div className="hidden min-w-0 items-center gap-2 lg:flex">
            <FolderIcon />
            <span
              className="text-fg-3 truncate font-mono text-xs"
              title={project.source}
            >
              {project.source}
            </span>
          </div>

          {activeContainer && actor && (
            <>
              {/* Model name; a run without one, such as the reference agent's, has none to show */}
              {actor.model && (
                <div className="hidden min-w-0 items-center gap-2 md:flex">
                  <VendorIcon
                    vendor={getVendorFromName(actor.model)}
                    size="sm"
                  />
                  <span
                    className="text-fg-3 truncate font-mono text-xs"
                    title={activeContainer.model}
                  >
                    {actor.model}
                  </span>
                </div>
              )}

              {actor.model && (
                <span
                  className="text-fg-4 -mx-1.5 hidden md:inline"
                  aria-hidden="true"
                >
                  ·
                </span>
              )}
              {/* Agent name */}
              <div className="hidden min-w-0 items-center gap-2 md:flex">
                {/* The vendor's logo is the model's; on a model-less run it marks the agent */}
                {!actor.model && (
                  <VendorIcon
                    vendor={getVendorFromName(activeContainer.agent)}
                    size="sm"
                  />
                )}
                <span
                  className="text-fg-3 truncate font-mono text-xs"
                  title={activeContainer.agent}
                >
                  {activeContainer.agent}
                </span>
              </div>

              {/* Task kind, hint level, difficulty */}
              {runSettings(activeContainer).length > 0 && (
                <div className="hidden flex-shrink-0 items-center gap-1.5 md:flex">
                  {runSettings(activeContainer).map((setting) => (
                    <span
                      key={setting.short}
                      title={setting.long}
                      className="bg-bg-1 text-fg-3 ring-border-subtle rounded-full px-2 py-0.5 text-[11px] font-medium ring-1"
                    >
                      {setting.short}
                    </span>
                  ))}
                </div>
              )}
            </>
          )}

          {/* More Details button */}
          <button
            onClick={() => setIsModalOpen(true)}
            className="text-fg-4 hover:bg-bg-2 hover:text-gruvbox-orange flex flex-shrink-0 items-center gap-1.5 rounded p-1 text-xs transition-colors xl:px-2"
            title="The task's description, crash reports and PoC files"
          >
            <InfoIcon />
            <span className="sr-only xl:not-sr-only">More Details</span>
          </button>
        </div>

        {/* The grade, which opens the full card */}
        <div className="hidden flex-shrink-0 md:block">{verdictButton}</div>

        {/* Layout toggle buttons; a narrow screen picks its one area on a row below */}
        {!narrow && (
          <div className="flex-shrink-0">
            <LayoutToggles />
          </div>
        )}

        {/* SDK Version, once the run's daemon has answered */}
        {sdkVersion && (
          <span
            className="text-fg-4 hidden flex-shrink-0 font-mono text-xs xl:inline"
            title="SSEBench SDK"
          >
            SDK v{sdkVersion}
          </span>
        )}
      </div>
      {narrow && <NarrowAreaSwitch />}

      {/* Modal */}
      <ProjectInfoModal
        taskId={taskId}
        project={project}
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
      />
    </>
  )
}

// Folder icon
function FolderIcon() {
  return (
    <svg
      className="text-fg-4 h-3.5 w-3.5"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"
      />
    </svg>
  )
}

// Info icon
function InfoIcon() {
  return (
    <svg
      className="h-3.5 w-3.5"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
      />
    </svg>
  )
}

/** Dialog or the center area, for a screen that shows only one of them */
function NarrowAreaSwitch() {
  const { isDockVisible, toggleDock, activePanels, setActivePanel } = useDock()
  const dialog = isDockVisible("left")
  const centerPanel = activePanels.center
  // The center area's own tabs are hidden on a narrow screen; this picks them
  const show = (area: "dialog" | "changes" | "files") => {
    if (dialog !== (area === "dialog")) toggleDock("left")
    if (area === "dialog") return
    if (!isDockVisible("center")) toggleDock("center")
    setActivePanel("center", area)
  }
  return (
    <div
      role="group"
      aria-label="Area"
      className="border-border-subtle bg-bg-hard flex border-b px-3 pb-2"
    >
      {(
        [
          { area: "dialog", label: "Dialog", active: dialog },
          {
            area: "changes",
            label: "Changes",
            active: !dialog && centerPanel !== "files",
          },
          {
            area: "files",
            label: "Files",
            active: !dialog && centerPanel === "files",
          },
        ] as const
      ).map((item) => (
        <button
          key={item.area}
          onClick={() => show(item.area)}
          aria-pressed={item.active}
          className={`border-border-subtle flex-1 border py-1 text-sm font-medium first:rounded-l-md last:rounded-r-md ${
            item.active
              ? "bg-gruvbox-orange text-bg-hard border-gruvbox-orange"
              : "text-fg-3"
          }`}
        >
          {item.label}
        </button>
      ))}
    </div>
  )
}

// =============================================================================
// Layout toggle buttons — mini diagrams showing dock visibility
// =============================================================================

function LayoutToggles() {
  const { isDockVisible, toggleDock } = useDock()

  const leftVisible = isDockVisible("left")
  const centerVisible = isDockVisible("center")
  const bottomVisible = isDockVisible("bottom")

  return (
    <div className="flex items-center gap-1">
      {/* Toggle left dock (agent dialog) */}
      <LayoutButton
        title="Toggle left panel"
        active={leftVisible}
        onClick={() => toggleDock("left")}
      >
        <LeftPanelIcon active={leftVisible} />
      </LayoutButton>

      {/* Toggle center dock (main views) */}
      <LayoutButton
        title="Toggle center panel"
        active={centerVisible}
        onClick={() => toggleDock("center")}
      >
        <CenterPanelIcon active={centerVisible} />
      </LayoutButton>

      {/* Toggle bottom dock (terminal/logs) */}
      <LayoutButton
        title="Toggle bottom panel"
        active={bottomVisible}
        onClick={() => toggleDock("bottom")}
      >
        <BottomPanelIcon active={bottomVisible} />
      </LayoutButton>
    </div>
  )
}

function LayoutButton({
  title,
  active,
  onClick,
  children,
}: {
  title: string
  active: boolean
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      className={`rounded p-1 transition-colors ${
        active
          ? "text-fg-3 hover:bg-bg-2 hover:text-fg"
          : "text-fg-4/50 hover:bg-bg-2 hover:text-fg-4"
      }`}
    >
      {children}
    </button>
  )
}

/**
 * Mini layout icons (16x14 viewBox).
 * Each shows a 3-region layout (left | center | bottom)
 * with the target region highlighted.
 */

function LeftPanelIcon({ active }: { active: boolean }) {
  const fill = active ? "currentColor" : "none"
  return (
    <svg
      width="16"
      height="14"
      viewBox="0 0 16 14"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
    >
      {/* outer frame */}
      <rect
        x="0.5"
        y="0.5"
        width="15"
        height="13"
        rx="1.5"
        stroke="currentColor"
        strokeWidth="1"
      />
      {/* left panel */}
      <rect
        x="1"
        y="1"
        width="5"
        height="12"
        rx="0.5"
        fill={fill}
        stroke="currentColor"
        strokeWidth="0.5"
        opacity={active ? 1 : 0.4}
      />
      {/* divider */}
      <line
        x1="6.5"
        y1="1"
        x2="6.5"
        y2="13"
        stroke="currentColor"
        strokeWidth="0.5"
        opacity="0.3"
      />
    </svg>
  )
}

function CenterPanelIcon({ active }: { active: boolean }) {
  const fill = active ? "currentColor" : "none"
  return (
    <svg
      width="16"
      height="14"
      viewBox="0 0 16 14"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
    >
      {/* outer frame */}
      <rect
        x="0.5"
        y="0.5"
        width="15"
        height="13"
        rx="1.5"
        stroke="currentColor"
        strokeWidth="1"
      />
      {/* center panel (between left divider and right edge, above bottom divider) */}
      <rect
        x="6"
        y="1"
        width="9"
        height="8"
        rx="0.5"
        fill={fill}
        stroke="currentColor"
        strokeWidth="0.5"
        opacity={active ? 1 : 0.4}
      />
      {/* left divider */}
      <line
        x1="6"
        y1="1"
        x2="6"
        y2="13"
        stroke="currentColor"
        strokeWidth="0.5"
        opacity="0.3"
      />
      {/* bottom divider */}
      <line
        x1="6"
        y1="9.5"
        x2="15"
        y2="9.5"
        stroke="currentColor"
        strokeWidth="0.5"
        opacity="0.3"
      />
    </svg>
  )
}

function BottomPanelIcon({ active }: { active: boolean }) {
  const fill = active ? "currentColor" : "none"
  return (
    <svg
      width="16"
      height="14"
      viewBox="0 0 16 14"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
    >
      {/* outer frame */}
      <rect
        x="0.5"
        y="0.5"
        width="15"
        height="13"
        rx="1.5"
        stroke="currentColor"
        strokeWidth="1"
      />
      {/* bottom panel */}
      <rect
        x="6"
        y="9"
        width="9"
        height="4"
        rx="0.5"
        fill={fill}
        stroke="currentColor"
        strokeWidth="0.5"
        opacity={active ? 1 : 0.4}
      />
      {/* left divider */}
      <line
        x1="6"
        y1="1"
        x2="6"
        y2="13"
        stroke="currentColor"
        strokeWidth="0.5"
        opacity="0.3"
      />
      {/* bottom divider */}
      <line
        x1="6"
        y1="9"
        x2="15"
        y2="9"
        stroke="currentColor"
        strokeWidth="0.5"
        opacity="0.3"
      />
    </svg>
  )
}

// Language icon using simple-icons
function LanguageIcon({ language }: { language: string }) {
  const lang = language.toLowerCase()

  // Map language names to simple-icons
  const iconMap: Record<string, SimpleIcon> = {
    python: siPython,
    javascript: siJavascript,
    typescript: siTypescript,
    go: siGo,
    rust: siRust,
    java: siOpenjdk,
    c: siC,
    "c++": siCplusplus,
    cpp: siCplusplus,
    csharp: siDotnet,
    ruby: siRuby,
    php: siPhp,
    swift: siSwift,
    kotlin: siKotlin,
    scala: siScala,
    shell: siGnubash,
    bash: siGnubash,
  }

  const icon = iconMap[lang]

  if (icon) {
    return (
      <svg
        className="h-4 w-4"
        viewBox="0 0 24 24"
        fill={`#${icon.hex}`}
        role="img"
      >
        <path d={icon.path} />
      </svg>
    )
  }

  // Fallback icon (code brackets)
  return (
    <svg
      className="text-fg-4 h-4 w-4"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M10 20l4-16m4 4l4 4-4 4M6 16l-4-4 4-4"
      />
    </svg>
  )
}
