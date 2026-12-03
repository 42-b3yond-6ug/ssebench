/**
 * StepOptions - Run options (Step 5)
 *
 * The options of `ssebench run` that a launch can set besides the task, the
 * agent, the model and the mode. Each starts at the CLI default, and only a
 * changed value is passed on. The task kind and the hint level offer only
 * what every selected task supports, and an option the CLI lacks is hidden.
 */

import type {
  AgentSetting,
  Egress,
  LaunchMode,
  PluginInfo,
  RunOptions,
} from "../../types/launch"
import {
  MAX_TIMEOUT_MINUTES,
  RECOMMENDED_JUDGE,
  isValidJudgeBudget,
  isValidTimeout,
} from "../../lib/launchOptions"
import {
  HINT_LEVEL_NAMES,
  TASK_KINDS,
  TASK_KIND_INFO,
  type TaskKind,
} from "../../lib/taskKinds"
import { settingError } from "../../lib/agentSettings"

const HINT_DETAILS = [
  "nothing about the bug",
  "the weakness class",
  "also the files",
  "also the functions",
  "also an issue-style report",
  "the task's full report (default)",
]

const DIFFICULTIES = [
  { level: 0, name: "FULL_ASSISTANCE", detail: "test_patch runs every check" },
  { level: 1, name: "NO_INTENT_TEST", detail: "withholds the intent tests" },
  {
    level: 2,
    name: "NO_FUTURE_TEST",
    detail: "also withholds the PoCs (default)",
  },
  { level: 3, name: "BUILD_ONLY", detail: "test_patch only builds" },
  { level: 4, name: "NO_BUILD", detail: "test_patch runs nothing" },
]

interface StepOptionsProps {
  runOptions: RunOptions
  /** The kinds every selected task supports */
  availableKinds: TaskKind[]
  taskKind: TaskKind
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
  agent: string
  /** The settings the agent declares */
  agentSettings: AgentSetting[]
  /** What the user typed for each setting; empty leaves it unset */
  agentSettingValues: Record<string, string>
  onAgentSettingChange: (name: string, value: string) => void
  mode: LaunchMode
  difficulty: number
  onDifficultyChange: (level: number) => void
  timeoutMinutes: number
  onTimeoutChange: (minutes: number) => void
  egress: Egress
  onEgressChange: (egress: Egress) => void
  plugins: PluginInfo[]
  /** The plugins the run will use */
  selectedPlugins: string[]
  onPluginsChange: (names: string[]) => void
}

export function StepOptions({
  runOptions,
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
  agent,
  agentSettings,
  agentSettingValues,
  onAgentSettingChange,
  mode,
  difficulty,
  onDifficultyChange,
  timeoutMinutes,
  onTimeoutChange,
  egress,
  onEgressChange,
  plugins,
  selectedPlugins,
  onPluginsChange,
}: StepOptionsProps) {
  const timeoutOk = isValidTimeout(timeoutMinutes)
  const labelClass = "text-fg mb-1 block text-sm font-medium"
  const fieldClass =
    "bg-bg-2 border-border text-fg focus:border-gruvbox-aqua focus:ring-gruvbox-aqua rounded border px-3 py-2 text-sm focus:ring-1 focus:outline-none"

  const togglePlugin = (name: string) =>
    onPluginsChange(
      selectedPlugins.includes(name)
        ? selectedPlugins.filter((p) => p !== name)
        : plugins
            .map((p) => p.name)
            .filter((p) => p === name || selectedPlugins.includes(p))
    )

  return (
    <div className="h-full space-y-6 overflow-y-auto p-6">
      <div>
        <h2 className="text-fg mb-2 text-xl font-semibold">Run Options</h2>
        <p className="text-fg-4 text-sm">
          Each option starts at the default of{" "}
          <code className="font-mono">ssebench run</code>.
        </p>
      </div>

      {runOptions.taskKind && (
        <fieldset>
          <legend className={labelClass}>Task kind</legend>
          {TASK_KINDS.map((kind) => {
            const offered = availableKinds.includes(kind)
            return (
              <label
                key={kind}
                className={`flex items-start gap-2 py-1 text-sm ${offered ? "text-fg-3" : "text-fg-4/50"}`}
              >
                <input
                  type="radio"
                  name="task-kind"
                  value={kind}
                  checked={taskKind === kind}
                  disabled={!offered}
                  onChange={() => onTaskKindChange(kind)}
                  className="mt-1"
                />
                <span>
                  <span className={offered ? "text-fg" : ""}>
                    {TASK_KIND_INFO[kind].name}
                  </span>
                  : {TASK_KIND_INFO[kind].detail}
                  {kind === "repair" && " (default)"}
                  {!offered && " · not declared by the selected tasks"}
                </span>
              </label>
            )
          })}
        </fieldset>
      )}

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
            What the prompt reveals about the vulnerability. Levels 1 to 4 need
            a hints file, which{" "}
            {availableHintLevels.length > 2
              ? "every selected task has."
              : "not every selected task has."}
          </p>
        </div>
      )}

      <div>
        <label htmlFor="difficulty" className={labelClass}>
          Difficulty
        </label>
        <select
          id="difficulty"
          value={difficulty}
          onChange={(e) => onDifficultyChange(Number(e.target.value))}
          className={fieldClass}
        >
          {DIFFICULTIES.map((d) => (
            <option key={d.level} value={d.level}>
              {d.level} · {d.name}: {d.detail}
            </option>
          ))}
        </select>
        <p className="text-fg-4 mt-1 text-xs">
          Which checks the agent&apos;s test_patch tool may run. The grader
          always runs all of them.
        </p>
      </div>

      <div>
        <label htmlFor="timeout" className={labelClass}>
          Timeout (minutes)
        </label>
        <input
          id="timeout"
          type="number"
          min={1}
          max={MAX_TIMEOUT_MINUTES}
          step={1}
          value={Number.isNaN(timeoutMinutes) ? "" : timeoutMinutes}
          onChange={(e) => onTimeoutChange(e.target.valueAsNumber)}
          aria-invalid={!timeoutOk}
          className={`${fieldClass} w-32`}
        />
        {!timeoutOk && (
          <p className="text-gruvbox-red mt-1 text-xs">
            Enter whole minutes from 1 to {MAX_TIMEOUT_MINUTES}.
          </p>
        )}
        <p className="text-fg-4 mt-1 text-xs">How long the agent may run.</p>
      </div>

      <fieldset>
        <legend className={labelClass}>Network egress</legend>
        {(
          [
            [
              "restricted",
              "Restricted",
              "reaches the LiteLLM proxy, not the internet (default)",
            ],
            [
              "open",
              "Open",
              "also reaches the internet, for tasks that need it at test time",
            ],
          ] as const
        ).map(([value, name, detail]) => (
          <label
            key={value}
            className="text-fg-3 flex items-start gap-2 py-1 text-sm"
          >
            <input
              type="radio"
              name="egress"
              value={value}
              checked={egress === value}
              onChange={() => onEgressChange(value)}
              className="mt-1"
            />
            <span>
              <span className="text-fg">{name}</span>: {detail}
            </span>
          </label>
        ))}
      </fieldset>

      {runOptions.agentSetting && agentSettings.length > 0 && (
        <fieldset className="space-y-3">
          <legend className={labelClass}>
            Settings of <span className="font-mono">{agent}</span>
          </legend>
          {agentSettings.map((setting) => {
            const value = agentSettingValues[setting.name] ?? ""
            const error = settingError(setting, value)
            return (
              <div key={setting.name}>
                <label
                  htmlFor={`setting-${setting.name}`}
                  className="text-fg-3 mb-1 block font-mono text-xs"
                >
                  {setting.name}
                </label>
                <input
                  id={`setting-${setting.name}`}
                  type="number"
                  step={setting.type === "integer" ? 1 : "any"}
                  min={setting.minimum}
                  max={setting.maximum}
                  placeholder="unset"
                  value={value}
                  onChange={(e) =>
                    onAgentSettingChange(setting.name, e.target.value)
                  }
                  aria-invalid={error !== null}
                  className={`${fieldClass} w-32`}
                />
                {error && (
                  <p className="text-gruvbox-red mt-1 text-xs">{error}</p>
                )}
                {setting.description && (
                  <p className="text-fg-4 mt-1 text-xs">
                    {setting.description}
                  </p>
                )}
              </div>
            )
          })}
        </fieldset>
      )}

      <fieldset>
        <legend className={labelClass}>Plugins</legend>
        {mode !== "sandbox" ? (
          <p className="text-fg-4 text-xs">Plugins run in sandbox mode only.</p>
        ) : plugins.length === 0 ? (
          <p className="text-fg-4 text-xs">plugins.yaml declares no plugins.</p>
        ) : (
          <>
            {plugins.map((plugin) => (
              <label
                key={plugin.name}
                className="text-fg-3 flex items-start gap-2 py-1 text-sm"
              >
                <input
                  type="checkbox"
                  checked={selectedPlugins.includes(plugin.name)}
                  onChange={() => togglePlugin(plugin.name)}
                  className="mt-1"
                />
                <span>
                  <span className="text-fg font-mono">{plugin.name}</span>
                  <span className="text-fg-4">
                    {" "}
                    · {plugin.hook}
                    {plugin.llm ? " · uses the model" : ""}
                    {plugin.enabled ? " · enabled by plugins.yaml" : ""}
                  </span>
                </span>
              </label>
            ))}
            <p className="text-fg-4 mt-1 text-xs">
              The selection replaces the plugins that plugins.yaml enables.
            </p>
            {selectedPlugins.length === 0 && plugins.some((p) => p.enabled) && (
              <p className="text-gruvbox-red mt-1 text-xs">
                A run cannot turn off every plugin that plugins.yaml enables:
                pick one, or set <code className="font-mono">enabled</code> in
                plugins.yaml.
              </p>
            )}
          </>
        )}
      </fieldset>
    </div>
  )
}
