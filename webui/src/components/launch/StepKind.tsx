/**
 * StepKind - What the run asks of the selected tasks (Step 2)
 *
 * A task is one vulnerability; repair, exploit and detect are what a run can
 * ask the agent to do with it, and the hint level is how much the prompt
 * tells about it. Only what every selected task supports can be chosen, and
 * an option the CLI lacks is hidden.
 */

import { LevelPicker } from "../ui/LevelPicker"
import { Bug, ScanSearch, Wrench } from "lucide-react"
import { OptionCard } from "../modals/OptionCard"
import type { RunOptions } from "../../types/launch"
import type { DetectGrader } from "../../types/container"
import { RECOMMENDED_JUDGE, isValidJudgeBudget } from "../../lib/launchOptions"
import {
  HINT_LEVEL_NAMES,
  TASK_KINDS,
  TASK_KIND_INFO,
  type TaskKind,
} from "../../lib/taskKinds"

const HINT_DETAILS = [
  "nothing about the bug",
  "the weakness class",
  "also the files",
  "also the functions",
  "also an issue-style report",
  "the task's full report (default)",
]

const KIND_ICON: Record<TaskKind, typeof Wrench> = {
  repair: Wrench,
  exploit: Bug,
  detect: ScanSearch,
}

const KIND_DELIVERABLE: Record<TaskKind, string> = {
  repair: "Graded by building and testing the patched project",
  exploit:
    "Graded on the vulnerable build, a decoy of it and the reference-patched build",
  detect:
    "A finding, graded by its locations against the reference, or by an LLM judge",
}

interface StepKindProps {
  runOptions: RunOptions
  taskCount: number
  /** The kinds every selected task supports */
  availableKinds: TaskKind[]
  /** Null when the selected tasks share no kind */
  taskKind: TaskKind | null
  onTaskKindChange: (kind: TaskKind) => void
  /** The hint levels every selected task supports */
  availableHintLevels: number[]
  hintLevel: number
  onHintLevelChange: (level: number) => void
  models: string[]
  detectGrader: DetectGrader
  onDetectGraderChange: (grader: DetectGrader) => void
  judgeModel: string
  onJudgeModelChange: (model: string) => void
  judgeBudget: number
  onJudgeBudgetChange: (usd: number) => void
  /** Provider keys each model lacks, as the doctor reports them */
  missingKeys?: Record<string, string[]>
}

export function StepKind({
  runOptions,
  taskCount,
  availableKinds,
  taskKind,
  onTaskKindChange,
  availableHintLevels,
  hintLevel,
  onHintLevelChange,
  models,
  detectGrader,
  onDetectGraderChange,
  judgeModel,
  onJudgeModelChange,
  missingKeys = {},
  judgeBudget,
  onJudgeBudgetChange,
}: StepKindProps) {
  const labelClass = "text-fg mb-1 block text-sm font-medium"
  const fieldClass =
    "bg-bg-hard/70 border-border text-fg placeholder:text-fg-4 hover:border-fg-4/40 focus:border-gruvbox-orange/70 focus:ring-gruvbox-orange/25 h-9 rounded-lg border px-3 text-sm transition-colors focus:ring-2 focus:outline-none"
  const selected = taskCount === 1 ? "the selected task" : "every selected task"

  return (
    <div className="h-full space-y-6 overflow-y-auto p-6">
      <div>
        <h2 className="text-fg-0 text-lg font-semibold">
          Choose the task kind
        </h2>
      </div>

      {taskCount > 1 && availableKinds.length === 0 && (
        <p className="bg-gruvbox-red/10 text-gruvbox-red-soft rounded p-3 text-sm">
          The selected tasks share no task kind, so one launch cannot run them
          all. Go back and select tasks that support a common kind.
        </p>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {TASK_KINDS.map((kind) => {
          const offered = runOptions.taskKind
            ? availableKinds.includes(kind)
            : kind === "repair"
          const Icon = KIND_ICON[kind]
          return (
            <OptionCard
              key={kind}
              name={TASK_KIND_INFO[kind].name}
              description={`The agent must ${TASK_KIND_INFO[kind].detail}. ${KIND_DELIVERABLE[kind]}.`}
              isSelected={taskKind === kind}
              onSelect={() => onTaskKindChange(kind)}
              disabled={!offered}
              size="large"
              icon={<Icon className="h-6 w-6" strokeWidth={1.75} />}
              badge={
                // A tag only where it adds something: the default, or why a kind is off
                kind === "repair" || !offered ? (
                  <span className="text-fg-4 bg-bg-2 rounded-full px-2 py-0.5 text-[11px] font-normal">
                    {kind === "repair"
                      ? "default"
                      : runOptions.taskKind
                        ? `not declared by ${selected}`
                        : "not offered by this ssebench"}
                  </span>
                ) : undefined
              }
            />
          )
        })}
      </div>

      {runOptions.hintLevel && (
        <div>
          <LevelPicker
            label="Hint level"
            levels={HINT_LEVEL_NAMES.map((name, level) => ({
              level,
              name,
              detail: HINT_DETAILS[level],
              disabled: !availableHintLevels.includes(level),
            }))}
            value={hintLevel}
            onChange={onHintLevelChange}
          />
          {availableHintLevels.length <= 2 && (
            <p className="text-fg-4 mt-1 text-xs">
              {taskCount === 1
                ? "Levels 1 to 4 need a hints file, which the selected task does not have."
                : "Levels 1 to 4 need a hints file, which not every selected task has."}
            </p>
          )}
        </div>
      )}
      {taskKind === "detect" && runOptions.detectGrader && (
        <div>
          <label htmlFor="detect-grader" className={labelClass}>
            Grader
          </label>
          <select
            id="detect-grader"
            value={detectGrader}
            onChange={(e) =>
              onDetectGraderChange(e.target.value as DetectGrader)
            }
            className={`${fieldClass} w-full md:w-96`}
          >
            <option value="vulngym">
              Location match (VulnGym): no model, no key
            </option>
            <option value="judge">LLM judge</option>
          </select>
          <p className="text-fg-4 mt-1 text-xs">
            {detectGrader === "vulngym"
              ? "Passes when the finding's entry point and root cause are each within 5 lines of one reference entry."
              : "A judge model compares the finding with the reference and scores it."}
          </p>
        </div>
      )}
      {taskKind === "detect" &&
        runOptions.judge &&
        (!runOptions.detectGrader || detectGrader === "judge") && (
          <div className="border-border-subtle grid grid-cols-1 gap-3 rounded-lg border p-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
            <div>
              <label htmlFor="judge-model" className={labelClass}>
                Judge model
              </label>
              <select
                id="judge-model"
                value={judgeModel}
                onChange={(e) => onJudgeModelChange(e.target.value)}
                aria-invalid={!judgeModel}
                className={`${fieldClass} w-full`}
              >
                <option value="">Choose the judge&apos;s model</option>
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                    {m === RECOMMENDED_JUDGE ? " (recommended)" : ""}
                    {missingKeys[m]?.length ? " · key missing" : ""}
                  </option>
                ))}
              </select>
              <p className="text-fg-4 mt-1 text-xs">
                Scores the finding against the hidden reference. Use another
                model family than the model under test.
              </p>
              {judgeModel && missingKeys[judgeModel]?.length ? (
                <p role="alert" className="text-gruvbox-yellow mt-1 text-xs">
                  Key missing: {missingKeys[judgeModel].join(", ")}; the judge
                  cannot score the finding without it.
                </p>
              ) : null}
            </div>
            <div>
              <label htmlFor="judge-budget" className={labelClass}>
                Judge budget (USD)
              </label>
              <input
                id="judge-budget"
                type="number"
                min={0.01}
                step={0.05}
                value={Number.isNaN(judgeBudget) ? "" : judgeBudget}
                onChange={(e) => onJudgeBudgetChange(e.target.valueAsNumber)}
                aria-invalid={!isValidJudgeBudget(judgeBudget)}
                className={`${fieldClass} w-full`}
              />
              {!isValidJudgeBudget(judgeBudget) && (
                <p className="text-gruvbox-red mt-1 text-xs">
                  Enter an amount above 0.
                </p>
              )}
            </div>
          </div>
        )}
    </div>
  )
}
