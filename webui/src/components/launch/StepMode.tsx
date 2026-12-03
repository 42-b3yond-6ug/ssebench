/**
 * StepMode - Execution mode selection step (Step 4)
 *
 * HUGE beautiful cards with detailed SVG architecture diagrams.
 * The user's favorite step!
 */

import { OptionCard } from "../modals/OptionCard"
import { ExecutionModeDiagram } from "./ExecutionModeDiagram"
import type { LaunchMode } from "../../types/launch"

interface StepModeProps {
  selectedMode: LaunchMode
  onModeSelect: (mode: LaunchMode) => void
}

export function StepMode({ selectedMode, onModeSelect }: StepModeProps) {
  return (
    <div className="flex h-full flex-col p-6">
      {/* Step header */}
      <h2 className="text-fg-0 mb-4 text-lg font-semibold">Choose a mode</h2>

      {/* Mode cards - 2 large columns */}
      <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
        {/* Sandbox card */}
        <OptionCard
          name="Sandbox"
          description="Agent and SDK run in the same container"
          isSelected={selectedMode === "sandbox"}
          onSelect={() => onModeSelect("sandbox")}
          visualContent={
            <div className="h-48">
              <ExecutionModeDiagram mode="sandbox" />
            </div>
          }
          size="large"
        />

        {/* Sidecar card */}
        <OptionCard
          name="Sidecar"
          description="Agent and SDK run in separate containers. Experimental."
          isSelected={selectedMode === "sidecar"}
          onSelect={() => onModeSelect("sidecar")}
          visualContent={
            <div className="h-48">
              <ExecutionModeDiagram mode="sidecar" />
            </div>
          }
          size="large"
        />
      </div>
    </div>
  )
}
