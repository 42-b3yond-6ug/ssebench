/**
 * WizardSteps - Proxmox-style tab indicator for multi-step wizard
 */

export type StepId =
  "task" | "kind" | "agent" | "model" | "mode" | "options" | "review"

export interface StepInfo {
  id: StepId
  label: string
}

interface WizardStepsProps {
  steps: StepInfo[]
  currentStep: number
  completedSteps: Set<number>
  onStepClick?: (index: number) => void
  allowFreeNavigation?: boolean
  disableAllNavigation?: boolean
}

export function WizardSteps({
  steps,
  currentStep,
  completedSteps,
  onStepClick,
  allowFreeNavigation = false,
  disableAllNavigation = false,
}: WizardStepsProps) {
  const handleStepClick = (index: number) => {
    if (!onStepClick) return

    // If all navigation is disabled (e.g., during launch), prevent any clicks
    if (disableAllNavigation) return

    // If free navigation is disabled, only allow clicking on completed steps or current step
    if (!allowFreeNavigation && index > currentStep) return

    onStepClick(index)
  }

  return (
    <>
      {/* A narrow screen has room for where you are, not for every step */}
      <div className="border-border-subtle bg-bg-hard/50 text-fg-4 flex items-center gap-2 border-b px-4 py-2.5 text-sm md:hidden">
        <span className="text-gruvbox-orange font-medium">
          {steps[currentStep]?.label}
        </span>
        <span aria-hidden="true">·</span>
        <span>
          {currentStep + 1} of {steps.length}
        </span>
      </div>
      <div className="border-border-subtle bg-bg-hard/50 hidden overflow-x-auto border-b md:flex">
        {steps.map((step, index) => {
          const isCompleted = completedSteps.has(index)
          const isCurrent = index === currentStep
          const isClickable =
            !disableAllNavigation &&
            (allowFreeNavigation || index <= currentStep || isCompleted)

          return (
            <button
              key={step.id}
              onClick={() => handleStepClick(index)}
              disabled={!isClickable}
              aria-current={isCurrent ? "step" : undefined}
              className={`focus-visible:ring-gruvbox-orange/60 flex flex-shrink-0 items-center justify-center gap-2 border-b-2 px-3 py-3 text-sm font-medium whitespace-nowrap transition-colors outline-none focus-visible:ring-2 focus-visible:ring-inset md:flex-1 md:px-4 ${
                isCurrent
                  ? "text-gruvbox-orange border-gruvbox-orange"
                  : isCompleted
                    ? "text-fg-2 hover:border-border border-transparent"
                    : "text-fg-4 border-transparent"
              } ${isClickable ? "cursor-pointer" : "cursor-not-allowed"}`}
            >
              {/* Step indicator: its number, or a check once done */}
              <span
                aria-hidden="true"
                className={`flex h-5 w-5 items-center justify-center rounded-full text-[11px] font-semibold tabular-nums ${
                  isCurrent
                    ? "bg-gruvbox-orange text-bg-hard"
                    : isCompleted
                      ? "bg-gruvbox-green/15 text-gruvbox-green"
                      : "ring-border text-fg-4 ring-1"
                }`}
              >
                {isCompleted && !isCurrent ? (
                  <svg
                    className="h-3 w-3"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth={3}
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      d="M5 13l4 4L19 7"
                    />
                  </svg>
                ) : (
                  index + 1
                )}
              </span>

              {/* Step label */}
              <span>{step.label}</span>
            </button>
          )
        })}
      </div>
    </>
  )
}
