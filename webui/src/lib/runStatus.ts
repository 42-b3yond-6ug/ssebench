/**
 * How a run's state is worded, for the lists.
 */

import type { DockerContainer } from "../types/container"
import { DIFFICULTY_NAMES, HINT_LEVEL_NAMES, kindName } from "./taskKinds"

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
