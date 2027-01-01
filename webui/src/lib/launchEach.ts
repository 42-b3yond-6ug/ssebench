/**
 * Launches several tasks, each on its own, and says which did not start.
 */

export interface RefusedLaunch {
  task: string
  error: string
}

/** Launch every task at once; returns the tasks that were not launched */
export async function launchEach(
  tasks: string[],
  launch: (task: string) => Promise<unknown>
): Promise<RefusedLaunch[]> {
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
          },
        ]
      : []
  )
}

/** What to tell the user about the launches that were refused, of `total` */
export function describeRefused(
  refused: RefusedLaunch[],
  total: number
): string {
  const errors = new Map<string, string[]>()
  for (const { task, error } of refused) {
    errors.set(error, [...(errors.get(error) ?? []), task])
  }
  const reasons = [...errors].map(
    ([error, tasks]) => `${tasks.join(", ")}: ${error}`
  )
  return `Started ${total - refused.length} of ${total} tasks. Not started: ${reasons.join("; ")}`
}
