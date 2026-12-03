/**
 * Dock Tab Bar - Renders tab buttons in horizontal or vertical orientation
 *
 * Horizontal (for bottom dock): tabs in a row with bottom border highlight
 * Vertical (for right/left dock): tabs stacked with an accent edge on the active one
 */

import type { ReactNode } from "react"

export interface DockTab {
  id: string
  name: string
  icon?: ReactNode
  badge?: ReactNode
}

interface DockTabBarProps {
  tabs: DockTab[]
  activeId: string
  onSelect: (id: string) => void
  orientation: "horizontal" | "vertical"
}

export function DockTabBar({
  tabs,
  activeId,
  onSelect,
  orientation,
}: DockTabBarProps) {
  if (orientation === "horizontal") {
    return (
      <HorizontalTabBar tabs={tabs} activeId={activeId} onSelect={onSelect} />
    )
  }
  return <VerticalTabBar tabs={tabs} activeId={activeId} onSelect={onSelect} />
}

// =============================================================================
// Horizontal Tabs (bottom dock)
// =============================================================================

function HorizontalTabBar({
  tabs,
  activeId,
  onSelect,
}: {
  tabs: DockTab[]
  activeId: string
  onSelect: (id: string) => void
}) {
  return (
    <header
      role="tablist"
      className="border-border-subtle bg-bg-hard flex h-10 flex-shrink-0 items-stretch gap-1 border-b px-2"
    >
      {tabs.map((tab) => {
        const isActive = tab.id === activeId
        return (
          <button
            key={tab.id}
            role="tab"
            aria-selected={isActive}
            onClick={() => onSelect(tab.id)}
            className={`-mb-px flex items-center gap-2 border-b-2 px-3 text-sm font-medium transition-colors ${
              isActive
                ? "text-fg-0 border-gruvbox-orange"
                : "text-fg-4 hover:text-fg-1 border-transparent"
            }`}
          >
            {tab.icon && (
              <span
                className={`h-4 w-4 ${isActive ? "text-gruvbox-orange" : ""}`}
              >
                {tab.icon}
              </span>
            )}
            <span>{tab.name}</span>
            {tab.badge}
          </button>
        )
      })}
    </header>
  )
}

// =============================================================================
// Vertical Tabs (right dock)
// =============================================================================

function VerticalTabBar({
  tabs,
  activeId,
  onSelect,
}: {
  tabs: DockTab[]
  activeId: string
  onSelect: (id: string) => void
}) {
  return (
    <div className="flex flex-col gap-1 p-2">
      {tabs.map((tab) => {
        const isActive = tab.id === activeId
        return (
          <button
            key={tab.id}
            onClick={() => onSelect(tab.id)}
            aria-pressed={isActive}
            className={`flex items-center gap-2 rounded border-l-2 px-3 py-2 text-sm font-medium transition-colors ${
              isActive
                ? "bg-bg-2 text-fg border-gruvbox-orange"
                : "text-fg-4 hover:bg-bg-1 hover:text-fg-3 border-transparent"
            } `}
          >
            {tab.icon && <span className="flex-shrink-0">{tab.icon}</span>}
            <span className="flex-1 text-left">{tab.name}</span>
            {tab.badge}
          </button>
        )
      })}
    </div>
  )
}
