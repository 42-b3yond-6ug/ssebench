/**
 * LaunchWizard - Multi-step task launcher (Proxmox-style)
 *
 * Provides a step-by-step interface for launching benchmark tasks.
 * Supports selecting multiple tasks that are launched independently.
 * No "Logs" step — the wizard closes after launch and status is tracked
 * in the sidebar via LaunchContext.
 */

import { useState, useEffect, useCallback, useRef } from "react"
import { WizardSteps, type StepId, type StepInfo } from "./WizardSteps"
import { WizardNavigation } from "./WizardNavigation"
import { StepTask } from "./StepTask"
import { StepModel } from "./StepModel"
import { StepAgent } from "./StepAgent"
import { StepMode } from "./StepMode"
import { StepOptions } from "./StepOptions"
import { StepKind } from "./StepKind"
import {
  DEFAULT_DIFFICULTY,
  DEFAULT_EGRESS,
  DEFAULT_JUDGE_BUDGET,
  DEFAULT_TIMEOUT_MINUTES,
  isValidJudgeBudget,
  isValidTimeout,
} from "../../lib/launchOptions"
import {
  DEFAULT_HINT_LEVEL,
  DEFAULT_TASK_KIND,
  HINT_LEVEL_NAMES,
  LEVELS_WITHOUT_HINTS,
  TASK_KINDS,
  chooseAvailable,
  supportedByAll,
  type TaskKind,
} from "../../lib/taskKinds"
import { settingValues } from "../../lib/agentSettings"
import { StepReview, type StepReviewRef } from "./StepReview"
import { describeFailed, type FailedLaunch } from "../../lib/launchEach"
import type { DetectGrader } from "../../types/container"
import type {
  AgentSetting,
  TaskSource,
  LaunchMode,
  Egress,
  PluginInfo,
  DoctorResult,
  RunOptions,
  Task,
} from "../../types/launch"
import {
  fetchLaunchConfig,
  fetchLaunchModels,
  fetchLaunchAgents,
  fetchDoctor,
} from "../../lib/api"

interface LaunchWizardProps {
  /** Called after launches are fired — closes the wizard */
  onLaunch: () => void
}

/** The agent that makes no model calls */
const REFERENCE_AGENT = "reference"

/** Until the server says what the CLI offers, offer nothing new */
const NO_RUN_OPTIONS: RunOptions = {
  taskKind: false,
  judge: false,
  detectGrader: false,
  hintLevel: false,
  agentSetting: false,
}

const WIZARD_STEPS: StepInfo[] = [
  { id: "task", label: "Task" },
  { id: "kind", label: "Kind" },
  { id: "agent", label: "Agent" },
  { id: "model", label: "Model" },
  { id: "mode", label: "Mode" },
  { id: "options", label: "Options" },
  { id: "review", label: "Review" },
]

export function LaunchWizard({ onLaunch }: LaunchWizardProps) {
  // Refs
  const stepReviewRef = useRef<StepReviewRef>(null)

  // Wizard state
  const [currentStep, setCurrentStep] = useState(0)
  const [completedSteps, setCompletedSteps] = useState<Set<number>>(new Set())

  // Form state — tasks is now an array
  const [source, setSource] = useState<TaskSource>("remote")
  const [selectedTasks, setSelectedTasks] = useState<string[]>([])
  const [selectedTaskInfo, setSelectedTaskInfo] = useState<Task[]>([])
  const [selectedModel, setSelectedModel] = useState("")
  const [selectedAgent, setSelectedAgent] = useState("")
  const [selectedMode, setSelectedMode] = useState<LaunchMode>("sandbox")
  const [difficulty, setDifficulty] = useState(DEFAULT_DIFFICULTY)
  const [timeoutMinutes, setTimeoutMinutes] = useState(DEFAULT_TIMEOUT_MINUTES)
  const [egress, setEgress] = useState<Egress>(DEFAULT_EGRESS)
  // null: the plugins that plugins.yaml enables
  const [pluginChoice, setPluginChoice] = useState<string[] | null>(null)
  // What the user chose; the selected tasks may not support it
  const [kindChoice, setKindChoice] = useState<TaskKind>(DEFAULT_TASK_KIND)
  const [hintChoice, setHintChoice] = useState(DEFAULT_HINT_LEVEL)
  const [detectGrader, setDetectGrader] = useState<DetectGrader>("vulngym")
  const [judgeModel, setJudgeModel] = useState("")
  const [judgeBudget, setJudgeBudget] = useState(DEFAULT_JUDGE_BUDGET)
  // By agent, then by setting, what the user typed
  const [settingTexts, setSettingTexts] = useState<
    Record<string, Record<string, string>>
  >({})

  // Data state
  const [models, setModels] = useState<string[]>([])
  const [agents, setAgents] = useState<string[]>([])
  const [hasLocalBenchmarks, setHasLocalBenchmarks] = useState(false)
  const [catalogConfigured, setCatalogConfigured] = useState(false)
  const [plugins, setPlugins] = useState<PluginInfo[]>([])
  const [runOptions, setRunOptions] = useState<RunOptions>(NO_RUN_OPTIONS)
  const [agentSettings, setAgentSettings] = useState<
    Record<string, AgentSetting[]>
  >({})
  const [doctor, setDoctor] = useState<DoctorResult | null>(null)

  // Loading state
  const [isLoadingConfig, setIsLoadingConfig] = useState(true)
  const [configError, setConfigError] = useState<string | null>(null)
  const [configAttempt, setConfigAttempt] = useState(0)

  // Launch state
  const [isLaunching, setIsLaunching] = useState(false)
  const [launchError, setLaunchError] = useState<string | null>(null)

  // Load config on mount
  useEffect(() => {
    const loadConfig = async () => {
      try {
        const [config, modelsData, agentsData] = await Promise.all([
          fetchLaunchConfig(),
          fetchLaunchModels(),
          fetchLaunchAgents(),
        ])

        setHasLocalBenchmarks(config.hasLocalBenchmarks)
        setCatalogConfigured(config.catalogConfigured)
        if (!config.catalogConfigured) setSource("local")
        setPlugins(config.plugins ?? [])
        setRunOptions(config.runOptions ?? NO_RUN_OPTIONS)
        setAgentSettings(config.agentSettings ?? {})
        setModels(modelsData)
        setAgents(agentsData)

        // The model is the user's choice; no model is a better default than
        // an arbitrary one.
        // The last launch's agent, model and mode, while they still exist
        const last = readLastLaunch()
        setSelectedAgent(
          last?.agent && agentsData.includes(last.agent)
            ? last.agent
            : (agentsData[0] ?? "")
        )
        if (last?.model && modelsData.includes(last.model)) {
          setSelectedModel(last.model)
        }
        if (last?.mode === "sandbox" || last?.mode === "sidecar") {
          setSelectedMode(last.mode)
        }
      } catch (err) {
        setConfigError(
          err instanceof Error ? err.message : "Failed to load config"
        )
      } finally {
        setIsLoadingConfig(false)
      }
    }

    loadConfig()

    // The checks take a moment and only add warnings, so they do not hold up
    // the wizard.
    fetchDoctor()
      .then(setDoctor)
      .catch(() => setDoctor(null))
  }, [configAttempt])

  const retryConfig = () => {
    setConfigError(null)
    setIsLoadingConfig(true)
    setConfigAttempt((n) => n + 1)
  }

  const noModelNeeded = selectedAgent === REFERENCE_AGENT
  const missingKeys = Object.fromEntries(
    Object.entries(doctor?.available ? doctor.report.models : {}).map(
      ([model, keys]) => [model, keys.missing]
    )
  )
  // Sandbox runs use the selection instead of plugins.yaml's; it is only
  // sent once it differs from those.
  const defaultPlugins = plugins.filter((p) => p.enabled).map((p) => p.name)
  const selectedPlugins = pluginChoice ?? defaultPlugins
  const pluginsChanged =
    selectedMode === "sandbox" &&
    pluginChoice !== null &&
    (pluginChoice.length !== defaultPlugins.length ||
      pluginChoice.some((p) => !defaultPlugins.includes(p)))
  // `ssebench run` cannot switch off the plugins that plugins.yaml enables
  const pluginsValid = !pluginsChanged || selectedPlugins.length > 0

  // Only what every selected task supports, and the CLI takes
  const availableKinds: TaskKind[] = runOptions.taskKind
    ? supportedByAll(
        TASK_KINDS,
        selectedTaskInfo.map((t) => t.kinds ?? [DEFAULT_TASK_KIND])
      )
    : [DEFAULT_TASK_KIND]
  // Null when the selected tasks share no kind: nothing can be launched
  const taskKind = chooseAvailable(availableKinds, kindChoice)
  const availableHintLevels = runOptions.hintLevel
    ? supportedByAll(
        HINT_LEVEL_NAMES.map((_, level) => level),
        selectedTaskInfo.map((t) => t.hint_levels ?? LEVELS_WITHOUT_HINTS)
      )
    : [DEFAULT_HINT_LEVEL]
  const hintLevel =
    chooseAvailable(availableHintLevels, hintChoice) ?? DEFAULT_HINT_LEVEL
  // A CLI without --detect-grader judges every detect run
  const isDetect =
    taskKind === "detect" &&
    runOptions.judge &&
    (!runOptions.detectGrader || detectGrader === "judge")
  const judgeValid =
    !isDetect || (!!judgeModel && isValidJudgeBudget(judgeBudget))
  const declaredSettings = runOptions.agentSetting
    ? (agentSettings[selectedAgent] ?? [])
    : []
  const agentSettingValues = settingValues(
    declaredSettings,
    settingTexts[selectedAgent] ?? {}
  )
  const optionsValid =
    isValidTimeout(timeoutMinutes) &&
    pluginsValid &&
    agentSettingValues !== null

  const options = {
    ...(taskKind && taskKind !== DEFAULT_TASK_KIND ? { taskKind } : {}),
    ...(hintLevel !== DEFAULT_HINT_LEVEL ? { hintLevel } : {}),
    ...(taskKind === "detect" &&
    runOptions.detectGrader &&
    detectGrader === "judge"
      ? { detectGrader }
      : {}),
    ...(isDetect ? { judgeModel } : {}),
    ...(isDetect && judgeBudget !== DEFAULT_JUDGE_BUDGET
      ? { judgeBudget }
      : {}),
    ...(agentSettingValues && Object.keys(agentSettingValues).length > 0
      ? { agentSettings: agentSettingValues }
      : {}),
    ...(difficulty !== DEFAULT_DIFFICULTY ? { difficulty } : {}),
    ...(timeoutMinutes !== DEFAULT_TIMEOUT_MINUTES
      ? { timeout: timeoutMinutes * 60 }
      : {}),
    // Always named, because SSEBENCH_EGRESS can change what a launch without it gets.
    egress,
    ...(pluginsChanged ? { plugins: selectedPlugins } : {}),
  }

  // Validation for each step
  const isStepValid = useCallback(
    (step: number): boolean => {
      switch (WIZARD_STEPS[step]?.id) {
        case "task":
          return selectedTasks.length > 0
        case "kind":
          return taskKind !== null && judgeValid
        case "agent":
          return !!selectedAgent
        case "model":
          return noModelNeeded || !!selectedModel
        case "mode":
          return !!selectedMode
        case "options":
          return optionsValid
        case "review":
          return !!(
            selectedTasks.length > 0 &&
            taskKind !== null &&
            judgeValid &&
            selectedAgent &&
            (noModelNeeded || selectedModel) &&
            selectedMode &&
            optionsValid
          )
        default:
          return false
      }
    },
    [
      selectedTasks,
      selectedModel,
      selectedAgent,
      selectedMode,
      noModelNeeded,
      taskKind,
      judgeValid,
      optionsValid,
    ]
  )

  // Navigation handlers
  const handleNext = useCallback(() => {
    if (!isStepValid(currentStep)) return

    // Mark current step as completed
    setCompletedSteps((prev) => new Set(prev).add(currentStep))

    // Move to next step
    if (currentStep < WIZARD_STEPS.length - 1) {
      setCurrentStep(currentStep + 1)
    }
  }, [currentStep, isStepValid])

  const handleBack = useCallback(() => {
    if (currentStep > 0) {
      setCurrentStep(currentStep - 1)
    }
  }, [currentStep])

  const reviewIndex = WIZARD_STEPS.findIndex((s) => s.id === "review")
  const stepIndex = (id: StepId) => WIZARD_STEPS.findIndex((s) => s.id === id)

  const handleStepClick = useCallback((index: number) => {
    setCurrentStep(index)
  }, [])

  const handleJumpToStep = useCallback((stepId: StepId) => {
    const index = WIZARD_STEPS.findIndex((s) => s.id === stepId)
    if (index !== -1) {
      setCurrentStep(index)
    }
  }, [])

  // Launch handler for wizard navigation button
  const handleLaunchFromNavigation = useCallback(() => {
    if (isLaunching || !stepReviewRef.current) return
    setIsLaunching(true)
    setLaunchError(null)
    stepReviewRef.current.triggerLaunch()
  }, [isLaunching])

  // Called by StepReview once every launch was answered or failed
  const handleLaunched = useCallback(
    (failed: FailedLaunch[]) => {
      if (failed.length > 0) {
        // Only the refused tasks stay selected, so launching again does not
        // start the others a second time
        const ids = failed.filter((f) => !f.unanswered).map((f) => f.task)
        setLaunchError(describeFailed(failed, selectedTasks.length))
        setSelectedTasks(ids)
        setSelectedTaskInfo((prev) => prev.filter((t) => ids.includes(t.id)))
        if (ids.length === 0) setCurrentStep(0)
        setIsLaunching(false)
        return
      }
      saveLastLaunch({
        agent: selectedAgent,
        model: selectedModel,
        mode: selectedMode,
      })
      // Close wizard — status will be tracked in sidebar. Closing can take a
      // moment, in which Launch stays off.
      onLaunch()
    },
    [onLaunch, selectedTasks, selectedAgent, selectedModel, selectedMode]
  )

  // Render current step
  const renderCurrentStep = () => {
    const stepId = WIZARD_STEPS[currentStep].id

    switch (stepId) {
      case "task":
        return (
          <StepTask
            source={source}
            selectedTasks={selectedTasks}
            hasLocalBenchmarks={hasLocalBenchmarks}
            catalogConfigured={catalogConfigured}
            onSourceChange={setSource}
            onTasksChange={(ids, tasks) => {
              setSelectedTasks(ids)
              setSelectedTaskInfo(tasks)
            }}
          />
        )

      case "kind":
        return (
          <StepKind
            runOptions={runOptions}
            taskCount={selectedTasks.length}
            availableKinds={availableKinds}
            taskKind={taskKind}
            onTaskKindChange={setKindChoice}
            availableHintLevels={availableHintLevels}
            hintLevel={hintLevel}
            onHintLevelChange={setHintChoice}
            models={models}
            detectGrader={detectGrader}
            onDetectGraderChange={setDetectGrader}
            judgeModel={judgeModel}
            onJudgeModelChange={setJudgeModel}
            judgeBudget={judgeBudget}
            onJudgeBudgetChange={setJudgeBudget}
            missingKeys={missingKeys}
          />
        )

      case "agent":
        return (
          <StepAgent
            agents={agents}
            selectedAgent={selectedAgent}
            onAgentSelect={setSelectedAgent}
          />
        )

      case "model":
        return (
          <StepModel
            models={models}
            selectedModel={selectedModel}
            onModelSelect={setSelectedModel}
            noModelNeeded={noModelNeeded}
            missingKeys={missingKeys}
          />
        )

      case "mode":
        return (
          <StepMode
            selectedMode={selectedMode}
            onModeSelect={setSelectedMode}
          />
        )

      case "options":
        return (
          <StepOptions
            runOptions={runOptions}
            agent={selectedAgent}
            agentSettings={declaredSettings}
            agentSettingValues={settingTexts[selectedAgent] ?? {}}
            onAgentSettingChange={(name, value) =>
              setSettingTexts((prev) => ({
                ...prev,
                [selectedAgent]: { ...prev[selectedAgent], [name]: value },
              }))
            }
            mode={selectedMode}
            difficulty={difficulty}
            onDifficultyChange={setDifficulty}
            timeoutMinutes={timeoutMinutes}
            onTimeoutChange={setTimeoutMinutes}
            egress={egress}
            onEgressChange={setEgress}
            plugins={plugins}
            selectedPlugins={selectedPlugins}
            onPluginsChange={setPluginChoice}
          />
        )

      case "review":
        return (
          <StepReview
            ref={stepReviewRef}
            tasks={selectedTasks}
            model={noModelNeeded ? "" : selectedModel}
            modelMissingKeys={
              noModelNeeded ? [] : (missingKeys[selectedModel] ?? [])
            }
            judgeMissingKeys={isDetect ? (missingKeys[judgeModel] ?? []) : []}
            agent={selectedAgent}
            mode={selectedMode}
            source={source}
            options={options}
            onEdit={handleJumpToStep}
            onLaunched={handleLaunched}
          />
        )

      default:
        return <div>Unknown step</div>
    }
  }

  if (isLoadingConfig) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="text-fg-4 flex items-center gap-2">
          <svg className="h-5 w-5 animate-spin" fill="none" viewBox="0 0 24 24">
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
          Loading configuration...
        </div>
      </div>
    )
  }

  if (configError) {
    return (
      <div className="flex h-full items-center justify-center p-6">
        <div
          role="alert"
          className="border-gruvbox-red/40 bg-gruvbox-red/10 max-w-md rounded-lg border p-4"
        >
          <p className="text-gruvbox-red-soft font-medium">
            Cannot load the launch options
          </p>
          <p className="text-fg-3 mt-1 text-sm">
            The SSEBench server at {window.location.host} did not answer:{" "}
            {configError}
          </p>
          <button
            onClick={retryConfig}
            className="border-gruvbox-red/40 text-gruvbox-red-soft hover:bg-gruvbox-red/20 mt-3 rounded border px-3 py-1 text-sm font-medium"
          >
            Retry
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      {/* Step indicator tabs */}
      <WizardSteps
        steps={WIZARD_STEPS}
        currentStep={currentStep}
        completedSteps={completedSteps}
        onStepClick={handleStepClick}
        allowFreeNavigation={false}
        disableAllNavigation={isLaunching}
      />

      {/* Launch error banner */}
      {launchError && (
        <div className="bg-gruvbox-red/10 border-gruvbox-red/30 flex items-center gap-2 border-b px-6 py-3">
          <span role="alert" className="text-gruvbox-red text-sm">
            {launchError}
          </span>
          <button
            onClick={() => setLaunchError(null)}
            className="text-gruvbox-red/60 hover:text-gruvbox-red ml-auto text-xs"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Current step content - full height */}
      <div className="flex-1 overflow-y-auto">{renderCurrentStep()}</div>

      {/* Navigation buttons */}
      <WizardNavigation
        currentStep={currentStep}
        totalSteps={WIZARD_STEPS.length}
        isCurrentStepValid={isStepValid(currentStep)}
        isLaunching={isLaunching}
        onBack={handleBack}
        onNext={handleNext}
        onLaunch={
          WIZARD_STEPS[currentStep].id === "review"
            ? handleLaunchFromNavigation
            : undefined
        }
        launchLabel={
          selectedTasks.length === 1
            ? "Launch Task"
            : `Launch ${selectedTasks.length} Tasks`
        }
        waitingFor={WAITING_FOR[WIZARD_STEPS[currentStep]?.id]}
        summary={[
          ...(selectedTasks.length > 0 && currentStep > 0
            ? [
                {
                  title: "Task",
                  label:
                    selectedTasks.length === 1
                      ? selectedTasks[0]
                      : `${selectedTasks.length} tasks`,
                  onClick: () => handleJumpToStep("task"),
                },
              ]
            : []),
          ...(taskKind && completedSteps.has(stepIndex("kind"))
            ? [
                {
                  title: "Kind",
                  label:
                    hintLevel === DEFAULT_HINT_LEVEL
                      ? taskKind
                      : `${taskKind} · hint ${hintLevel}`,
                  onClick: () => handleJumpToStep("kind"),
                },
              ]
            : []),
          ...(selectedAgent && completedSteps.has(stepIndex("agent"))
            ? [
                {
                  title: "Agent",
                  label: selectedAgent,
                  onClick: () => handleJumpToStep("agent"),
                },
              ]
            : []),
          ...(selectedModel &&
          !noModelNeeded &&
          completedSteps.has(stepIndex("model"))
            ? [
                {
                  title: "Model",
                  label: selectedModel,
                  onClick: () => handleJumpToStep("model"),
                },
              ]
            : []),
        ]}
        fixes={[
          ...(!noModelNeeded && (missingKeys[selectedModel] ?? []).length > 0
            ? [
                {
                  label: "Change model",
                  onClick: () => handleJumpToStep("model"),
                },
              ]
            : []),
          ...(isDetect && (missingKeys[judgeModel] ?? []).length > 0
            ? [
                {
                  label: "Change judge",
                  onClick: () => handleJumpToStep("kind"),
                },
              ]
            : []),
        ]}
        onSkipToReview={
          // Every step before Review has an answer (the defaults count), so
          // there is nothing left to choose on the way
          currentStep < reviewIndex - 1 &&
          WIZARD_STEPS.every((_, i) => i >= reviewIndex || isStepValid(i))
            ? () => {
                setCompletedSteps(
                  new Set(WIZARD_STEPS.map((_, i) => i).slice(0, reviewIndex))
                )
                setCurrentStep(reviewIndex)
              }
            : undefined
        }
      />
    </div>
  )
}

/** What the last launch chose, which the next one starts from */
interface LastLaunch {
  agent?: string
  model?: string
  mode?: string
}

const LAST_LAUNCH_KEY = "ssebench-last-launch"

function readLastLaunch(): LastLaunch | null {
  try {
    const value = JSON.parse(localStorage.getItem(LAST_LAUNCH_KEY) ?? "null")
    return value && typeof value === "object" ? (value as LastLaunch) : null
  } catch {
    return null
  }
}

function saveLastLaunch(last: LastLaunch): void {
  try {
    localStorage.setItem(LAST_LAUNCH_KEY, JSON.stringify(last))
  } catch {
    // A browser that stores nothing starts each launch from the defaults
  }
}

/** What a step needs before Next works, said where Next waits */
const WAITING_FOR: Partial<Record<StepId, string>> = {
  task: "Choose one or more tasks",
  kind: "Choose a kind (and a judge for detect)",
  agent: "Choose an agent",
  model: "Choose a model",
  options: "Fix the options marked in red",
}
