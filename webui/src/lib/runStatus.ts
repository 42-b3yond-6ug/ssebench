/**
 * How a run's state is worded, for the lists.
 */

import type { DockerContainer } from "../types/container"
import { DEFAULT_DIFFICULTY } from "./launchOptions"
import {
  DIFFICULTY_NAMES,
  HINT_LEVEL_NAMES,
  TASK_KINDS,
  kindName,
  type TaskKind,
} from "./taskKinds"

const LABELS: Record<DockerContainer["status"], string> = {
  running: "Running",
  exited: "Exited",
  paused: "Paused",
  created: "Created",
  unknown: "Unknown",
}

/**
 * The label of a run's state. A finished run that only its results directory
 * remembers is "Finished" rather than stopped: nothing was stopped, and it
 * has no container.
 */
export function statusLabel(
  container: DockerContainer,
  exited = LABELS.exited
): string {
  if (container.source === "results") return "Finished"
  return container.status === "exited" ? exited : LABELS[container.status]
}

/** How an outcome is coloured: by grade once there is one, else by whether it is live */
export type OutcomeTone = "passed" | "failed" | "error" | "live" | "neutral"

/**
 * What a list shows of a run: its grade once it has one, else its state.
 * An exited run is only a lifecycle state, not a failure, so it is neutral.
 */
export function runOutcome(container: DockerContainer): {
  label: string
  tone: OutcomeTone
  /** What the label leaves open, for a tooltip */
  hint?: string
} {
  if (container.grade === "passed") {
    return container.needsReview
      ? {
          label: "Passed ⚑",
          tone: "passed",
          hint: "Passed, but the patch has something that a person should look at",
        }
      : { label: "Passed", tone: "passed" }
  }
  if (container.grade === "failed") return { label: "Failed", tone: "failed" }
  if (container.grade === "error") return { label: "Error", tone: "error" }
  if (container.status === "running") return { label: "Running", tone: "live" }
  return { label: statusLabel(container, "Stopped"), tone: "neutral" }
}

/** Tailwind classes of each tone: a small badge, and the dot that marks a list item */
export const OUTCOME_STYLE: Record<
  OutcomeTone,
  { badge: string; dot: string }
> = {
  passed: {
    badge:
      "bg-gruvbox-green/12 text-gruvbox-green ring-1 ring-gruvbox-green/25",
    dot: "bg-gruvbox-green",
  },
  failed: {
    badge: "bg-gruvbox-red/12 text-gruvbox-red ring-1 ring-gruvbox-red/25",
    dot: "bg-gruvbox-red",
  },
  error: {
    badge:
      "bg-gruvbox-orange/12 text-gruvbox-orange ring-1 ring-gruvbox-orange/25",
    dot: "bg-gruvbox-orange",
  },
  live: {
    badge: "bg-gruvbox-aqua/12 text-gruvbox-aqua ring-1 ring-gruvbox-aqua/25",
    dot: "bg-gruvbox-aqua animate-pulse",
  },
  neutral: {
    badge: "bg-bg-2 text-fg-3 ring-1 ring-border-subtle",
    dot: "bg-bg-4",
  },
}

/**
 * Who did the run: model and agent. A run without a model (the reference
 * agent's) is named by its agent alone, rather than by a model called "none".
 */
export function runActor(container: DockerContainer): {
  model: string | null
  agent: string
} {
  const model = container.model
  return {
    // A router prefix such as "google/" is the provider, which lists do not need
    model:
      !model || model === "none" || model === "unknown"
        ? null
        : model.slice(model.lastIndexOf("/") + 1),
    agent: container.agent,
  }
}

/**
 * A run's task kind, hint level and difficulty level, short and long, for
 * those it records. `isDefault` marks a difficulty at the default, which a
 * tight list can leave out.
 */
export function runSettings(
  container: DockerContainer
): { short: string; long: string; isDefault?: boolean }[] {
  const settings: { short: string; long: string; isDefault?: boolean }[] = []
  if (container.taskKind) {
    settings.push({
      short: container.taskKind,
      long: `Task kind: ${kindName(container.taskKind)}`,
    })
  }
  if (container.hintLevel !== undefined) {
    settings.push({
      short: `hint ${container.hintLevel}`,
      long: `Hint level ${container.hintLevel} (${HINT_LEVEL_NAMES[container.hintLevel] ?? "unknown"})`,
    })
  }
  if (container.difficulty !== undefined) {
    settings.push({
      short: `difficulty ${container.difficulty}`,
      isDefault: container.difficulty === DEFAULT_DIFFICULTY,
      long: `Difficulty ${container.difficulty} (${DIFFICULTY_NAMES[container.difficulty] ?? "unknown"})`,
    })
  }
  return settings
}

/**
 * The runs of each task, tasks in the order their first run appears, and
 * within a task by kind, then hint level, then difficulty
 */
export function groupByTask(
  containers: DockerContainer[]
): [string, DockerContainer[]][] {
  const groups = new Map<string, DockerContainer[]>()
  for (const container of containers) {
    const runs = groups.get(container.taskId) ?? []
    runs.push(container)
    groups.set(container.taskId, runs)
  }
  const kindOrder = (c: DockerContainer) =>
    TASK_KINDS.indexOf((c.taskKind ?? "repair") as TaskKind)
  for (const runs of groups.values()) {
    runs.sort(
      (a, b) =>
        kindOrder(a) - kindOrder(b) ||
        (a.hintLevel ?? 5) - (b.hintLevel ?? 5) ||
        (a.difficulty ?? 2) - (b.difficulty ?? 2) ||
        // newest first among runs that ask the same
        (b.createdAt ?? "").localeCompare(a.createdAt ?? "")
    )
  }
  return [...groups]
}
