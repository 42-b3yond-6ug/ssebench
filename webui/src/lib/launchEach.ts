/**
 * Launches several tasks, and tells those the server refused from those
 * whose answer was lost.
 */

import { LaunchRefusedError } from "./api"

export interface FailedLaunch {
  task: string
  error: string
  /** No answer came, so the task may have started all the same */
  unanswered: boolean
}

/** Launch every task at once; returns the tasks not known to have started */
export async function launchEach(
  tasks: string[],
  launch: (task: string) => Promise<unknown>
): Promise<FailedLaunch[]> {
  const results = await Promise.allSettled(tasks.map((task) => launch(task)))
  return results.flatMap((result, i) =>
    result.status === "rejected"
      ? [
          {
            task: tasks[i],
            error:
              result.reason instanceof Error
                ? result.reason.message
                : "Launch failed",
            unanswered: !(result.reason instanceof LaunchRefusedError),
          },
        ]
      : []
  )
}

/** What to tell the user about the launches that failed, of `total` */
export function describeFailed(failed: FailedLaunch[], total: number): string {
  const refused = failed.filter((f) => !f.unanswered)
  const unanswered = failed.filter((f) => f.unanswered)
  if (total === 1 && refused.length === 1) return refused[0].error

  const started = total - failed.length
  return [
    ...(started > 0 || unanswered.length === 0
      ? [`Started ${started} of ${total} tasks.`]
      : []),
    ...(refused.length > 0 ? [`Not started: ${listByError(refused)}.`] : []),
    ...(unanswered.length > 0
      ? [
          `No answer for ${listByError(unanswered)}: this may have started, so check the sidebar before you launch it again.`,
        ]
      : []),
  ].join(" ")
}

/** "alpha, beta (one error); gamma (another)" */
function listByError(failed: FailedLaunch[]): string {
  const tasks = new Map<string, string[]>()
  for (const { task, error } of failed) {
    tasks.set(error, [...(tasks.get(error) ?? []), task])
  }
  return [...tasks]
    .map(([error, ids]) => `${ids.join(", ")} (${error})`)
    .join("; ")
}
