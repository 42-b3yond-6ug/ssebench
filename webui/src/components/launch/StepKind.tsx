/**
 * StepKind - What the run asks of the selected tasks (Step 2)
 *
 * A task is one vulnerability; repair, exploit and detect are what a run can
 * ask the agent to do with it, and the hint level is how much the prompt
 * tells about it. Only what every selected task supports can be chosen, and
 * an option the CLI lacks is hidden.
 */

import { Bug, ScanSearch, Wrench } from "lucide-react"
import { OptionCard } from "../modals/OptionCard"
import type { RunOptions } from "../../types/launch"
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
  exploit: "Graded on the vulnerable and the reference-patched builds",
  detect: "A finding, scored by an LLM judge against the reference",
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
  judgeModel: string
  onJudgeModelChange: (model: string) => void
  judgeBudget: number
  onJudgeBudgetChange: (usd: number) => void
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
  judgeModel,
  onJudgeModelChange,
  judgeBudget,
  onJudgeBudgetChange,
}: StepKindProps) {
  const labelClass = "text-fg mb-1 block text-sm font-medium"
  const fieldClass =
    "bg-bg-2 border-border text-fg focus:border-gruvbox-aqua focus:ring-gruvbox-aqua rounded border px-3 py-2 text-sm focus:ring-1 focus:outline-none"
  const selected = taskCount === 1 ? "the selected task" : "every selected task"

  return (
    <div className="h-full space-y-6 overflow-y-auto p-6">
      <div>
        <h2 className="text-fg mb-2 text-xl font-semibold">Task Kind</h2>
        <p className="text-fg-4 text-sm">
          What the agent does with the vulnerability, and how much the prompt
          tells about it. Only what {selected} supports can be chosen.
        </p>
      </div>

      {taskCount > 1 && availableKinds.length === 0 && (
        <p className="bg-gruvbox-red/10 text-gruvbox-red rounded p-3 text-sm">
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
              icon={<Icon className="h-10 w-10" strokeWidth={1.5} />}
              badge={
                <span className="text-fg-4 bg-bg-2 rounded px-2 py-1 text-xs">
                  {kind === "repair"
                    ? "default"
                    : offered
                      ? kind
                      : runOptions.taskKind
                        ? `not declared by ${selected}`
                        : "not offered by this ssebench"}
                </span>
              }
            />
          )
        })}
      </div>

      {taskKind === "detect" && runOptions.judge && (
        <div className="border-border-subtle space-y-3 rounded-lg border p-3">
          <div>
            <label htmlFor="judge-model" className={labelClass}>
              Judge model
            </label>
            <select
              id="judge-model"
              value={judgeModel}
              onChange={(e) => onJudgeModelChange(e.target.value)}
              aria-invalid={!judgeModel}
              className={fieldClass}
            >
              <option value="">Choose the judge&apos;s model</option>
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                  {m === RECOMMENDED_JUDGE ? " (recommended)" : ""}
                </option>
              ))}
            </select>
            <p className="text-fg-4 mt-1 text-xs">
              Scores the finding against the hidden reference, with a key of its
              own. There is no default; pick one from another model family than
              the model under test.
            </p>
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
              className={`${fieldClass} w-32`}
            />
            {!isValidJudgeBudget(judgeBudget) && (
              <p className="text-gruvbox-red mt-1 text-xs">
                Enter an amount above 0.
              </p>
            )}
          </div>
        </div>
      )}

      {runOptions.hintLevel && (
        <div>
          <label htmlFor="hint-level" className={labelClass}>
            Hint level
          </label>
          <select
            id="hint-level"
            value={hintLevel}
            onChange={(e) => onHintLevelChange(Number(e.target.value))}
            className={fieldClass}
          >
            {HINT_LEVEL_NAMES.map((name, level) => (
              <option
                key={level}
                value={level}
                disabled={!availableHintLevels.includes(level)}
              >
                {level} · {name}: {HINT_DETAILS[level]}
              </option>
            ))}
          </select>
          <p className="text-fg-4 mt-1 text-xs">
            What the prompt reveals about the vulnerability, for any kind.
            Levels 1 to 4 need a hints file, which{" "}
            {availableHintLevels.length > 2
              ? `${selected} has.`
              : taskCount === 1
                ? "the selected task does not have."
                : "not every selected task has."}
          </p>
        </div>
      )}
    </div>
  )
}
