/**
 * Settings Panel - Modal for application settings
 *
 * Allows users to configure preferences like terminal themes.
 */

import { useEffect, useRef } from "react"
import { useDialogFocus } from "../../hooks/useDialogFocus"
import {
  useSettings,
  type TerminalThemeName,
  type DockTabPosition,
} from "../../context/useSettings"

interface SettingsPanelProps {
  isOpen: boolean
  onClose: () => void
}

export function SettingsPanel({ isOpen, onClose }: SettingsPanelProps) {
  const {
    terminalTheme,
    setTerminalTheme,
    centerTabPosition,
    setCenterTabPosition,
    bottomTabPosition,
    setBottomTabPosition,
  } = useSettings()

  // Handle Escape key
  useEffect(() => {
    if (!isOpen) return

    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose()
      }
    }

    document.addEventListener("keydown", handleEscape)
    return () => document.removeEventListener("keydown", handleEscape)
  }, [isOpen, onClose])

  const panelRef = useRef<HTMLDivElement>(null)
  useDialogFocus(panelRef, isOpen)

  if (!isOpen) return null

  return (
    <>
      {/* Backdrop */}
      <div
        className="fade-in fixed inset-0 z-40 bg-black/55 backdrop-blur-[3px]"
        onClick={onClose}
      />

      {/* Modal */}
      <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
        <div
          ref={panelRef}
          tabIndex={-1}
          role="dialog"
          aria-modal="true"
          aria-label="Settings"
          className="animate-in bg-bg-soft border-border relative w-full max-w-2xl overflow-hidden rounded-2xl border shadow-2xl outline-none"
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header */}
          <header className="border-border flex items-center justify-between border-b px-6 py-4">
            <h2 className="text-fg text-lg font-semibold">Settings</h2>
            <button
              onClick={onClose}
              className="text-fg-4 hover:text-fg hover:bg-bg-1 rounded p-2 transition-colors"
              title="Close (Esc)"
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
          </header>

          {/* Content */}
          <div className="max-h-[calc(100vh-10rem)] overflow-y-auto p-6">
            {/* Terminal theme section */}
            <section className="mb-8">
              <h3 className="text-fg mb-3 text-base font-medium">
                Terminal theme
              </h3>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <ThemeOption
                  name="Gruvbox"
                  value="gruvbox"
                  colors={[
                    "#282828",
                    "#cc241d",
                    "#98971a",
                    "#d79921",
                    "#458588",
                    "#b16286",
                    "#689d6a",
                    "#ebdbb2",
                  ]}
                  isSelected={terminalTheme === "gruvbox"}
                  onSelect={() => setTerminalTheme("gruvbox")}
                />
                <ThemeOption
                  name="Dracula"
                  value="dracula"
                  colors={[
                    "#282a36",
                    "#ff5555",
                    "#50fa7b",
                    "#f1fa8c",
                    "#bd93f9",
                    "#ff79c6",
                    "#8be9fd",
                    "#f8f8f2",
                  ]}
                  isSelected={terminalTheme === "dracula"}
                  onSelect={() => setTerminalTheme("dracula")}
                />
                <ThemeOption
                  name="Solarized"
                  value="solarized"
                  colors={[
                    "#002b36",
                    "#dc322f",
                    "#859900",
                    "#b58900",
                    "#268bd2",
                    "#d33682",
                    "#2aa198",
                    "#839496",
                  ]}
                  isSelected={terminalTheme === "solarized"}
                  onSelect={() => setTerminalTheme("solarized")}
                />
              </div>
            </section>

            {/* Layout Section */}
            <section className="mb-8">
              <h3 className="text-fg mb-3 text-base font-medium">Layout</h3>

              <div className="space-y-4">
                {/* Center dock tab position */}
                <div className="bg-bg-1 border-border rounded-lg border p-4">
                  <label className="text-fg-3 mb-2 block text-sm font-medium">
                    Center dock tabs
                  </label>
                  <TabPositionPicker
                    value={centerTabPosition}
                    onChange={setCenterTabPosition}
                  />
                </div>

                {/* Bottom dock tab position */}
                <div className="bg-bg-1 border-border rounded-lg border p-4">
                  <label className="text-fg-3 mb-2 block text-sm font-medium">
                    Bottom dock tabs
                  </label>
                  <TabPositionPicker
                    value={bottomTabPosition}
                    onChange={setBottomTabPosition}
                  />
                </div>
              </div>
            </section>
          </div>

          {/* Footer */}
          <footer className="border-border flex items-center justify-end gap-3 border-t px-6 py-4">
            <button
              onClick={onClose}
              className="hover:bg-bg-1 text-fg rounded px-4 py-2 text-sm transition-colors"
            >
              Close
            </button>
          </footer>
        </div>
      </div>
    </>
  )
}

interface ThemeOptionProps {
  name: string
  value: TerminalThemeName
  colors: string[]
  isSelected: boolean
  onSelect: () => void
}

function ThemeOption({ name, colors, isSelected, onSelect }: ThemeOptionProps) {
  return (
    <button
      onClick={onSelect}
      className={`group relative flex flex-col gap-3 rounded-xl border p-4 text-left transition-[border-color,background-color,box-shadow] ${
        isSelected
          ? "border-gruvbox-orange/70 bg-gruvbox-orange/[0.07] ring-gruvbox-orange/30 ring-1"
          : "border-border bg-bg-1 surface-raised hover:border-fg-4/40 hover:bg-bg-2 hover:shadow-md"
      }`}
    >
      {/* Selected indicator */}
      {isSelected && (
        <div className="absolute top-2 right-2">
          <svg
            className="text-gruvbox-orange h-5 w-5"
            fill="currentColor"
            viewBox="0 0 20 20"
          >
            <path
              fillRule="evenodd"
              d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z"
              clipRule="evenodd"
            />
          </svg>
        </div>
      )}

      {/* Theme name */}
      <div>
        <h4
          className={`text-sm font-medium ${isSelected ? "text-gruvbox-orange" : "text-fg"}`}
        >
          {name}
        </h4>
      </div>

      {/* Color palette preview */}
      <div className="flex gap-1">
        {colors.map((color, i) => (
          <div
            key={i}
            className="h-6 flex-1 rounded-sm"
            style={{ backgroundColor: color }}
            title={color}
          />
        ))}
      </div>
    </button>
  )
}

/** Visual tab position picker — shows a mini layout diagram */
function TabPositionPicker({
  value,
  onChange,
}: {
  value: DockTabPosition
  onChange: (pos: DockTabPosition) => void
}) {
  const positions: { pos: DockTabPosition; label: string }[] = [
    { pos: "top", label: "Top" },
    { pos: "bottom", label: "Bottom" },
    { pos: "left", label: "Left" },
    { pos: "right", label: "Right" },
  ]

  return (
    <div className="bg-bg-hard/70 border-border inline-flex rounded-lg border p-0.5">
      {positions.map(({ pos, label }) => {
        const isActive = value === pos
        return (
          <button
            key={pos}
            onClick={() => onChange(pos)}
            aria-pressed={isActive}
            className={`h-8 rounded-md px-4 text-sm font-medium transition-colors ${
              isActive
                ? "bg-gruvbox-orange text-bg-hard shadow-sm"
                : "text-fg-3 hover:bg-bg-2 hover:text-fg-0"
            }`}
          >
            {label}
          </button>
        )
      })}
    </div>
  )
}
