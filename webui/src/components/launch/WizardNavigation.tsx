/**
 * WizardNavigation - Back/Next buttons for wizard navigation
 */

interface WizardNavigationProps {
  currentStep: number
  totalSteps: number
  isCurrentStepValid: boolean
  isLaunching?: boolean
  onBack: () => void
  onNext: () => void
  onLaunch?: () => void
  backLabel?: string
  nextLabel?: string
  /** The launch button's label, which says how many tasks it launches */
  launchLabel?: string
  /** Jump to the last step, when every step on the way already has an answer */
  onSkipToReview?: () => void
  /** What fixes a launch known to fail, the first leading instead of Launch */
  fixes?: { label: string; onClick: () => void }[]
  /** The choices so far, each a way back to the step that made it */
  summary?: { label: string; title: string; onClick: () => void }[]
  /** What the current step still needs before Next works */
  waitingFor?: string
}

export function WizardNavigation({
  currentStep,
  totalSteps,
  isCurrentStepValid,
  isLaunching = false,
  onBack,
  onNext,
  onLaunch,
  backLabel,
  nextLabel,
  launchLabel = "Launch Task",
  onSkipToReview,
  fixes = [],
  summary = [],
  waitingFor,
}: WizardNavigationProps) {
  const isFirstStep = currentStep === 0
  const isLastStep = currentStep === totalSteps - 1
  const fix = isLastStep && fixes.length > 0

  return (
    <div className="border-border-subtle bg-bg-hard/60 flex items-center justify-between border-t px-6 py-3">
      {/* Back button */}
      <button
        onClick={onBack}
        disabled={isFirstStep || isLaunching}
        className={`flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition-colors ${
          isFirstStep || isLaunching
            ? "text-fg-4 cursor-not-allowed opacity-50"
            : "text-fg hover:bg-bg-2"
        }`}
      >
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
            d="M15 19l-7-7 7-7"
          />
        </svg>
        {backLabel || "Back"}
      </button>

      {/* The choices so far; on the last step the summary above lists them */}
      {!isLastStep && summary.length > 0 && (
        <div className="mx-4 hidden min-w-0 flex-1 items-center gap-1.5 overflow-hidden lg:flex">
          {summary.map((item) => (
            <button
              key={item.title}
              onClick={item.onClick}
              title={`Change the ${item.title.toLowerCase()}`}
              className="bg-bg-1 text-fg-2 ring-border hover:text-fg-0 hover:ring-gruvbox-orange/50 min-w-0 cursor-pointer truncate rounded-full px-2.5 py-0.5 text-xs ring-1 transition-colors"
            >
              <span className="text-fg-4">{item.title} · </span>
              {item.label}
            </button>
          ))}
        </div>
      )}

      <div className="flex items-center gap-2">
        {onSkipToReview && (
          <button
            onClick={onSkipToReview}
            className="text-fg-3 hover:text-fg-0 hover:bg-bg-2 h-9 rounded-lg px-3 text-sm font-medium transition-colors"
          >
            Skip to review
          </button>
        )}
        {fix &&
          fixes.map((f, i) => (
            <button
              key={f.label}
              onClick={f.onClick}
              className={`flex h-9 items-center gap-2 rounded-lg px-4 text-sm font-semibold transition-colors active:scale-[0.98] ${
                i === 0
                  ? "bg-gruvbox-orange text-bg-hard hover:bg-gruvbox-orange/90 shadow-[0_1px_0_rgb(255_255_255/0.25)_inset,0_6px_16px_-6px_rgb(254_128_25/0.55)]"
                  : "text-gruvbox-orange ring-gruvbox-orange/50 hover:bg-gruvbox-orange/10 ring-1"
              }`}
            >
              {f.label}
            </button>
          ))}
        {/* Next/Launch button */}
        {isLastStep && onLaunch ? (
          <button
            onClick={onLaunch}
            disabled={!isCurrentStepValid || isLaunching}
            className={`flex h-9 items-center gap-2 rounded-lg px-5 text-sm font-semibold transition-colors ${
              isCurrentStepValid && !isLaunching
                ? fix
                  ? "bg-bg-2 text-fg-2 hover:bg-bg-3"
                  : "bg-gruvbox-orange text-bg-hard hover:bg-gruvbox-orange/90 shadow-[0_1px_0_rgb(255_255_255/0.25)_inset,0_6px_16px_-6px_rgb(254_128_25/0.55)] active:scale-[0.98]"
                : "bg-bg-2 text-fg-4 cursor-not-allowed"
            }`}
          >
            {isLaunching ? (
              <>
                <svg
                  className="h-4 w-4 animate-spin"
                  fill="none"
                  viewBox="0 0 24 24"
                >
                  <circle
                    className="opacity-25"
                    cx="12"
                    cy="12"
                    r="10"
                    stroke="currentColor"
                    strokeWidth="4"
                  />
                  <path
                    className="opacity-75"
                    fill="currentColor"
                    d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                  />
                </svg>
                Launching...
              </>
            ) : (
              <>{fix ? "Launch anyway" : launchLabel}</>
            )}
          </button>
        ) : (
          <button
            onClick={onNext}
            title={!isCurrentStepValid ? waitingFor : undefined}
            disabled={!isCurrentStepValid}
            className={`flex h-9 items-center gap-2 rounded-lg px-4 text-sm font-semibold transition-colors ${
              isCurrentStepValid
                ? "bg-gruvbox-orange text-bg-hard hover:bg-gruvbox-orange/90 shadow-[0_1px_0_rgb(255_255_255/0.25)_inset,0_6px_16px_-6px_rgb(254_128_25/0.55)] active:scale-[0.98]"
                : "bg-bg-2 text-fg-4 cursor-not-allowed"
            }`}
          >
            {nextLabel || "Next"}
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
                d="M9 5l7 7-7 7"
              />
            </svg>
          </button>
        )}
      </div>
    </div>
  )
}
