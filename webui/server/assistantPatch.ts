/**
 * The reference patch for a run's assistant.
 *
 * The agent works in the same container, and whoever runs there can read the
 * arguments of every command that the assistant runs. So the patch stays out
 * of the container until the run has its grade and nothing of the agent's runs
 * there. The page knows less, and only says so earlier.
 */

import { ASSISTANT_PATCH_FILE } from "../src/lib/referencePatch"
import { localTasksPath } from "./config"
import { readReferencePatch } from "./reference"
import { containerOutput } from "./runner"
import { resolveRun } from "./runs"

/**
 * Prints `over` when the agent phase has ended for good: the run has a result,
 * and no process of the agent's user or of the runner's is left. The result
 * alone does not say so. A run whose agent could not be stopped may have one
 * too, and a container that is kept gets its users back after the grade, so
 * somebody can start the agent, or what it left behind, once more: `running`.
 *
 * A process whose first thread has ended looks like a zombie, but runs on while
 * it has other threads, so only one without them counts as dead, as in the
 * entrypoint's `statusDead`.
 *
 * Root runs this, with nothing but the shell's own commands and `id`, and not
 * through the image's PATH.
 */
const AGENT_PHASE = `
PATH=/usr/bin:/bin
[ -s "\${SSE_RESULTS:-/var/lib/ssebench/results}/result.json" ] || { echo ungraded; exit; }
agent=$(id -u model) && runner=$(id -u sse-runner) || { echo ungraded; exit; }
for status in /proc/[0-9]*/status; do
	state= uids= threads=
	while read -r key first second third fourth _; do
		case $key in
		State:) state=$first ;;
		Uid:) uids=" $first $second $third $fourth " ;;
		Threads:) threads=$first ;;
		esac
	done 2>/dev/null <"$status"
	case $uids in
	*" $agent "* | *" $runner "*)
		case $state$threads in
		[ZX][01]) ;;
		*) echo running; exit ;;
		esac
		;;
	esac
done
echo over`

/** Takes the patch on standard input, since arguments show in the process list */
const STORE_PATCH = `
PATH=/usr/bin:/bin
umask 077
cat >"$1.new" && mv "$1.new" "$1"`

/** Why a message is not sent, in words for the user */
export interface Refusal {
  error: string
  status: 409 | 503
}

/**
 * Gives the assistant the reference patch if `message` needs it.
 *
 * @returns why the message must not be sent, or null when it can be
 */
export async function provideReferencePatch(
  containerId: string,
  message: string
): Promise<Refusal | null> {
  const run = await resolveRun(containerId)
  const patch = run && readReferencePatch(run.labels, localTasksPath())
  const namesFile = message.includes(ASSISTANT_PATCH_FILE)
  // Also a patch that somebody pasted, or a page of an older version
  if (!namesFile && !(patch?.trim() && message.includes(patch.trim()))) {
    return null
  }
  if (!run || !patch) {
    return { error: "This run has no reference patch.", status: 409 }
  }

  const phase = await containerOutput(run.id, ["/bin/sh", "-c", AGENT_PHASE])
  if (phase?.trim() === "running") {
    return {
      error:
        "Something still runs as the agent in this run's container and could read the reference patch from the commands that the assistant runs. Stop it, then send the message again.",
      status: 409,
    }
  }
  if (phase?.trim() !== "over") {
    return {
      error:
        "The assistant gets the reference patch only when the run is graded. Until then the agent could read it from the commands that the assistant runs.",
      status: 409,
    }
  }
  if (!namesFile) return null
  const stored = await containerOutput(
    run.id,
    ["/bin/sh", "-c", STORE_PATCH, "sh", ASSISTANT_PATCH_FILE],
    { user: "sse-assistant", input: patch }
  )
  return stored === null
    ? {
        error: "The reference patch could not be stored for the assistant.",
        status: 503,
      }
    : null
}
