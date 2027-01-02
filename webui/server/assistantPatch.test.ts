import { afterAll, beforeAll, beforeEach, expect, test } from "bun:test"
import {
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs"
import { join } from "node:path"
import { debugPresets, whyHeldBack } from "../src/lib/debugPresets"
import { ASSISTANT_PATCH_FILE } from "../src/lib/referencePatch"
import { stopAssistants } from "./assistantServer"
import { sendMessage } from "./opencode"
import { RESULTS_LABEL } from "./reference"
import { refreshRuns } from "./runner"
import {
  createFakes,
  fakeAssistant,
  runJson,
  setState,
  type Fakes,
  type FakeState,
} from "./testing"

const PATCH = `diff --git a/parse.c b/parse.c
--- a/parse.c
+++ b/parse.c
@@ -1,2 +1,3 @@
 int parse(int n) {
+  if (n < 0) return -1;
 
`
const COMPARE = `Compare the changes with ${ASSISTANT_PATCH_FILE}.`

let fakes: Fakes
let assistant: ReturnType<typeof fakeAssistant>
const savedEnv: Record<string, string | undefined> = {}
/** The prompts that reached OpenCode */
let prompts: string[] = []
/** The run's directory on the host, and the results directory in its container */
let runDir: string
let resultsDir: string
/** The patch file in the assistant's home */
let stored: string

beforeAll(() => {
  fakes = createFakes()
  assistant = fakeAssistant(fakes, async (req) => {
    if (new URL(req.url).pathname.endsWith("/message")) {
      const { parts } = (await req.json()) as { parts: { text: string }[] }
      prompts.push(parts[0].text)
    }
    return Response.json({ id: "ses_a", permission: [] })
  })
  for (const [key, value] of Object.entries({
    ...fakes.env,
    ...assistant.env,
  })) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
  runDir = join(fakes.dir, "run")
  resultsDir = join(fakes.dir, "results")
  stored = join(fakes.runnerDir, "home", "reference.patch")
  mkdirSync(runDir)
  mkdirSync(resultsDir)
  writeFileSync(join(runDir, "reference.patch"), PATCH)
})

beforeEach(() => {
  prompts = []
  rmSync(stored, { force: true })
  rmSync(join(resultsDir, "result.json"), { force: true })
  setProcesses(["S (sleeping)", 0, 1])
  setRun()
})

afterAll(async () => {
  await stopAssistants()
  assistant.stop()
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(fakes.dir, { recursive: true, force: true })
})

/** The run with the assistant, and what else its container's state is */
function setRun(more: Partial<FakeState> = {}) {
  const state = assistant.state("run-patch")
  setState(fakes, {
    ...state,
    runs: [
      runJson("run-patch", {
        labels: {
          "ssebench.webui": "true",
          "ssebench.run-id": "run-patch",
          [RESULTS_LABEL]: runDir,
        },
      }),
    ],
    env: {
      "run-patch": { ...state.env!["run-patch"], SSE_RESULTS: resultsDir },
    },
    ...more,
  })
  refreshRuns()
}

/** The container's processes: the state, the uid and the number of threads */
function setProcesses(...processes: [string, number, number][]) {
  const proc = join(fakes.runnerDir, "proc")
  rmSync(proc, { recursive: true, force: true })
  processes.forEach(([state, uid, threads], index) => {
    const pid = String(index + 1)
    mkdirSync(join(proc, pid), { recursive: true })
    writeFileSync(
      join(proc, pid, "status"),
      [
        "Name:\tnode",
        "Umask:\t0022",
        `State:\t${state}`,
        `Pid:\t${pid}`,
        `Uid:\t${[uid, uid, uid, uid].join("\t")}`,
        `Gid:\t${[uid, uid, uid, uid].join("\t")}`,
        "Groups:\t ",
        `Threads:\t${threads}`,
        "SigQ:\t0/127198",
        "",
      ].join("\n")
    )
  })
}

const grade = () => writeFileSync(join(resultsDir, "result.json"), "{}")
const send = (message: string) => sendMessage("run-patch", "ses_a", message)

/** Expects that no message gets the patch to the assistant */
async function expectHeldBack(reason: RegExp) {
  for (const message of [COMPARE, `The fix:\n${PATCH}\nCompare.`]) {
    const { data, status } = await send(message)
    expect(status).toBe(409)
    expect((data as { error: string }).error).toMatch(reason)
  }
  expect(prompts).toEqual([])
  expect(existsSync(stored)).toBe(false)
}

test("the assistant gets no reference patch before the run is graded", async () => {
  await expectHeldBack(/only when the run is graded/)
  // An evaluator that failed can leave an empty file
  writeFileSync(join(resultsDir, "result.json"), "")
  await expectHeldBack(/only when the run is graded/)
  expect((await send("What did the agent change?")).status).toBe(200)
  expect(prompts).toEqual(["What did the agent change?"])
})

test("nor while something runs as the agent in a container kept after the grade", async () => {
  grade()
  const init: [string, number, number] = ["S (sleeping)", 0, 1]
  for (const uid of [1000, 999]) {
    setProcesses(init, ["S (sleeping)", uid, 1], init)
    await expectHeldBack(/still runs as the agent/)
    // Its first thread has ended, and others run on
    setProcesses(init, ["Z (zombie)", uid, 2], init)
    await expectHeldBack(/still runs as the agent/)
  }
})

test("nor when the container does not say how far the run is", async () => {
  grade()
  await send("Start the assistant.")
  prompts = []
  setRun({ supports_exec: false })
  await expectHeldBack(/only when the run is graded/)
})

test("after that it gets the patch as a file that only it can read", async () => {
  grade()
  // What has ended, and waits for its parent, holds nothing back
  setProcesses(
    ["S (sleeping)", 0, 4],
    ["Z (zombie)", 1000, 1],
    ["Z (zombie)", 999, 1]
  )
  expect((await send(COMPARE)).status).toBe(200)
  expect(prompts).toEqual([COMPARE])
  expect(readFileSync(stored, "utf-8")).toBe(PATCH)
  expect(statSync(stored).mode & 0o777).toBe(0o600)
  // Whoever runs in the container can read the arguments of a command there
  expect(readFileSync(fakes.callsLog, "utf-8")).not.toContain("n < 0")
})

test("a run without a reference patch says so", async () => {
  grade()
  rmSync(join(runDir, "reference.patch"))
  try {
    const { data, status } = await send(COMPARE)
    expect(status).toBe(409)
    expect(data).toEqual({ error: "This run has no reference patch." })
  } finally {
    writeFileSync(join(runDir, "reference.patch"), PATCH)
  }
})

test("the page's prompts need the file exactly when they say so, and wait for the grade", () => {
  const context = {
    sourceDir: "/src/x",
    groundTruthAvailable: true,
    isGraded: false,
    projectId: "x",
    language: "c",
  }
  for (const preset of debugPresets) {
    const needsPatch = preset.requiresGroundTruth ?? false
    expect(preset.template(context).includes(ASSISTANT_PATCH_FILE)).toBe(
      needsPatch
    )
    expect(whyHeldBack(preset, context) !== null).toBe(needsPatch)
    expect(whyHeldBack(preset, { ...context, isGraded: true })).toBeNull()
  }
})
