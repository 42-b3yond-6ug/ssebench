import {
  afterAll,
  afterEach,
  describe,
  expect,
  setDefaultTimeout,
  spyOn,
  test,
} from "bun:test"
import {
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs"
import { join } from "node:path"
import { createFakes, invocations, runJson, setState, until } from "./testing"

// Longer than the deadline of until(), so that it is the one to report
setDefaultTimeout(30_000)

// launch.ts reads its paths at import time, and spawns the CLI with the
// environment of the moment, so the fakes stay in place until the end.
const fakes = createFakes()
const savedEnv = { ...process.env }
const events = join(fakes.runnerDir, "events.log")
const done = join(fakes.runnerDir, "done")
const mode = join(fakes.runnerDir, "run.mode")
Object.assign(process.env, fakes.env, {
  SSEBENCH_CATALOG: "http://catalog.invalid",
})
const {
  buildLaunchArgs,
  clearLaunchEntry,
  clearAllLaunches,
  findRunContainer,
  forgetRunOptions,
  getAgentSettings,
  getLaunchOutput,
  getLaunchStatus,
  getLocalTasks,
  getPlugins,
  getRunOptions,
  parseRunHelp,
  launchTask,
  subscribeToLaunch,
  unsubscribeFromLaunch,
  validateLaunchConfig,
} = await import("./launch")
const { refreshRuns } = await import("./runner")

afterAll(() => {
  process.env = savedEnv
  rmSync(fakes.dir, { recursive: true, force: true })
})

const valid = {
  task: "demo-task-1",
  model: "test-model",
  agent: "dummy",
  mode: "sandbox",
  source: "local",
}

describe("validateLaunchConfig", () => {
  test("accepts a request for listed items", () => {
    const result = validateLaunchConfig({
      ...valid,
      timeout: 600,
      difficulty: 0,
    })
    expect(result).toEqual({
      ok: true,
      config: { ...valid, timeout: 600, difficulty: 0 } as never,
    })
  })

  test("accepts remote task IDs that are plain identifiers", () => {
    const result = validateLaunchConfig({
      ...valid,
      source: "remote",
      task: "generic-c-jq-jq_gh_3196",
    })
    expect(result.ok).toBe(true)
  })

  const payload = "x; touch /tmp/pwned"
  test.each([
    ["task", payload],
    ["task", "../../etc"],
    ["task", "--local=/"],
    ["task", "unknown-local-task"],
    ["model", payload],
    ["model", "--catalog=http://evil.example"],
    ["agent", payload],
    ["agent", "../agents"],
    ["mode", "sandbox --privileged"],
    ["source", "local; id"],
    ["timeout", "600; id"],
    ["timeout", -1],
    ["timeout", 1.5],
    ["difficulty", 5],
    ["difficulty", "2"],
  ])("rejects %s = %p", (field, value) => {
    expect(validateLaunchConfig({ ...valid, [field]: value }).ok).toBe(false)
  })

  test("the reference agent needs no model and ignores one", () => {
    const rest: Partial<typeof valid> = { ...valid }
    delete rest.model
    expect(validateLaunchConfig({ ...rest, agent: "reference" })).toEqual({
      ok: true,
      config: { ...rest, agent: "reference" } as never,
    })
    const withModel = validateLaunchConfig({
      ...valid,
      agent: "reference",
      model: "not-a-model",
    })
    expect(withModel.ok && withModel.config.model).toBeFalsy()
  })

  test("every other agent needs a listed model", () => {
    const rest: Partial<typeof valid> = { ...valid }
    delete rest.model
    expect(validateLaunchConfig(rest).ok).toBe(false)
  })

  test("accepts egress and known plugins for sandbox runs", () => {
    const result = validateLaunchConfig({
      ...valid,
      egress: "open",
      plugins: ["oracle", "oracle", "artifact"],
    })
    expect(result).toEqual({
      ok: true,
      config: {
        ...valid,
        egress: "open",
        plugins: ["oracle", "artifact"],
      } as never,
    })
  })

  test.each([
    ["egress", "everywhere"],
    ["egress", 1],
    ["plugins", "oracle"],
    ["plugins", ["nope"]],
    ["plugins", ["--flag"]],
    ["plugins", [1]],
  ])("rejects %s = %p", (field, value) => {
    expect(validateLaunchConfig({ ...valid, [field]: value }).ok).toBe(false)
  })

  test("rejects plugins in sidecar mode", () => {
    expect(
      validateLaunchConfig({ ...valid, mode: "sidecar", plugins: ["oracle"] })
        .ok
    ).toBe(false)
    expect(
      validateLaunchConfig({ ...valid, mode: "sidecar", plugins: [] }).ok
    ).toBe(true)
  })

  test("rejects remote payloads", () => {
    for (const task of [payload, "$(id)", "a/b", "-x"]) {
      expect(
        validateLaunchConfig({ ...valid, source: "remote", task }).ok
      ).toBe(false)
    }
  })

  test("rejects missing fields and non-objects", () => {
    expect(validateLaunchConfig({ ...valid, task: "" }).ok).toBe(false)
    expect(validateLaunchConfig(null).ok).toBe(false)
    expect(validateLaunchConfig("task").ok).toBe(false)
  })
})

describe("buildLaunchArgs", () => {
  test("binds every value to its option", () => {
    expect(
      buildLaunchArgs(
        {
          task: "demo-task-1",
          model: "test-model",
          agent: "dummy",
          mode: "sandbox",
          source: "local",
          timeout: 600,
          difficulty: 2,
          egress: "open",
          plugins: ["artifact", "oracle"],
        },
        "run-1"
      )
    ).toEqual([
      "run",
      "--model=test-model",
      "--agent=dummy",
      "--task=demo-task-1",
      "--mode=sandbox",
      "--run-id=run-1",
      "--keep-container",
      `--local=${fakes.env.SSEBENCH_LOCAL_TASKS}`,
      "--timeout=600",
      "--difficulty=2",
      "--egress=open",
      "--plugin=artifact",
      "--plugin=oracle",
    ])
  })

  test("passes no model for the reference agent", () => {
    const args = buildLaunchArgs(
      { task: "t", agent: "reference", mode: "sandbox", source: "local" },
      "run-2"
    )
    expect(args.some((a) => a.startsWith("--model"))).toBe(false)
    expect(args).toContain("--run-id=run-2")
  })

  test("hands catalog tasks the catalog the server lists", () => {
    expect(
      buildLaunchArgs(
        {
          task: "gjson-196-bf4efcb",
          model: "test-model",
          agent: "dummy",
          mode: "sandbox",
          source: "remote",
        },
        "run-3"
      )
    ).toContain("--catalog=http://catalog.invalid")
  })
})

describe("getPlugins", () => {
  test("lists the plugins of plugins.yaml with their defaults", () => {
    expect(getPlugins()).toEqual([
      { name: "artifact", enabled: false, hook: "after-grading", llm: false },
      { name: "oracle", enabled: true, hook: "after-grading", llm: true },
    ])
  })
})

/** The runs the backend lists */
function backendHas(...ids: string[]) {
  setState(fakes, { runs: ids.map((id) => runJson(id)) })
}

const request = {
  task: "demo-task-1",
  model: "test-model",
  agent: "dummy",
  mode: "sandbox" as const,
  source: "local" as const,
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

describe("launch tracking", () => {
  afterEach(async () => {
    // Let every fake CLI end by itself before the next test reads the events
    writeFileSync(done, "")
    await until(
      "every fake CLI to end",
      () => count("finished") + count("terminated") === count("started")
    )
    clearAllLaunches()
    rmSync(done, { force: true })
    rmSync(events, { force: true })
    rmSync(mode, { force: true })
    backendHas()
  })

  /** `ssebench run` that keeps running, as with --keep-container, until the test creates `done` */
  function useLongRunningCli() {
    writeFileSync(mode, "hang")
    rmSync(done, { force: true })
    writeFileSync(events, "")
  }

  const eventLog = () =>
    existsSync(events)
      ? readFileSync(events, "utf-8").split("\n").filter(Boolean)
      : []
  const count = (event: string) => eventLog().filter((e) => e === event).length

  /** A launch whose CLI is up, so that a signal sent to it is recorded */
  async function launchHanging() {
    const before = count("started")
    const launch = await launchTask(request)
    await until("the fake CLI to start", () => count("started") > before)
    return launch
  }

  /** The launch once it is no longer waiting for its container */
  async function settled(id: string) {
    await until(
      "the launch to settle",
      () => getLaunchStatus(id)?.status !== "launching"
    )
    return getLaunchStatus(id)
  }

  test("two launches of the same task each track their own container", async () => {
    useLongRunningCli()
    const first = await launchHanging()
    const second = await launchHanging()
    // Runs of the same task that are not these launches' come first
    setState(fakes, {
      runs: [
        runJson("someone-elses-run"),
        runJson("an-old-run", { state: "exited" }),
        runJson(second.launch_id),
        runJson(first.launch_id),
      ],
    })

    expect(await findRunContainer(first.launch_id)).toBe(true)
    expect(await findRunContainer(second.launch_id)).toBe(true)

    expect(getLaunchStatus(first.launch_id)).toMatchObject({
      status: "running",
      containerId: first.launch_id,
    })
    expect(getLaunchStatus(second.launch_id)).toMatchObject({
      status: "running",
      containerId: second.launch_id,
    })
  })

  test("pending launches share one look at the backend", async () => {
    useLongRunningCli()
    const page = { send: () => {} } as never
    subscribeToLaunch(page)
    for (let i = 0; i < 3; i++) await launchTask(request)
    const listings = async () =>
      (await invocations(fakes.callsLog)).filter((argv) => argv[1] === "list")
        .length
    const before = await listings()
    const deadline = Date.now() + 20_000
    while ((await listings()) === before && Date.now() < deadline) {
      await sleep(50)
    }
    // All three have checked by then, and check again after 2 s
    await sleep(1000)
    unsubscribeFromLaunch(page)

    expect((await listings()) - before).toBe(1)
  }, 30_000)

  test("a launch does not take a run of the same task that is not its own", async () => {
    useLongRunningCli()
    const launch = await launchHanging()
    backendHas("someone-elses-run")

    expect(await findRunContainer(launch.launch_id)).toBe(false)
    expect(getLaunchStatus(launch.launch_id)?.status).toBe("launching")
  })

  test("clearing a launch whose container exists leaves the CLI running to the end", async () => {
    useLongRunningCli()
    const launch = await launchHanging()
    backendHas(launch.launch_id)
    expect(await findRunContainer(launch.launch_id)).toBe(true)

    clearLaunchEntry(launch.launch_id)
    expect(getLaunchStatus(launch.launch_id)).toBeNull()
    // Nothing would tell of a kill that comes a moment later
    await sleep(300)
    expect(eventLog()).toEqual(["started"])

    writeFileSync(done, "")
    await until("the CLI to end", () => eventLog().length > 1)
    expect(eventLog()).toEqual(["started", "finished"])
  })

  test("a launch that no page watches runs once its container exists, and outlives its entry", async () => {
    useLongRunningCli()
    const launch = await launchTask(request)
    backendHas(launch.launch_id)
    await until(
      "the launch to run",
      () => getLaunchStatus(launch.launch_id)?.status === "running"
    )

    clearLaunchEntry(launch.launch_id)
    writeFileSync(done, "")
    await until("the CLI to end", () => eventLog().length > 1)
    expect(eventLog()).toEqual(["started", "finished"])
  })

  test("clearing a launch that has no container yet stops the CLI", async () => {
    useLongRunningCli()
    const launch = await launchHanging()

    clearLaunchEntry(launch.launch_id)

    await until("the CLI to end", () => eventLog().length > 1)
    expect(eventLog()).toEqual(["started", "terminated"])
  })

  test("a CLI that ends without a container fails the launch", async () => {
    writeFileSync(mode, "exit:0")
    const launch = await launchTask(request)

    expect(await settled(launch.launch_id)).toMatchObject({
      status: "failed",
      error: "The run ended without starting a container",
    })
  })

  test("a CLI that ends after its container appeared still finds it", async () => {
    useLongRunningCli()
    const launch = await launchHanging()
    backendHas(launch.launch_id)
    writeFileSync(done, "")

    expect(await settled(launch.launch_id)).toMatchObject({
      status: "running",
      containerId: launch.launch_id,
    })
  })

  test("a page that connects first gets the launches there are, then each one's state", async () => {
    useLongRunningCli()
    const { launch_id } = await launchTask(request)
    const sent: { type: string }[] = []
    const page = {
      send: (message: string) => sent.push(JSON.parse(message)),
    } as unknown as Parameters<typeof subscribeToLaunch>[0]

    subscribeToLaunch(page)
    unsubscribeFromLaunch(page)

    expect(sent[0]).toEqual({
      type: "snapshot",
      launch_ids: [launch_id],
    } as never)
    expect(sent[1]).toMatchObject({ type: "status", launch_id })
  })

  test("a failing CLI fails the launch with its exit code", async () => {
    writeFileSync(mode, "exit:3")
    const launch = await launchTask(request)

    expect(await settled(launch.launch_id)).toMatchObject({
      status: "failed",
      error: "Process exited with code 3",
    })
  })

  test("a line of the CLI's output stays whole, however it arrives", async () => {
    writeFileSync(mode, "pieces")
    const launch = await launchTask(request)
    await until("the last line", () =>
      getLaunchOutput(launch.launch_id).includes("last")
    )

    expect(getLaunchOutput(launch.launch_id)).toEqual([
      "hello world",
      "size \u2500 ok",
      "last",
    ])
  })

  test("the output of a cleared launch still goes to the server's log", async () => {
    writeFileSync(mode, "chatty")
    const log = spyOn(console, "log").mockImplementation(() => {})
    try {
      const { launch_id } = await launchTask(request)
      backendHas(launch_id)
      expect(await findRunContainer(launch_id)).toBe(true)
      clearLaunchEntry(launch_id)
      log.mockClear()
      await until("the output of the cleared launch", () =>
        log.mock.calls.some(([m]) => m === `[launch:${launch_id}] working`)
      )
    } finally {
      log.mockRestore()
    }
  })

  test("a launch goes on to its end when the server stops", async () => {
    writeFileSync(mode, "chatty")
    const server = Bun.spawn({
      cmd: [
        process.execPath,
        "-e",
        `const { launchTask, getLaunchOutput } = await import(${JSON.stringify(join(import.meta.dir, "launch.ts"))})
        const { launch_id } = await launchTask(${JSON.stringify(request)})
        while (!getLaunchOutput(launch_id).length) await Bun.sleep(20)
        process.exit(0)`,
      ],
      env: process.env,
      stdout: "ignore",
      stderr: "inherit",
    })
    expect(await server.exited).toBe(0)
    // Time for it to print while nobody reads
    await sleep(300)

    writeFileSync(done, "")
    await until("the CLI to end", () => eventLog().length > 1)
    expect(eventLog()).toEqual(["started", "finished"])
  })
})

// =============================================================================
// Task kinds, hint levels, the judge and agent settings
// =============================================================================

const repo = fakes.env.SSEBENCH_PATH
const datasetDir = fakes.env.SSEBENCH_LOCAL_TASKS

/** A local task whose config declares `config` */
function writeTask(id: string, config: string) {
  mkdirSync(join(datasetDir, id, "sse"), { recursive: true })
  writeFileSync(join(datasetDir, id, "sse", "config.yaml"), config)
}

writeTask(
  "kinds-task",
  [
    "id: kinds-task",
    "project: demo",
    "language: typescript",
    "kinds: [repair, detect]",
    "hints: hints.yaml",
    "",
  ].join("\n")
)
writeFileSync(
  join(repo, "agents", "dummy", "agent.yaml"),
  [
    "name: dummy",
    "settings:",
    "  - name: MAX_CALLS",
    "    type: integer",
    "    minimum: 1",
    "    maximum: 100",
    "    description: >-",
    "      The most model calls.",
    "  - name: lower_case",
    "    type: integer",
    "  - name: TEMPERATURE",
    "    type: number",
    "    exclusive_minimum: 0",
    "",
  ].join("\n")
)

const kindsTask = { ...valid, task: "kinds-task" }
const noOptions = {
  taskKind: false,
  judge: false,
  detectGrader: false,
  hintLevel: false,
  agentSetting: false,
}

describe("local tasks and agent settings", () => {
  test("read the kinds, hint levels, language and project from the task config", () => {
    const tasks = getLocalTasks()
    expect(tasks.find((t) => t.id === "kinds-task")).toEqual({
      id: "kinds-task",
      language: "typescript",
      project: "demo",
      kinds: ["repair", "detect"],
      hint_levels: [0, 1, 2, 3, 4, 5],
    })
    // A task without a config, or without these keys, is a repair task with levels 0 and 5
    expect(tasks.find((t) => t.id === "demo-task-1")).toMatchObject({
      kinds: ["repair"],
      hint_levels: [0, 5],
    })
  })

  test("read the settings each agent declares, leaving out malformed ones", () => {
    expect(getAgentSettings()).toEqual({
      dummy: [
        {
          name: "MAX_CALLS",
          type: "integer",
          description: "The most model calls.",
          minimum: 1,
          maximum: 100,
        },
        { name: "TEMPERATURE", type: "number", exclusive_minimum: 0 },
      ],
    })
  })
})

describe("validateLaunchConfig: kinds, hint levels, judge and settings", () => {
  test("passes on what the task declares and the CLI offers", () => {
    const result = validateLaunchConfig({
      ...kindsTask,
      taskKind: "detect",
      hintLevel: 2,
      detectGrader: "judge",
      judgeModel: "test-model",
      judgeBudget: 0.25,
      agentSettings: { MAX_CALLS: 40, TEMPERATURE: 0.5 },
    })
    expect(result).toEqual({
      ok: true,
      config: {
        ...kindsTask,
        taskKind: "detect",
        hintLevel: 2,
        detectGrader: "judge",
        judgeModel: "test-model",
        judgeBudget: 0.25,
        agentSettings: { MAX_CALLS: 40, TEMPERATURE: 0.5 },
      } as never,
    })
  })

  test("leaves out the defaults, so they need no option", () => {
    const result = validateLaunchConfig(
      { ...kindsTask, taskKind: "repair", hintLevel: 5, agentSettings: {} },
      noOptions
    )
    expect(result).toEqual({ ok: true, config: kindsTask as never })
    const located = validateLaunchConfig({
      ...kindsTask,
      taskKind: "detect",
      detectGrader: "vulngym",
    })
    expect(located).toEqual({
      ok: true,
      config: { ...kindsTask, taskKind: "detect" } as never,
    })
  })

  test("takes a judge without --detect-grader from a CLI that judges every detect run", () => {
    const older = { ...noOptions, taskKind: true, judge: true }
    const judged = {
      ...kindsTask,
      taskKind: "detect",
      judgeModel: "test-model",
    }
    expect(validateLaunchConfig(judged, older).ok).toBe(true)
    expect(validateLaunchConfig(judged).ok).toBe(false)
  })

  test.each([
    ["a kind the task does not declare", { taskKind: "exploit" }],
    ["an unknown kind", { taskKind: "fuzz" }],
    [
      "a level the task does not support",
      { task: "demo-task-1", hintLevel: 2 },
    ],
    ["a level out of range", { hintLevel: 6 }],
    ["a level that is not a number", { hintLevel: "2" }],
    ["a judge outside detect", { judgeModel: "test-model" }],
    ["a judge budget outside detect", { judgeBudget: 1 }],
    [
      "an unknown judge model",
      { taskKind: "detect", detectGrader: "judge", judgeModel: "x; id" },
    ],
    [
      "a judge budget of 0",
      { taskKind: "detect", detectGrader: "judge", judgeBudget: 0 },
    ],
    [
      "a judge budget as text with the judge grader",
      { taskKind: "detect", detectGrader: "judge", judgeBudget: "1" },
    ],
    ["an unknown grader", { taskKind: "detect", detectGrader: "llm" }],
    ["a grader outside detect", { detectGrader: "judge" }],
    ["an undeclared setting", { agentSettings: { OTHER: 1 } }],
    ["a setting below its minimum", { agentSettings: { MAX_CALLS: 0 } }],
    ["a setting above its maximum", { agentSettings: { MAX_CALLS: 101 } }],
    ["a fraction for an integer", { agentSettings: { MAX_CALLS: 1.5 } }],
    ["a setting as text", { agentSettings: { MAX_CALLS: "5; id" } }],
    ["the exclusive minimum", { agentSettings: { TEMPERATURE: 0 } }],
    ["settings as a list", { agentSettings: ["MAX_CALLS=1"] }],
  ])("rejects %s", (_, change) => {
    expect(validateLaunchConfig({ ...kindsTask, ...change }).ok).toBe(false)
  })

  test("rejects a remote task's kind only when it is malformed: the CLI checks the rest", () => {
    const remote = { ...valid, source: "remote", task: "generic-1" }
    expect(validateLaunchConfig({ ...remote, taskKind: "exploit" }).ok).toBe(
      true
    )
    expect(validateLaunchConfig({ ...remote, hintLevel: 3 }).ok).toBe(true)
    expect(validateLaunchConfig({ ...remote, taskKind: "--x" }).ok).toBe(false)
  })

  test.each([
    ["taskKind", { taskKind: "detect" }],
    [
      "judge",
      { taskKind: "detect", detectGrader: "judge", judgeModel: "test-model" },
    ],
    ["detectGrader", { taskKind: "detect", detectGrader: "judge" }],
    ["hintLevel", { hintLevel: 0 }],
    ["agentSetting", { agentSettings: { MAX_CALLS: 3 } }],
  ])("rejects what the CLI lacks: %s", (option, change) => {
    const offered = {
      ...noOptions,
      taskKind: true,
      detectGrader: true,
      [option]: false,
    }
    expect(validateLaunchConfig({ ...kindsTask, ...change }, offered).ok).toBe(
      false
    )
    expect(
      validateLaunchConfig(
        { ...kindsTask, ...change },
        {
          ...offered,
          [option]: true,
        }
      ).ok
    ).toBe(true)
  })
})

describe("buildLaunchArgs: kinds, hint levels, judge and settings", () => {
  test("binds each to its option", () => {
    const args = buildLaunchArgs(
      {
        ...(kindsTask as { task: string; agent: string }),
        mode: "sandbox",
        source: "local",
        taskKind: "detect",
        hintLevel: 0,
        detectGrader: "judge",
        judgeModel: "test-model",
        judgeBudget: 0.25,
        agentSettings: { MAX_CALLS: 40 },
      },
      "run-3"
    )
    expect(args.slice(-6)).toEqual([
      "--task-kind=detect",
      "--hint-level=0",
      "--detect-grader=judge",
      "--judge-model=test-model",
      "--judge-budget=0.25",
      "--agent-setting=MAX_CALLS=40",
    ])
  })
})

describe("parseRunHelp", () => {
  test("finds the options the CLI's help lists", () => {
    expect(parseRunHelp("usage: ssebench run [--difficulty LEVEL]")).toEqual(
      noOptions
    )
    expect(
      parseRunHelp(
        "  --task-kind KIND\n  --judge-model MODEL\n  --judge-budget USD\n"
      )
    ).toEqual({ ...noOptions, taskKind: true, judge: true })
    expect(parseRunHelp("--detect-grader GRADER")).toEqual({
      ...noOptions,
      detectGrader: true,
    })
    expect(
      parseRunHelp("--hint-level LEVEL --agent-setting NAME=VALUE")
    ).toEqual({ ...noOptions, hintLevel: true, agentSetting: true })
  })

  test("offers agent settings only on a backend that can hand them to a run", async () => {
    const help = "--agent-setting NAME=VALUE"
    for (const [supported, offered] of [
      [undefined, false],
      [false, false],
      [true, true],
    ] as const) {
      forgetRunOptions()
      setState(fakes, {
        runHelp: help,
        ...(supported === undefined
          ? {}
          : { supports_agent_settings: supported }),
      })
      refreshRuns()
      expect((await getRunOptions()).agentSetting).toBe(offered)
    }
    forgetRunOptions()
  })

  test("asks for the options and for the backend at the same time", async () => {
    forgetRunOptions()
    setState(fakes, { supports_agent_settings: true })
    refreshRuns()
    writeFileSync(fakes.callsLog, "")
    const hold = join(fakes.runnerDir, "hold.help")
    writeFileSync(hold, "")
    const options = getRunOptions()
    try {
      await until("the listing", () =>
        readFileSync(fakes.callsLog, "utf-8").includes("runs\nlist")
      )
    } finally {
      rmSync(hold)
    }
    expect((await options).agentSetting).toBe(true)
    forgetRunOptions()
  })

  test("asks the CLI once", async () => {
    forgetRunOptions()
    setState(fakes, { runHelp: "--task-kind KIND" })
    expect(await getRunOptions()).toEqual({ ...noOptions, taskKind: true })
    setState(fakes, {})
    expect(await getRunOptions()).toEqual({ ...noOptions, taskKind: true })
    forgetRunOptions()
  })
})
