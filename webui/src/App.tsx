import { useState, useEffect, useRef, useCallback } from "react"
import { Sidebar } from "./components/layout/Sidebar"
import { ProjectInfoBar } from "./components/layout/ProjectInfoBar"
import { AgentDialogContent } from "./components/layout/AgentPanel"
import { DiffWorkspace } from "./components/layout/DiffWorkspace"
import { FileListView } from "./components/layout/FileListView"
import { AIView } from "./components/layout/AIView"
import {
  TerminalContent,
  type TerminalControls,
} from "./components/layout/TerminalContent"
import { LogsContent } from "./components/layout/LogsContent"
import { ReviewContent } from "./components/layout/ReviewContent"
import { LaunchingView } from "./components/layout/LaunchingView"
import { HomePage } from "./components/HomePage"
import { NewPanel, type NewPanelTab } from "./components/modals/NewPanel"
import { SettingsPanel } from "./components/modals/SettingsPanel"
import { ContainerProvider } from "./context/ContainerContext"
import { useContainers } from "./context/useContainers"
import { SDKDataProvider } from "./context/SDKDataContext"
import { SettingsProvider } from "./context/SettingsContext"
import { useSettings } from "./context/useSettings"
import { LaunchProvider } from "./context/LaunchContext"
import { useLaunchAutoAttach } from "./hooks/useLaunchAutoAttach"
import { useLaunchContext } from "./context/useLaunchContext"
import { NewPanelContext, SettingsPanelContext } from "./context/usePanels"
import {
  Dock,
  DockProvider,
  useActivePanelId,
  useDock,
} from "./components/dock"
import { useResizableRight, useResizableTop } from "./hooks/useResizable"
import { useReview } from "./hooks/useReview"
import { useNarrow } from "./hooks/useNarrow"
import { useDialogFocus } from "./hooks/useDialogFocus"
import { AuthGate } from "./components/AuthGate"
import { useServerInfo } from "./lib/serverInfo"

// =============================================================================
// Icons for dock tabs
// =============================================================================

function ChangesIcon() {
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
        d="M4 6h16M4 12h16M4 18h16"
      />
    </svg>
  )
}

function FilesIcon() {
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
        d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z"
      />
    </svg>
  )
}

function AIIcon() {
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
        d="M5 3v4M3 5h4M6 17v4m-2-2h4m5-16l2.286 6.857L21 12l-5.714 2.143L13 21l-2.286-6.857L5 12l5.714-2.143L13 3z"
      />
    </svg>
  )
}

function TerminalIcon() {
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
        d="M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z"
      />
    </svg>
  )
}

function LogsIcon() {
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
        d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
      />
    </svg>
  )
}

function ReviewIcon() {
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
        d="M8 10h8M8 14h5m-9 6l3-3h11a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v14z"
      />
    </svg>
  )
}

// =============================================================================
// Badge components for bottom dock tabs
// =============================================================================

function LogsBadge({ logCount, live }: { logCount: number; live: boolean }) {
  const { hasActiveLaunches, allLaunches } = useLaunchContext()

  if (hasActiveLaunches) {
    const launchingCount = allLaunches.filter(
      (e) => e.status.status === "launching"
    ).length
    return (
      <span className="bg-gruvbox-yellow/20 text-gruvbox-yellow rounded-full px-2 py-0.5 text-xs">
        {launchingCount > 1 ? `${launchingCount} Launching` : "Launching"}
      </span>
    )
  }

  const failedCount = allLaunches.filter(
    (e) => e.status.status === "failed"
  ).length
  if (failedCount > 0) {
    return (
      <span className="bg-gruvbox-red/20 text-gruvbox-red rounded-full px-2 py-0.5 text-xs">
        {failedCount} Failed
      </span>
    )
  }

  if (logCount > 0 || live) {
    return (
      <span
        className="text-fg-4 bg-bg-2 flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs tabular-nums"
        title={live ? "Streaming" : "Finished"}
      >
        {live && (
          <span className="bg-gruvbox-green h-1.5 w-1.5 animate-pulse rounded-full" />
        )}
        {logCount}
      </span>
    )
  }

  return null
}

// =============================================================================
// Auto-switch to logs on launch
// =============================================================================

function useAutoSwitchToLogs() {
  const { hasActiveLaunches } = useLaunchContext()
  const { setActivePanel } = useDock()

  useEffect(() => {
    if (hasActiveLaunches) {
      setActivePanel("bottom", "logs")
    }
  }, [hasActiveLaunches, setActivePanel])
}

/**
 * The assistant of a run, mounted when its tab is first shown: listing its
 * conversations can start an OpenCode server in the run's container.
 */
function AIPanel({ containerId }: { containerId: string }) {
  const isShown = useActivePanelId("center") === "ai"
  const [wasShown, setWasShown] = useState(isShown)
  if (isShown && !wasShown) setWasShown(true)
  return wasShown && <AIView containerId={containerId} />
}

// =============================================================================
// Container Layout - uses the Dock system
// =============================================================================

function ContainerLayout({ containerId }: { containerId: string }) {
  // Auto-switch bottom dock to logs when launch starts
  useAutoSwitchToLogs()

  // Tab position settings
  const { centerTabPosition, bottomTabPosition } = useSettings()

  // Dock visibility
  const { isDockVisible } = useDock()

  // The server may run with the container terminal or the assistant switched
  // off, and a finished run that has no container has neither
  const serverInfo = useServerInfo()
  const { activeContainer } = useContainers()
  // One that loses its container while it is open keeps both, with what the
  // user has on the screen
  const [openedWithContainer, setOpenedWithContainer] = useState("")
  const hasContainerNow = activeContainer?.source !== "results"
  if (hasContainerNow && openedWithContainer !== containerId) {
    setOpenedWithContainer(containerId)
  }
  const hasContainer = hasContainerNow || openedWithContainer === containerId
  const terminalEnabled = serverInfo.terminal && hasContainer
  const assistantEnabled = serverInfo.assistant && hasContainer

  // A narrow screen shows the dialog or the center dock, not both
  const narrow = useNarrow()
  const showCenter =
    isDockVisible("center") && !(narrow && isDockVisible("left"))

  // The number of log lines and whether they stream, for the Logs tab
  const [logCount, setLogCount] = useState(0)
  const [logsLive, setLogsLive] = useState(false)
  const onLogInfo = useCallback((count: number, live: boolean) => {
    setLogCount(count)
    setLogsLive(live)
  }, [])

  // Panel resize hooks
  // Wide enough for the grade card's four checks and the agent's tables
  const agentPanel = useResizableRight({
    initialSize: 400,
    minSize: 240,
    maxSize: 1200,
  })

  const terminalPanel = useResizableTop({
    initialSize: 192,
    minSize: 100,
    maxSize: 500,
  })

  // A run with a reviewer's note opens on it, not on the logs
  const review = useReview(containerId)
  const { activePanels, setActivePanel } = useDock()
  const bottomPanel = activePanels.bottom
  useEffect(() => {
    if (review !== null) setActivePanel("bottom", "review")
  }, [review, setActivePanel])
  // The tab is gone with the note, for example after switching to another run
  useEffect(() => {
    if (review === null && bottomPanel === "review") {
      setActivePanel("bottom", "logs")
    }
  }, [review, bottomPanel, setActivePanel])
  const terminalControlsRef = useRef<TerminalControls | null>(null)

  // Refit terminal on panel resize
  useEffect(() => {
    if (!terminalPanel.isResizing && terminalControlsRef.current) {
      terminalControlsRef.current.resize()
    }
  }, [terminalPanel.size, terminalPanel.isResizing])

  return (
    <>
      {/* Project info bar */}
      <ProjectInfoBar />

      {/* Main content area - left dock + center dock */}
      <div className="flex min-h-0 flex-1">
        {/* Left dock: Agent dialog */}
        {isDockVisible("left") && (
          <Dock
            id="left"
            tabPosition="hidden"
            resize={
              narrow
                ? null
                : {
                    edge: "right",
                    size: agentPanel.size,
                    onResizeStart: agentPanel.startResize,
                    isResizing: agentPanel.isResizing,
                  }
            }
            className="border-border-subtle bg-bg border-r"
          >
            <Dock.Panel id="agent-dialog" name="Agent Dialog">
              <AgentDialogContent />
            </Dock.Panel>
          </Dock>
        )}

        {/* Center dock: Changes, Files, AI, Terminal */}
        {showCenter ? (
          <Dock id="center" tabPosition={narrow ? "hidden" : centerTabPosition}>
            <Dock.Panel id="changes" name="Changes" icon={<ChangesIcon />}>
              <DiffWorkspace />
            </Dock.Panel>
            <Dock.Panel id="files" name="Files" icon={<FilesIcon />}>
              <FileListView />
            </Dock.Panel>
            {assistantEnabled && (
              <Dock.Panel id="ai" name="AI" icon={<AIIcon />}>
                {/* A run has conversations of its own */}
                <AIPanel key={containerId} containerId={containerId} />
              </Dock.Panel>
            )}
            {terminalEnabled && (
              <Dock.Panel id="terminal" name="Terminal" icon={<TerminalIcon />}>
                <TerminalContent containerId={containerId} showToolbar />
              </Dock.Panel>
            )}
          </Dock>
        ) : narrow && isDockVisible("left") ? null : (
          <div className="flex-1" />
        )}
      </div>

      {/* Bottom dock: Terminal + Logs */}
      {isDockVisible("bottom") && (
        <Dock
          id="bottom"
          // A side tab rail would take a third of a narrow screen
          tabPosition={narrow ? "top" : bottomTabPosition}
          resize={{
            edge: "top",
            size: terminalPanel.size,
            onResizeStart: terminalPanel.startResize,
            isResizing: terminalPanel.isResizing,
          }}
          className="border-border border-t"
        >
          {terminalEnabled && (
            <Dock.Panel
              id="terminal-bottom"
              name="Terminal"
              icon={<TerminalIcon />}
            >
              <TerminalContent
                containerId={containerId}
                onReady={(controls) => {
                  terminalControlsRef.current = controls
                }}
                showToolbar
              />
            </Dock.Panel>
          )}
          {review !== null && (
            <Dock.Panel id="review" name="Review" icon={<ReviewIcon />}>
              <ReviewContent text={review} />
            </Dock.Panel>
          )}
          <Dock.Panel
            id="logs"
            name="Logs"
            icon={<LogsIcon />}
            badge={<LogsBadge logCount={logCount} live={logsLive} />}
          >
            <LogsContent
              containerId={containerId}
              onLogCountChange={onLogInfo}
            />
          </Dock.Panel>
        </Dock>
      )}
    </>
  )
}

// =============================================================================
// The sidebar as a drawer, on a narrow screen
// =============================================================================

function SidebarDrawer({ onClose }: { onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null)

  // Focus stays in the drawer and returns to the menu button; Escape closes it
  useDialogFocus(panelRef, true)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [onClose])

  return (
    <>
      <div
        className="fixed inset-0 z-40 bg-black/60"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Runs"
        tabIndex={-1}
        className="fixed inset-y-0 left-0 z-50 flex shadow-2xl outline-none"
      >
        <Sidebar
          width={Math.min(288, window.innerWidth - 48)}
          onResizeStart={() => {}}
          isResizing={false}
        />
        <button
          onClick={onClose}
          className="text-fg-3 hover:text-fg bg-bg-hard border-border-subtle absolute top-2 -right-11 rounded-md border p-1.5"
          aria-label="Close the run list"
        >
          <svg
            className="h-5 w-5"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeWidth={2}
              d="M6 18L18 6M6 6l12 12"
            />
          </svg>
        </button>
      </div>
    </>
  )
}

// =============================================================================
// App Content
// =============================================================================

function AppContent() {
  const { activeContainerId, activeLaunchId, currentView } = useContainers()
  useLaunchAutoAttach()
  const [showNewPanel, setShowNewPanel] = useState(false)
  const [newPanelTab, setNewPanelTab] = useState<NewPanelTab>("attach")
  const [showSettings, setShowSettings] = useState(false)

  const openNewPanel = (tab: NewPanelTab) => {
    setNewPanelTab(tab)
    setShowNewPanel(true)
  }

  const openSettings = () => {
    setShowSettings(true)
  }

  // Sidebar resize
  const sidebar = useResizableRight({
    initialSize: 256,
    minSize: 180,
    maxSize: 400,
  })

  // On a narrow screen the sidebar is a drawer, which closes when the view
  // it was opened over changes, as it does when a run is picked in it
  const narrow = useNarrow()
  const viewKey = `${currentView}:${activeContainerId}:${activeLaunchId}`
  const [drawerOpenAt, setDrawerOpenAt] = useState<string | null>(null)
  const drawerOpen = narrow && drawerOpenAt === viewKey
  const closeDrawer = useCallback(() => setDrawerOpenAt(null), [])

  return (
    <NewPanelContext.Provider value={{ openNewPanel }}>
      <SettingsPanelContext.Provider value={{ openSettings }}>
        <div className="bg-bg flex h-screen w-screen overflow-hidden">
          {/* Left sidebar - container tabs */}
          {!narrow ? (
            <Sidebar
              width={sidebar.size}
              onResizeStart={sidebar.startResize}
              isResizing={sidebar.isResizing}
            />
          ) : (
            drawerOpen && <SidebarDrawer onClose={closeDrawer} />
          )}

          {/* Right side container - content + terminal */}
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {narrow && (
              <div className="border-border-subtle bg-bg-hard flex h-10 flex-shrink-0 items-center gap-2 border-b px-2">
                <button
                  onClick={() => setDrawerOpenAt(viewKey)}
                  className="text-fg-3 hover:bg-bg-1 hover:text-fg rounded p-1.5"
                  aria-label="Open the run list"
                  aria-expanded={drawerOpen}
                >
                  <svg
                    className="h-5 w-5"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeWidth={2}
                      d="M4 6h16M4 12h16M4 18h16"
                    />
                  </svg>
                </button>
                <span className="text-gruvbox-orange font-bold">SSEBench</span>
              </div>
            )}
            {currentView === "container" && activeContainerId ? (
              <SDKDataProvider containerId={activeContainerId}>
                <DockProvider
                  defaultPanels={{
                    left: "agent-dialog",
                    center: "changes",
                    bottom: "logs",
                  }}
                >
                  <ContainerLayout containerId={activeContainerId} />
                </DockProvider>
              </SDKDataProvider>
            ) : currentView === "launching" && activeLaunchId ? (
              <LaunchingView launchId={activeLaunchId} />
            ) : (
              <HomePage />
            )}
          </div>
        </div>

        {/* Global modals */}
        <NewPanel
          isOpen={showNewPanel}
          onClose={() => setShowNewPanel(false)}
          defaultTab={newPanelTab}
        />
        <SettingsPanel
          isOpen={showSettings}
          onClose={() => setShowSettings(false)}
        />
      </SettingsPanelContext.Provider>
    </NewPanelContext.Provider>
  )
}

function App() {
  return (
    <AuthGate>
      <SettingsProvider>
        <LaunchProvider>
          <ContainerProvider>
            <AppContent />
          </ContainerProvider>
        </LaunchProvider>
      </SettingsProvider>
    </AuthGate>
  )
}

export default App
