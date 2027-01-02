/**
 * A stand-in for the `ssebench` CLI, for the tests: the `runs` commands answer
 * from a state file, and every invocation is recorded. Run it as
 * `bun fakeRunner.ts <args>` (tests make SSEBENCH_CLI say so).
 *
 * FAKE_RUNNER_DIR holds:
 *   state.json   { backend, supports_exec, runs, past, endpoints, logs, env }
 *   calls.log    one argument per line, `--` after each invocation
 *   run.mode     what `run` does: `exit:N` (default `exit:0`); `hang`, which
 *                notes in events.log that it started, waits for a file named
 *                `done`, and notes how it ended: `finished`, or `terminated` on
 *                SIGTERM; `chatty`, which prints until `done` is there; or
 *                `pieces`, which prints lines in pieces that end inside a word
 *                and inside a character
 *   opencode     what a run's container has for OpenCode (see fakeAssistant)
 *   proc         the /proc of a run's container, where the agent's user has the
 *                uid 1000 and the runner's 999
 *   hold         while it exists, no `runs` command answers
 *   hold.help    while it exists, `run --help` does not answer
 */

import {
  appendFileSync,
  existsSync,
  readFileSync,
  writeFileSync,
  writeSync,
} from "node:fs"
import { join } from "node:path"

const dir = process.env.FAKE_RUNNER_DIR
if (!dir) {
  console.error("FAKE_RUNNER_DIR is not set")
  process.exit(99)
}
const argv = process.argv.slice(2)

appendFileSync(join(dir, "calls.log"), argv.join("\n") + "\n--\n")

interface Run {
  run_id: string
  state: string
  [key: string]: unknown
}
interface State {
  backend: string
  supports_exec: boolean
  runs: Run[]
  past: unknown[]
  /** By port, the URL of that port of any run that is running */
  endpoints: Record<string, string>
  logs: Record<string, string[]>
  /** By run ID, the environment of its container */
  env: Record<string, Record<string, string>>
  /** What `run --help` prints; one that lists every option when absent */
  runHelp?: string
  /** Why no container has the assistant's user; every one has it when absent */
  assistantUser?: "hidden" | "missing"
  /** Left out of `runs list` when absent, as an older CLI does */
  supports_agent_settings?: boolean
}

const statePath = join(dir, "state.json")
const state = JSON.parse(readFileSync(statePath, "utf-8")) as State
const save = () => writeFileSync(statePath, JSON.stringify(state))

/** The run with the ID, else the exit status 3 that the CLI uses */
function find(id: string): Run {
  const run = state.runs.find((r) => r.run_id === id)
  if (!run) {
    console.error(`No run has the ID ${id}`)
    process.exit(3)
  }
  return run
}

const [group, command, ...rest] = argv

if (group === "run" && command === "--help") {
  while (existsSync(join(dir, "hold.help"))) await Bun.sleep(10)
  console.log(
    state.runHelp ??
      "usage: ssebench run [--task-kind KIND] [--detect-grader GRADER] [--judge-model MODEL] [--judge-budget USD] [--hint-level LEVEL] [--agent-setting NAME=VALUE]"
  )
  process.exit(0)
}

if (group === "run") {
  const mode = existsSync(join(dir, "run.mode"))
    ? readFileSync(join(dir, "run.mode"), "utf-8").trim()
    : "exit:0"
  if (mode === "hang") {
    process.on("SIGTERM", () => {
      appendFileSync(join(dir, "events.log"), "terminated\n")
      process.exit(143)
    })
    appendFileSync(join(dir, "events.log"), "started\n")
    while (!existsSync(join(dir, "done"))) await Bun.sleep(50)
    appendFileSync(join(dir, "events.log"), "finished\n")
    process.exit(0)
  }
  if (mode === "chatty") {
    appendFileSync(join(dir, "events.log"), "started\n")
    while (!existsSync(join(dir, "done"))) {
      writeSync(1, "working\n")
      await Bun.sleep(50)
    }
    appendFileSync(join(dir, "events.log"), "finished\n")
  }
  if (mode === "pieces") {
    const bytes = Buffer.from("hello world\n\nsize \u2500 ok\nlast")
    const cut = bytes.indexOf(0xe2) + 1
    for (const [start, end] of [
      [0, 6],
      [6, cut],
      [cut, bytes.length],
    ]) {
      process.stdout.write(bytes.subarray(start, end))
      await Bun.sleep(100)
    }
  }
  process.exit(Number(mode.split(":")[1] ?? 0))
}

if (group !== "runs") {
  console.error(`unexpected command: ${argv.join(" ")}`)
  process.exit(2)
}

while (existsSync(join(dir, "hold"))) await Bun.sleep(10)

const positional = rest.filter((arg) => !arg.startsWith("--"))

switch (command) {
  case "list":
    console.log(
      JSON.stringify({
        backend: state.backend,
        supports_exec: state.supports_exec,
        ...(state.supports_agent_settings === undefined
          ? {}
          : { supports_agent_settings: state.supports_agent_settings }),
        runs: state.runs,
      })
    )
    break
  case "results":
    console.log(JSON.stringify({ runs: state.past }))
    break
  case "inspect":
    console.log(JSON.stringify(find(positional[0])))
    break
  case "stop":
    find(positional[0]).state = "exited"
    save()
    break
  case "remove":
    find(positional[0])
    state.runs = state.runs.filter((r) => r.run_id !== positional[0])
    save()
    break
  case "endpoint": {
    const run = find(positional[0])
    const url = state.endpoints[positional[1]]
    if (run.state !== "running" || !url) {
      console.error(`The run ${run.run_id} is not running`)
      process.exit(1)
    }
    console.log(JSON.stringify({ url }))
    break
  }
  case "logs":
    for (const line of state.logs[find(positional[0]).run_id] ?? []) {
      console.log(line)
    }
    break
  case "exec": {
    const separator = rest.indexOf("--")
    // The run ID is the last word before `--`
    const run = find(rest[separator - 1])
    if (!state.supports_exec) {
      console.error(`The ${state.backend} backend cannot run commands in a run`)
      process.exit(1)
    }
    const words = rest.slice(separator + 1)
    if (words[0] === "/usr/local/bin/ssebench-assistant") {
      const user = rest[rest.indexOf("--user") + 1]
      if (state.assistantUser !== undefined || user !== "sse-assistant") {
        console.error(`unable to find user ${user}`)
        process.exit(126)
      }
      // The image's script, with this machine's stand-ins for what it names
      const script = readFileSync(
        join(import.meta.dir, "../../images/sandbox/assistant/start.sh"),
        "utf-8"
      )
        .replace("/usr/local/bin/opencode", join(dir, "opencode"))
        .replace("/home/sse-assistant", join(dir, "home"))
        .replace("PATH=/usr/local/sbin", `PATH=${process.env.PATH}:/usr/sbin`)
      const child = Bun.spawn({
        cmd: ["/bin/sh", "-c", script],
        env: { ...process.env, ...state.env[run.run_id] },
        stdio: ["inherit", "inherit", "inherit"],
      })
      process.exit(await child.exited)
    }
    // A script of assistantPatch.ts, with this machine's stand-ins
    if (words[0] === "/bin/sh") {
      const script = words[2]
        .replace("PATH=/usr/bin:/bin", `PATH=${process.env.PATH}`)
        .replace("/proc/", join(dir, "proc/"))
        .replace("id -u model", "echo 1000")
        .replace("id -u sse-runner", "echo 999")
      const home = (word: string) =>
        word.replace("/home/sse-assistant", join(dir, "home"))
      const child = Bun.spawn({
        cmd: ["/bin/sh", "-c", script, ...words.slice(3).map(home)],
        env: { ...process.env, ...state.env[run.run_id] },
        stdio: ["inherit", "inherit", "inherit"],
      })
      process.exit(await child.exited)
    }
    // `sh -c 'if grep ...'`: say where the assistant's user is
    if (words[0] === "sh" && words.length === 3) {
      console.log(state.assistantUser ?? "here")
      break
    }
    // `sh -c 'for name ...' sh NAME...`: print the variables asked for
    if (words[0] === "sh" && words[1] === "-c") {
      for (const name of words.slice(4)) {
        console.log(state.env[run.run_id]?.[name] ?? "")
      }
    }
    break
  }
  default:
    console.error(`unexpected command: ${argv.join(" ")}`)
    process.exit(2)
}
