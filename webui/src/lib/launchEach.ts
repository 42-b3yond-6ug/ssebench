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
  if (total === 1) return refused[0].error
  const tasks = new Map<string, string[]>()
  for (const { task, error } of refused) {
    tasks.set(error, [...(tasks.get(error) ?? []), task])
  }
  const reasons = [...tasks].map(
    ([error, ids]) => `${ids.join(", ")} (${error})`
  )
  return `Started ${total - refused.length} of ${total} tasks. Not started: ${reasons.join("; ")}`
}
