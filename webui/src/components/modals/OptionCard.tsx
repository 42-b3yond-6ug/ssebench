/**
 * OptionCard - Reusable card component for selections
 *
 * Inspired by ThemeOption in SettingsPanel - same beautiful design!
 */

import type { ReactNode } from "react"

interface OptionCardProps {
  /** Display name */
  name: string

  /** Description text */
  description?: string

  /** Whether this option is selected */
  isSelected: boolean

  /** Callback when card is clicked */
  onSelect: () => void

  /** Optional icon to display */
  icon?: ReactNode

  /** Optional badge text */
  badge?: ReactNode

  /** Optional visual preview content */
  visualContent?: ReactNode

  /** Disabled state */
  disabled?: boolean

  /** Size variant */
  size?: "normal" | "large"
}

export function OptionCard({
  name,
  description,
  isSelected,
  onSelect,
  icon,
  badge,
  visualContent,
  disabled = false,
  size = "normal",
}: OptionCardProps) {
  const sizeClasses = size === "large" ? "p-6" : "p-4"

  return (
    <button
      onClick={onSelect}
      disabled={disabled}
      aria-pressed={isSelected}
      className={`group relative flex flex-col gap-3 rounded-xl border text-left transition-[border-color,background-color,box-shadow] ${sizeClasses} ${
        isSelected
          ? "border-gruvbox-orange/70 bg-gruvbox-orange/[0.07] ring-gruvbox-orange/30 ring-1"
          : "border-border bg-bg-1 surface-raised hover:border-fg-4/40 hover:bg-bg-2 hover:shadow-md"
      } ${disabled ? "pointer-events-none opacity-45" : ""}`}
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

      {/* Badge (top-left) */}
      {badge && <div className="absolute top-2 left-2">{badge}</div>}

      {/* Icon (if no visual content) */}
      {icon && !visualContent && (
        <div className="text-fg-3 flex items-center justify-center text-3xl">
          {icon}
        </div>
      )}

      {/* Name and description */}
      <div>
        <h4
          className={`font-medium ${
            isSelected ? "text-gruvbox-orange" : "text-fg"
          } ${size === "large" ? "text-base" : "text-sm"}`}
        >
          {name}
        </h4>
        {description && (
          <p
            className={`text-fg-4 ${size === "large" ? "text-sm" : "text-xs"} mt-1`}
          >
            {description}
          </p>
        )}
      </div>

      {/* Visual content (like color palette or diagrams) */}
      {visualContent && <div className="mt-2">{visualContent}</div>}
    </button>
  )
}
