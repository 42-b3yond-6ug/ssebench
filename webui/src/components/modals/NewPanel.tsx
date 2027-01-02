/**
 * New Panel - Unified modal for Attach and Launch actions
 *
 * Similar to Photoshop's "New Document" panel, this provides a two-column
 * interface with vertical tabs (Attach/Launch) on the left and content on the right.
 */

import { useState } from "react"
import { BaseModal } from "./BaseModal"
import { AttachContent } from "./AttachContent"
import { LaunchWizard } from "../launch/LaunchWizard"
import { useContainers } from "../../context/useContainers"
import { useServerInfo } from "../../lib/serverInfo"

export type NewPanelTab = "attach" | "launch"

interface NewPanelProps {
  isOpen: boolean
  onClose: () => void
  defaultTab?: NewPanelTab
}

export function NewPanel({
  isOpen,
  onClose,
  defaultTab = "attach",
}: NewPanelProps) {
  const { readOnly } = useServerInfo()
  const [requestedTab, setActiveTab] = useState<NewPanelTab>(defaultTab)
  // A read-only server launches nothing
  const activeTab = readOnly ? "attach" : requestedTab
  const {
    containers,
    attachContainer,
    attachContainerDirect,
    refreshContainers,
  } = useContainers()

  // Start on defaultTab each time the panel opens
  const [wasOpen, setWasOpen] = useState(isOpen)
  if (isOpen !== wasOpen) {
    setWasOpen(isOpen)
    if (isOpen) setActiveTab(defaultTab)
  }

  // Handle attach action
  const handleAttach = (containerId: string) => {
    attachContainer(containerId)
    onClose()
  }

  // Attach in list order and open the last one, as a single attach opens its own
  const handleAttachAll = (containerIds: string[]) => {
    containerIds.forEach((id) => {
      const container = containers.find((c) => c.id === id)
      if (container) {
        attachContainerDirect(
          container,
          id === containerIds[containerIds.length - 1]
        )
      }
    })
    onClose()
  }

  // Handle launch action (called when launch succeeds)
  const handleLaunch = () => {
    onClose()
    // The sidebar shows the launch, and the run once it exists. That is after
    // this listing, which need not be waited for.
    void refreshContainers()
  }

  return (
    <BaseModal
      isOpen={isOpen}
      onClose={onClose}
      label={activeTab === "attach" ? "Attach" : "Launch"}
    >
      {/* Header */}
      <div className="border-border-subtle flex h-14 items-center justify-between border-b px-6">
        <h2 className="text-fg text-lg font-semibold">New</h2>
        <button
          onClick={onClose}
          className="text-fg-4 hover:text-fg-0 hover:bg-bg-2 rounded-md p-1 transition-colors"
          aria-label="Close"
        >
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
              d="M6 18L18 6M6 6l12 12"
            />
          </svg>
        </button>
      </div>

      {/* Body - Two columns; on a narrow screen the tabs go on top */}
      <div className="flex h-[calc(100%-56px)] flex-col md:flex-row">
        {/* Left sidebar - Vertical tabs */}
        <div
          role="tablist"
          aria-orientation="vertical"
          className="border-border-subtle bg-bg-hard/50 flex flex-shrink-0 gap-1 border-b p-2 md:w-28 md:flex-col md:border-r md:border-b-0"
        >
          <TabButton
            active={activeTab === "attach"}
            onClick={() => setActiveTab("attach")}
            icon={<AttachIcon />}
            label="Attach"
          />
          {!readOnly && (
            <TabButton
              active={activeTab === "launch"}
              onClick={() => setActiveTab("launch")}
              icon={<LaunchIcon />}
              label="Launch"
            />
          )}
        </div>

        {/* Right content area */}
        <div className="min-h-0 flex-1 overflow-hidden">
          {activeTab === "attach" ? (
            <AttachContent
              onAttach={handleAttach}
              onAttachAll={handleAttachAll}
            />
          ) : (
            <LaunchWizard onLaunch={handleLaunch} />
          )}
        </div>
      </div>
    </BaseModal>
  )
}

// Tab button component
function TabButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean
  onClick: () => void
  icon: React.ReactNode
  label: string
}) {
  return (
    <button
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2 transition-colors md:flex-none md:flex-col md:py-4 ${
        active
          ? "text-gruvbox-orange bg-gruvbox-orange/10 ring-gruvbox-orange/30 ring-1"
          : "text-fg-4 hover:text-fg-1 hover:bg-bg-1"
      }`}
    >
      <span className="h-5 w-5 md:h-6 md:w-6">{icon}</span>
      <span className="text-sm font-medium">{label}</span>
    </button>
  )
}

// Icons
function AttachIcon() {
  return (
    <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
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
    <svg fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={1.5}
        d="M13 10V3L4 14h7v7l9-11h-7z"
      />
    </svg>
  )
}
