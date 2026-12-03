/**
 * LevelPicker - a numbered level (0, 1, 2, ...) as a segmented control, with
 * the chosen level's name and meaning under it
 */

import { useId, type ReactNode } from "react"

export interface Level {
  level: number
  name: string
  detail: string
  /** Shown, but not choosable */
  disabled?: boolean
}

interface LevelPickerProps {
  label: string
  levels: Level[]
  value: number
  onChange: (level: number) => void
  /** Under the chosen level's meaning, such as what that level does */
  children?: ReactNode
}

export function LevelPicker({
  label,
  levels,
  value,
  onChange,
  children,
}: LevelPickerProps) {
  const labelId = useId()
  const chosen = levels.find((l) => l.level === value)

  // Arrow keys move between the enabled levels, as in any radio group
  const step = (direction: 1 | -1) => {
    const enabled = levels.filter((l) => !l.disabled)
    const at = enabled.findIndex((l) => l.level === value)
    const next = enabled[at + direction]
    if (next) onChange(next.level)
  }

  return (
    <div>
      <div id={labelId} className="text-fg mb-1.5 text-sm font-medium">
        {label}
      </div>
      <div
        role="radiogroup"
        aria-labelledby={labelId}
        className="bg-bg-hard/70 border-border inline-flex rounded-lg border p-0.5"
        onKeyDown={(e) => {
          if (e.key === "ArrowRight" || e.key === "ArrowDown") {
            e.preventDefault()
            step(1)
          } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
            e.preventDefault()
            step(-1)
          }
        }}
      >
        {levels.map((l) => {
          const selected = l.level === value
          return (
            <button
              key={l.level}
              type="button"
              role="radio"
              aria-checked={selected}
              aria-label={`${l.level} · ${l.name}`}
              tabIndex={selected ? 0 : -1}
              disabled={l.disabled}
              title={l.disabled ? `${l.name}: not available` : l.name}
              onClick={() => onChange(l.level)}
              className={`h-8 min-w-10 rounded-md px-3 text-sm font-semibold tabular-nums transition-colors disabled:cursor-not-allowed disabled:opacity-30 ${
                selected
                  ? "bg-gruvbox-orange text-bg-hard shadow-sm"
                  : "text-fg-3 hover:bg-bg-2 hover:text-fg-0"
              }`}
            >
              {l.level}
            </button>
          )
        })}
      </div>
      {chosen && (
        <p className="text-fg-3 mt-2 text-xs">
          <span className="text-fg-1 font-mono">{chosen.name}</span>
          <span className="text-fg-4"> · </span>
          {chosen.detail}
        </p>
      )}
      {children}
    </div>
  )
}
