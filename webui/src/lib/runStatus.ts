/**
 * How a run's state is worded, for the lists.
 */

import type { DockerContainer } from "../types/container"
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

/** A run's task kind, hint level and difficulty level, short and long, for those it records */
export function runSettings(
  container: DockerContainer
): { short: string; long: string }[] {
  const settings: { short: string; long: string }[] = []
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
      short: `diff ${container.difficulty}`,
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
        (a.difficulty ?? 2) - (b.difficulty ?? 2)
    )
  }
  return [...groups]
}
