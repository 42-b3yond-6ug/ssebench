/**
 * StepReview - Review and launch step (Final step)
 *
 * Shows summary of all selected tasks and shared configuration.
 * Fires N independent launches (one per task) on submit.
 */

import { useState, useCallback, forwardRef, useImperativeHandle } from "react"
import type { TaskSource, LaunchMode, LaunchConfig } from "../../types/launch"
import type { StepId } from "./WizardSteps"
import { launchTask } from "../../lib/api"
import {
  DEFAULT_DIFFICULTY,
  DEFAULT_EGRESS,
  DEFAULT_TIMEOUT_MINUTES,
} from "../../lib/launchOptions"
import { getVendorFromName } from "../../lib/modelUtils"
import {
  DEFAULT_HINT_LEVEL,
  DEFAULT_TASK_KIND,
  DIFFICULTY_NAMES,
  HINT_LEVEL_NAMES,
  kindName,
} from "../../lib/taskKinds"

interface StepReviewProps {
  tasks: string[]
  /** Empty for the reference agent */
  model: string
  /** Provider keys the model needs that `.env` has no value for */
  modelMissingKeys?: string[]
  /** The same for the judge of a detect run */
  judgeMissingKeys?: string[]
  agent: string
  mode: LaunchMode
  source: TaskSource
  /** Options the user changed; the rest are left to the CLI's defaults */
  options: Pick<
    LaunchConfig,
    | "difficulty"
    | "timeout"
    | "egress"
    | "plugins"
    | "taskKind"
    | "hintLevel"
    | "detectGrader"
    | "judgeModel"
    | "judgeBudget"
    | "agentSettings"
  >
  onEdit: (step: StepId) => void
  /** Called once all launches have been fired (wizard should close) */
  onLaunched?: () => void
  onLaunchError?: (error: string) => void
}

export interface StepReviewRef {
  triggerLaunch: () => void
  isLaunching: boolean
}

export const StepReview = forwardRef<StepReviewRef, StepReviewProps>(
  function StepReview(
    {
      tasks,
      model,
      modelMissingKeys = [],
      judgeMissingKeys = [],
      agent,
      mode,
      source,
      options,
      onEdit,
      onLaunched,
      onLaunchError,
    },
    ref
  ) {
    const [isLaunching, setIsLaunching] = useState(false)

    const handleLaunch = useCallback(async () => {
      setIsLaunching(true)

      try {
        // Fire all launches in parallel — each is independent
        const results = await Promise.allSettled(
          tasks.map((task) =>
            launchTask({
              task,
              ...(model ? { model } : {}),
              agent,
              mode,
              source,
              ...options,
            })
          )
        )

        // Check if any failed at the API level (not the build itself)
        const failures = results.filter((r) => r.status === "rejected")
        if (failures.length > 0 && failures.length === tasks.length) {
          // All failed
          const firstError =
            failures[0].status === "rejected"
              ? (failures[0].reason as Error).message
              : "Launch failed"
          setIsLaunching(false)
          onLaunchError?.(firstError)
          return
        }

        // At least some succeeded — close the wizard.
        // Individual launch status is tracked via LaunchContext WebSocket.
        onLaunched?.()
      } catch (err) {
        setIsLaunching(false)
        onLaunchError?.(err instanceof Error ? err.message : "Launch failed")
      }
    }, [tasks, model, agent, mode, source, options, onLaunched, onLaunchError])

    // Expose launch function to parent via ref
    useImperativeHandle(
      ref,
      () => ({
        triggerLaunch: handleLaunch,
        isLaunching,
      }),
      [handleLaunch, isLaunching]
    )

    const taskCount = tasks.length
    const taskKind = options.taskKind ?? DEFAULT_TASK_KIND
    const hintLevel = options.hintLevel ?? DEFAULT_HINT_LEVEL
    const settings = Object.entries(options.agentSettings ?? {})
    // Every option's value, the defaults too: "defaults" would say nothing
    const difficulty = options.difficulty ?? DEFAULT_DIFFICULTY
    const optionValues = [
      `difficulty ${difficulty} (${DIFFICULTY_NAMES[difficulty]})`,
      `timeout ${(options.timeout ?? DEFAULT_TIMEOUT_MINUTES * 60) / 60} min`,
      `egress ${options.egress ?? DEFAULT_EGRESS}`,
      options.plugins && `plugins ${options.plugins.join(", ") || "none"}`,
      taskKind === "detect" && `grader ${options.detectGrader ?? "vulngym"}`,
      options.judgeBudget !== undefined &&
        `judge budget ${options.judgeBudget} USD`,
      ...settings.map(([name, value]) => `${name}=${value}`),
    ].filter((v): v is string => !!v)
    // The command a launch corresponds to, without its task
    const flags = [
      ...(model ? [`--model ${model}`] : []),
      `--agent ${agent}`,
      `--mode ${mode}`,
      ...(options.difficulty !== undefined
        ? [`--difficulty ${options.difficulty}`]
        : []),
      ...(options.timeout !== undefined
        ? [`--timeout ${options.timeout}`]
        : []),
      ...(options.egress ? [`--egress ${options.egress}`] : []),
      ...(options.plugins ?? []).map((p) => `--plugin ${p}`),
      ...(options.taskKind ? [`--task-kind ${options.taskKind}`] : []),
      ...(options.hintLevel !== undefined
        ? [`--hint-level ${options.hintLevel}`]
        : []),
      ...(options.detectGrader
        ? [`--detect-grader ${options.detectGrader}`]
        : []),
      ...(options.judgeModel ? [`--judge-model ${options.judgeModel}`] : []),
      ...(options.judgeBudget !== undefined
        ? [`--judge-budget ${options.judgeBudget}`]
        : []),
      ...settings.map(([name, value]) => `--agent-setting ${name}=${value}`),
    ].join(" ")

    return (
      <div className="flex min-h-full flex-col p-6">
        {/* Step header */}
        <h2 className="text-fg-0 mb-4 text-lg font-semibold">
          Review and launch
        </h2>

        {/* Configuration summary */}
        <div className="border-border mb-6 rounded-lg border">
          <div className="divide-border-subtle divide-y">
            {/* Tasks — show list */}
            <div className="flex items-start justify-between px-4 py-3">
              <div className="flex items-start gap-3">
                <span className="text-fg-4 w-20 flex-shrink-0 pt-0.5 text-sm">
                  Tasks
                </span>
                <div className="flex flex-wrap gap-1.5">
                  {tasks.map((task) => (
                    <span
                      key={task}
                      className="bg-bg-hard text-gruvbox-yellow rounded px-2 py-0.5 font-mono text-xs"
                    >
                      {task}
                    </span>
                  ))}
                </div>
              </div>
              <button
                onClick={() => onEdit("task")}
                className="text-fg-4 hover:text-gruvbox-orange flex-shrink-0 text-xs font-medium transition-colors"
                aria-label="Edit tasks"
              >
                Edit
              </button>
            </div>

            <SummaryRow
              label="Kind"
              value={kindName(taskKind)}
              onEdit={() => onEdit("kind")}
            />
            {options.judgeModel && (
              <SummaryRow
                label="Judge"
                value={options.judgeModel}
                onEdit={() => onEdit("kind")}
                // The missing key first, the provider advice after it: both
                // are fixed on the Kind step
                warnings={[
                  ...(judgeMissingKeys.length > 0
                    ? [
                        `Key missing: ${judgeMissingKeys.join(", ")}; the judge cannot score the finding without it.`,
                      ]
                    : []),
                  ...(sameVendor(options.judgeModel, model)
                    ? [
                        "The judge comes from the same provider as the model under test; use another model family.",
                      ]
                    : []),
                ]}
              />
            )}
            <SummaryRow
              label="Hints"
              value={`${hintLevel} (${HINT_LEVEL_NAMES[hintLevel]})`}
              onEdit={() => onEdit("kind")}
            />
            <SummaryRow
              label="Agent"
              value={agent}
              onEdit={() => onEdit("agent")}
            />
            <SummaryRow
              label="Model"
              value={model || "none (no model calls)"}
              onEdit={() => onEdit("model")}
            />
            <SummaryRow
              label="Mode"
              value={mode}
              onEdit={() => onEdit("mode")}
            />
            <SummaryRow
              label="Options"
              value={optionValues.join(" · ")}
              onEdit={() => onEdit("options")}
            />
          </div>
        </div>

        {/* The command, for those who want it; collapsed so the choices come first */}
        <details className="bg-bg-hard border-border-subtle group rounded-lg border">
          <summary className="text-fg-3 hover:text-fg-1 cursor-pointer px-4 py-2.5 text-xs font-medium select-none">
            {taskCount === 1 ? "Command" : `Commands (${taskCount})`}
          </summary>
          <div className="border-border-subtle border-t px-4 py-3">
            {taskCount <= 3 ? (
              tasks.map((task) => (
                <code
                  key={task}
                  className="text-fg-3 block font-mono text-xs leading-relaxed"
                >
                  ssebench run --task {task} {flags}
                </code>
              ))
            ) : (
              <>
                <code className="text-fg-3 block font-mono text-xs leading-relaxed">
                  ssebench run --task {tasks[0]} {flags}
                </code>
                <code className="text-fg-4 block font-mono text-xs leading-relaxed">
                  ... and {taskCount - 1} more
                </code>
              </>
            )}
          </div>
        </details>

        {/* What stops the launch from working, right above the button that starts it */}
        {modelMissingKeys.length > 0 && (
          <div
            role="alert"
            className="border-gruvbox-yellow/40 bg-bg-soft/90 sticky bottom-3 mt-4 flex items-start gap-3 rounded-lg border px-4 py-3 text-sm shadow-lg backdrop-blur"
          >
            <span className="text-fg-2 flex-1">
              <span className="text-gruvbox-yellow font-medium">
                The run will fail at its first model call:
              </span>{" "}
              {modelMissingKeys.join(", ")} has no value in{" "}
              <code className="font-mono">.env</code>. Add it, then run{" "}
              <code className="font-mono">ssebench proxy up</code>.
            </span>
          </div>
        )}
      </div>
    )
  }
)

/** Whether two models are known to come from the same provider */
function sameVendor(a: string, b: string): boolean {
  // The model name without a router prefix such as "google/"
  const vendor = (name: string) =>
    getVendorFromName(name.slice(name.lastIndexOf("/") + 1))
  return !!a && !!b && vendor(a) !== "unknown" && vendor(a) === vendor(b)
}

interface SummaryRowProps {
  label: string
  value: string
  onEdit: () => void
  /** What is wrong with the value, one line per issue, shown under it */
  warnings?: string[]
}

function SummaryRow({ label, value, onEdit, warnings = [] }: SummaryRowProps) {
  return (
    <div className="px-4 py-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="text-fg-4 w-20 text-sm">{label}</span>
          <span className="text-fg font-mono text-sm">{value}</span>
        </div>
        <button
          onClick={onEdit}
          className="text-fg-4 hover:text-gruvbox-orange text-xs font-medium transition-colors"
          aria-label={`Edit ${label.toLowerCase()}`}
        >
          Edit
        </button>
      </div>
      {warnings.length > 0 && (
        <div role="alert" className="mt-1 ml-23 space-y-0.5">
          {warnings.map((w) => (
            <p key={w} className="text-gruvbox-yellow text-xs">
              {w}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
