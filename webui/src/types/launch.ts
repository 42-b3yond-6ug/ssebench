/**
 * Launch Types - Task launcher for SSEBench WebUI
 */

import type { TaskKind } from "../lib/taskKinds"
import type { DetectGrader } from "./container"

/** A benchmark task */
export interface Task {
  id: string
  language?: string
  project?: string
  /** The task kinds it supports */
  kinds?: TaskKind[]
  /** The hint levels it supports */
  hint_levels?: number[]
}

/** Task source selection */
export type TaskSource = "local" | "remote"

/** Execution mode */
export type LaunchMode = "sandbox" | "sidecar"

/** Network egress of the run container */
export type Egress = "restricted" | "open"

/** Launch configuration submitted by user */
export interface LaunchConfig {
  task: string
  /** Absent for the reference agent, which makes no model calls */
  model?: string
  agent: string
  mode: LaunchMode
  source: TaskSource
  /** Seconds the agent may run; the CLI default when absent */
  timeout?: number
  /** 0 to 4; the CLI default when absent */
  difficulty?: number
  egress?: Egress
  /** Plugins to run instead of those plugins.yaml enables */
  plugins?: string[]
  /** `repair` when absent */
  taskKind?: TaskKind
  /** 0 to 5; 5 when absent */
  hintLevel?: number
  /** How a detect run's finding is graded; `vulngym`, the location match, when absent */
  detectGrader?: DetectGrader
  /** The model that judges a detect run's finding, with the `judge` grader */
  judgeModel?: string
  /** What the judge may spend, in US dollars; the CLI default when absent */
  judgeBudget?: number
  /** Values for the settings the agent declares, by name */
  agentSettings?: Record<string, number>
}

/** A setting an agent declares in its agent.yaml, for `ssebench run --agent-setting` */
export interface AgentSetting {
  name: string
  type: "integer" | "number"
  description?: string
  minimum?: number
  exclusive_minimum?: number
  maximum?: number
}

/** Which of the newer options of `ssebench run` the CLI offers */
export interface RunOptions {
  /** `--task-kind` */
  taskKind: boolean
  /** `--judge-model` and `--judge-budget` */
  judge: boolean
  /** `--detect-grader`; without it, the CLI judges every detect run */
  detectGrader: boolean
  /** `--hint-level` */
  hintLevel: boolean
  /** `--agent-setting` */
  agentSetting: boolean
}

/** A plugin declared in plugins.yaml */
export interface PluginInfo {
  name: string
  /** plugins.yaml runs it in every run */
  enabled: boolean
  hook: string
  llm: boolean
}

/** The CLI's `doctor --json`, as the server relays it */
export type DoctorResult =
  | {
      available: true
      report: {
        checks: {
          name: string
          status: "ok" | "warn" | "fail"
          detail: string
          fix: string
        }[]
        /** By model: the provider keys it needs, and those .env lacks */
        models: Record<string, { keys: string[]; missing: string[] }>
      }
    }
  | { available: false; error: string }

/** Launch status response from backend */
export interface LaunchStatus {
  launch_id: string
  status: "launching" | "running" | "failed"
  containerId?: string
  error?: string
  command: string
  taskId: string
  startTime: string
}

/** Launch configuration info from backend */
export interface LaunchConfigInfo {
  hasLocalBenchmarks: boolean
  catalogConfigured: boolean
  modes: LaunchMode[]
  plugins: PluginInfo[]
  runOptions: RunOptions
  /** By agent, the settings it declares; agents that declare none are left out */
  agentSettings: Record<string, AgentSetting[]>
}
