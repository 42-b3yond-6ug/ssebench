import {
  afterAll,
  beforeAll,
  beforeEach,
  describe,
  expect,
  test,
} from "bun:test"
import {
  mkdirSync,
  mkdtempSync,
  rmSync,
  linkSync,
  symlinkSync,
  writeFileSync,
} from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import {
  listPastRuns,
  forgetPastRuns,
  parseDiffFiles,
  pastLabels,
  pastToContainer,
  readDeliverable,
  readDialog,
  readDiff,
  readGrade,
  readLogText,
  readProject,
  readReview,
  readRunFile,
  awaitsSummary,
} from "./pastRuns"
import { gradeOf } from "./results"
import { startSDKConnection, stopSDKConnection } from "./sdkWebSocket"
import { refreshRuns } from "./runner"
import {
  createFakes,
  invocations,
  pastJson,
  runJson,
  setState,
  until,
  type Fakes,
} from "./testing"

let root: string
let fakes: Fakes
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
  root = mkdtempSync(join(tmpdir(), "past-runs-"))
  fakes = createFakes()
  for (const [key, value] of Object.entries(fakes.env)) {
    savedEnv[key] = process.env[key]
    process.env[key] = value
  }
})

afterAll(() => {
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key]
    else process.env[key] = value
  }
  rmSync(root, { recursive: true, force: true })
  rmSync(fakes.dir, { recursive: true, force: true })
})

beforeEach(forgetPastRuns)

/** A run directory the way `ssebench run` leaves one */
function runDir(name: string): string {
  const dir = join(root, name)
  mkdirSync(join(dir, "archive"), { recursive: true })
  return dir
}

const DIFF = `diff --git a/gjson.go b/gjson.go
index 111..222 100644
--- a/gjson.go
+++ b/gjson.go
@@ -1,3 +1,4 @@
 keep
-old
+new
+more
diff --git a/added.txt b/added.txt
new file mode 100644
--- /dev/null
+++ b/added.txt
@@ -0,0 +1 @@
+--- looks like a header
diff --git a/gone.txt b/gone.txt
deleted file mode 100644
--- a/gone.txt
+++ /dev/null
@@ -1,2 +0,0 @@
-a
-b
diff --git a/old.txt b/new.txt
similarity index 90%
rename from old.txt
rename to new.txt
`

describe("parseDiffFiles", () => {
  test("counts lines and tells added, deleted and renamed files apart", () => {
    expect(parseDiffFiles("")).toEqual([])
    expect(parseDiffFiles(DIFF)).toEqual([
      { path: "gjson.go", status: "modified", additions: 2, deletions: 1 },
      { path: "added.txt", status: "added", additions: 1, deletions: 0 },
      { path: "gone.txt", status: "deleted", additions: 0, deletions: 2 },
      { path: "new.txt", status: "renamed", additions: 0, deletions: 0 },
    ])
  })
})

describe("readRunFile", () => {
  test("is null for a missing file and a relative directory", () => {
    const dir = runDir("missing")
    expect(readRunFile(dir, "final.patch")).toBeNull()
    expect(readRunFile("relative/dir", "final.patch")).toBeNull()
  })

  test("does not follow a link the agent planted in archive/", () => {
    const secret = join(root, "secret.jsonl")
    writeFileSync(
      secret,
      '{"seq": 1, "type": "message", "content": "secret"}\n'
    )
    const dir = runDir("linked-file")
    symlinkSync(secret, join(dir, "archive", "dialog.jsonl"))
    expect(readDialog(dir)).toBeNull()

    // or replaced archive/ itself
    const other = runDir("linked-dir")
    rmSync(join(other, "archive"), { recursive: true })
    const elsewhere = join(root, "elsewhere")
    mkdirSync(elsewhere)
    writeFileSync(join(elsewhere, "dialog.jsonl"), '{"seq": 1}\n')
    symlinkSync(elsewhere, join(other, "archive"))
    expect(readDialog(other)).toBeNull()
  })

  test("does not read something that is not a file", () => {
    const dir = runDir("odd")
    mkdirSync(join(dir, "final.patch"))
    expect(readDiff(dir)).toBeNull()
    // A device reads without an error, so only the check of the type refuses it
    expect(readRunFile("/dev", "null")).toBeNull()
  })
})

describe("readDialog", () => {
  test("returns the entries after `since`, and skips lines that are not entries", () => {
    const dir = runDir("dialog")
    writeFileSync(
      join(dir, "archive", "dialog.jsonl"),
      [
        '{"seq": 0, "type": "init"}',
        "not json",
        '{"type": "message"}',
        '{"seq": 1, "type": "message", "content": "hi"}',
        "",
        '{"seq": 2, "type": "message"}',
      ].join("\n")
    )
    expect(readDialog(dir)?.map((e) => e.seq)).toEqual([0, 1, 2])
    expect(readDialog(dir, 0)?.map((e) => e.seq)).toEqual([1, 2])
    expect(readDialog(dir, 2)).toEqual([])
  })
})

describe("readReview", () => {
  test("is unavailable when the note is missing or blank", () => {
    const dir = runDir("no-review")
    expect(readReview(dir)).toEqual({ available: false })
    writeFileSync(join(dir, "post-review.txt"), " \n")
    expect(readReview(dir)).toEqual({ available: false })
  })
})

describe("readProject and readGrade", () => {
  test("build the daemon's answers from the summary and the grade", () => {
    const reason = {
      level: "review",
      rule: "exit",
      path: "a.go",
      line: 3,
      detail: "ends or signals the process: os.Exit(0)",
    }
    const dir = runDir("summary")
    writeFileSync(
      join(dir, "summary.json"),
      JSON.stringify({
        task: {
          id: "demo-1",
          project: "demo",
          language: "go",
          source: "/src/demo",
          task_description: { crash_report: ["reports/crash.txt"] },
          files: { poc: ["pocs/poc.go"] },
          reference: ["https://example.org"],
        },
        patch_scan: {
          version: 1,
          reasons: [reason, { level: "review", rule: 1 }, "odd"],
          left_out: 0,
        },
      })
    )
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        patch_result: { status: "passed" },
        runtime_result: { agent_duration: 3 },
        config: { agent: "dummy" },
      })
    )

    expect(readProject(dir)).toEqual({
      id: "demo-1",
      project: "demo",
      language: "go",
      source: "/src/demo",
      task_description: { crash_report: ["reports/crash.txt"] },
      poc: ["pocs/poc.go"],
    })
    expect(readGrade(dir)).toEqual({
      available: true,
      patch_result: { status: "passed" },
      runtime_result: { agent_duration: 3 },
      patch_scan: { reasons: [reason] },
    } as never)
  })

  test("are null when the files are missing or are not what they should be", () => {
    const dir = runDir("damaged")
    expect(readProject(dir)).toBeNull()
    expect(readGrade(dir)).toBeNull()
    for (const content of ["", "{", "[]", '{"patch_result": 1}', '{"a": 1}']) {
      writeFileSync(join(dir, "result.json"), content)
      expect(readGrade(dir)).toBeNull()
    }
    writeFileSync(join(dir, "summary.json"), '{"task": {"project": "x"}}')
    expect(readProject(dir)).toBeNull()
  })
})

describe("readLogText", () => {
  test("joins the logs the run directory keeps", () => {
    const dir = runDir("logs")
    writeFileSync(join(dir, "agent.log"), "agent said\n")
    writeFileSync(join(dir, "evaluator.log"), "graded\n")
    writeFileSync(join(dir, "daemon.log"), "not shown\n")
    expect(readLogText(dir)).toBe(
      "==> agent.log <==\nagent said\n\n==> evaluator.log <==\ngraded\n"
    )
    expect(readLogText(runDir("no-logs"))).toBe("")
  })
})

describe("listing", () => {
  test("lists what the CLI finds, one run for each ID, the newest first", async () => {
    setState(fakes, {
      past: [
        pastJson("new", "/r/new", { started_at: "2026-02-01T00:00:00Z" }),
        pastJson("old", "/r/old", { started_at: "2026-01-01T00:00:00Z" }),
        pastJson("new", "/r/other-task/new", {
          task: "demo-task-2",
          started_at: "2026-01-15T00:00:00Z",
        }),
      ],
    })

    const runs = await listPastRuns()

    expect(runs.map((r) => [r.run_id, r.dir])).toEqual([
      ["new", "/r/new"],
      ["old", "/r/old"],
    ])
  })

  test("shows a finished run as an exited one with no container", () => {
    const run = pastJson("r1", "/r/r1", {
      model: "none",
      agent: "reference",
      reference_run: true,
    }) as never
    expect(pastToContainer(run)).toMatchObject({
      id: "r1",
      runId: "r1",
      status: "exited",
      source: "results",
      referenceRun: true,
      agent: "reference",
      model: "none",
    })
    // Settings the CLI does not list are not made up
    const container = pastToContainer(run)
    expect("taskKind" in container).toBe(false)
    expect("hintLevel" in container).toBe(false)
    expect("difficulty" in container).toBe(false)
    expect("needsReview" in container).toBe(false)
    const flagged = { ...(run as object), needs_review: true } as never
    expect(pastToContainer(flagged).needsReview).toBe(true)
    expect(pastLabels(run)).toMatchObject({
      "ssebench.run-id": "r1",
      "ssebench.results": "/r/r1",
      "ssebench.reference-run": "true",
    })
  })
})

describe("readGrade across task kinds", () => {
  const runtime = { agent_duration: 3, agent_timeout: false }

  test("reads an exploit run's verdict for each build", () => {
    const dir = runDir("exploit")
    const exploit = {
      status: "passed",
      poc: "poc.go",
      vulnerable: { build_success: true, verdict: "triggered", exit_code: 1 },
      patched: { build_success: true, verdict: "not_triggered", exit_code: 0 },
      decoy: { build_success: true, verdict: "triggered", exit_code: 1 },
      error_msg: null,
      error_log: null,
    }
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({ exploit_result: exploit, runtime_result: runtime })
    )
    expect(readGrade(dir)).toEqual({
      available: true,
      exploit_result: exploit,
      runtime_result: runtime,
    } as never)
  })

  test("reads a detect run's grade with the judge's reasons and spend", () => {
    const dir = runDir("detect")
    const detect = {
      status: "failed",
      finding_valid: true,
      score: 7.5,
      band: "miss",
      levels: { location: 1, root_cause: 0, trigger: 0 },
      judge: { model: "judge-model", calls: 1, rubric: "sha256:x" },
      error_msg: "Below the pass rule: score < 60, root_cause < 3",
      error_log: "Unrelated finding.",
    }
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({ detect_result: detect, runtime_result: runtime })
    )
    // Without judge.json and before the summary, the grade alone
    expect(readGrade(dir)).toEqual({
      available: true,
      detect_result: detect,
      runtime_result: runtime,
    } as never)

    writeFileSync(
      join(dir, "judge.json"),
      JSON.stringify({
        summary: "Unrelated finding.",
        unmet: ["score < 60", 3],
        dimensions: {
          location: { level: 1, max: 4, weight: 30, reasoning: "Same file." },
          root_cause: { level: 0, max: 4, reasoning: "Another bug." },
          trigger: "not an object",
          extra: { level: 4, reasoning: "ignored" },
        },
        usage: { cost_usd: 0.01 },
      })
    )
    writeFileSync(
      join(dir, "summary.json"),
      JSON.stringify({ detect_result: detect, judge_spend: 0.0076 })
    )
    expect(readGrade(dir)).toEqual({
      available: true,
      detect_result: detect,
      runtime_result: runtime,
      judgment: {
        summary: "Unrelated finding.",
        unmet: ["score < 60"],
        dimensions: {
          location: { level: 1, max: 4, reasoning: "Same file." },
          root_cause: { level: 0, max: 4, reasoning: "Another bug." },
        },
      },
      judge_spend: 0.0076,
    } as never)
  })

  test("needs a grade object of some kind and the runtime result", () => {
    const dir = runDir("no-grade")
    for (const grade of [
      { runtime_result: runtime },
      { exploit_result: null, runtime_result: runtime },
      { detect_result: [], runtime_result: runtime },
      { detect_result: { status: "passed" } },
    ]) {
      writeFileSync(join(dir, "result.json"), JSON.stringify(grade))
      expect(readGrade(dir)).toBeNull()
    }
  })

  test("does not follow a link to judge.json", () => {
    const dir = runDir("judge-link")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        detect_result: { status: "passed" },
        runtime_result: runtime,
      })
    )
    writeFileSync(join(root, "elsewhere.json"), '{"summary": "secret"}')
    symlinkSync(join(root, "elsewhere.json"), join(dir, "judge.json"))
    expect(readGrade(dir)?.judgment).toBeUndefined()
  })
})

describe("run settings", () => {
  test("a finished run shows the task kind, hint level and difficulty the CLI lists", () => {
    const run = pastJson("r2", "/r/r2", {
      task_kind: "exploit",
      hint_level: 0,
      difficulty: 3,
    }) as never
    expect(pastToContainer(run)).toMatchObject({
      taskKind: "exploit",
      hintLevel: 0,
      difficulty: 3,
    })
  })
})

describe("gradeOf for a detect run with a daemon", () => {
  test("adds the judgment and the judge's spend from the run directory", async () => {
    const dir = runDir("live-detect")
    writeFileSync(
      join(dir, "judge.json"),
      JSON.stringify({
        summary: "Matches the reference.",
        dimensions: { location: { level: 4, max: 4, reasoning: "Exact." } },
      })
    )
    writeFileSync(join(dir, "summary.json"), '{"judge_spend": 0.005}')
    setState(fakes, {
      runs: [
        runJson("live-detect", {
          state: "running",
          labels: {
            "ssebench.webui": "true",
            "ssebench.run-id": "live-detect",
            "ssebench.results": dir,
          },
        }),
      ],
    })
    refreshRuns()
    const fromDaemon = {
      available: true,
      detect_result: { status: "passed", score: 100 },
      runtime_result: { agent_duration: 1 },
    } as never

    const grade = await gradeOf("live-detect", fromDaemon)

    expect(grade).toMatchObject({
      detect_result: { status: "passed", score: 100 },
      judgment: { summary: "Matches the reference." },
      judge_spend: 0.005,
    })
    expect(awaitsSummary(grade)).toBe(false)
  })

  test("a repair grade from the daemon is used as it is", async () => {
    const fromDaemon = {
      available: true,
      patch_result: { status: "passed" },
    } as never
    const dir = runDir("repair-live")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        patch_result: { status: "failed" },
        runtime_result: {},
      })
    )
    setState(fakes, {
      runs: [runJson("repair-live", { labels: { "ssebench.results": dir } })],
    })
    refreshRuns()
    expect(await gradeOf("repair-live", fromDaemon)).toBe(fromDaemon)
  })

  test("a run whose model never answered is an error once the summary says so", async () => {
    const graded = (status: string, error_msg: string) => ({
      patch_result: { status, error_msg },
      runtime_result: { agent_duration: 1, agent_exit_code: 1 },
    })
    const fromDaemon = {
      available: true,
      ...graded("failed", "PoC failed"),
      // The daemon does not say how the agent ended
      runtime_result: { agent_duration: 1 },
    } as never
    const dir = runDir("kept")
    // A kept container's result.json stays as it is
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify(graded("failed", "PoC failed"))
    )
    const look = () => gradeOf("kept", fromDaemon, dir)

    expect(await look()).toMatchObject(graded("failed", "PoC failed"))
    expect(awaitsSummary(await look())).toBe(true)

    writeFileSync(
      join(dir, "summary.json"),
      JSON.stringify(graded("error", "The model answered no call"))
    )
    const expected = graded("error", "The model answered no call")
    expect(await look()).toMatchObject(expected)
    expect(awaitsSummary(await look())).toBe(false)
    expect(await gradeOf("kept", null, dir)).toMatchObject(expected)

    writeFileSync(
      join(dir, "summary.json"),
      JSON.stringify(graded("failed", "PoC failed"))
    )
    expect(await look()).toMatchObject(graded("failed", "PoC failed"))
    expect(awaitsSummary(await look())).toBe(false)
  })

  test("a run without a grade shows what grading it again gave", async () => {
    const result = (status: string, error_msg: string) => ({
      patch_result: { status, error_msg },
      runtime_result: { agent_duration: 1, agent_exit_code: 0 },
    })
    const fromDaemon = {
      available: true,
      ...result("error", "daemon unreachable"),
    } as never
    const dir = runDir("graded-again")
    const summary = (value: object) =>
      writeFileSync(join(dir, "summary.json"), JSON.stringify(value))
    const look = () => gradeOf("graded-again", fromDaemon, dir)

    expect(awaitsSummary(await look())).toBe(true)

    summary({
      ...result("error", "grading it again was not finished"),
      regrade: { step: "grading", finished: false },
    })
    expect(await look()).toMatchObject(
      result("error", "grading it again was not finished")
    )
    expect(awaitsSummary(await look())).toBe(true)

    summary({
      ...result("failed", "counts as failed"),
      regrade: { step: "grading", finished: true },
    })
    expect(await look()).toMatchObject(result("failed", "counts as failed"))
    expect(awaitsSummary(await look())).toBe(false)

    // A run that is not graded again, since its model never answered
    summary(result("error", "daemon unreachable"))
    expect(awaitsSummary(await look())).toBe(false)
  })

  test("a detect grade waits for the judge's spend until the summary has it", () => {
    expect(awaitsSummary({ available: true, detect_result: {} } as never)).toBe(
      true
    )
    expect(awaitsSummary({ available: true, patch_result: {} } as never)).toBe(
      false
    )
    expect(awaitsSummary(null)).toBe(false)
  })
})

describe("a finished detect run in the run view", () => {
  test("gets the judge's spend when the summary arrives after the first read", async () => {
    const dir = runDir("late-spend")
    const summary = {
      task: { id: "demo-1", project: "demo", language: "go" },
    }
    writeFileSync(join(dir, "summary.json"), JSON.stringify(summary))
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        detect_result: { status: "failed", score: 7.5 },
        runtime_result: { agent_duration: 1 },
      })
    )
    setState(fakes, { past: [pastJson("late-spend", dir)] })
    forgetPastRuns()
    refreshRuns()
    const results: Record<string, unknown>[] = []
    const ws = {
      send: (message: string) => {
        const parsed = JSON.parse(message) as {
          type: string
          result?: Record<string, unknown>
        }
        if (parsed.type === "result" && parsed.result) {
          results.push(parsed.result)
        }
      },
    } as never

    await startSDKConnection("late-spend", ws)
    expect(results).toHaveLength(1)
    expect(results[0].judge_spend).toBeUndefined()

    writeFileSync(
      join(dir, "summary.json"),
      JSON.stringify({ ...summary, judge_spend: 0.004 })
    )
    try {
      await until(
        "the judge's spend",
        () => results.at(-1)?.judge_spend !== undefined
      )
    } finally {
      stopSDKConnection("late-spend", ws)
    }

    expect(results.at(-1)?.judge_spend).toBe(0.004)
  }, 30_000)
})

describe("a live run in the run view", () => {
  test("gets its grade without the CLI being asked again on every poll", async () => {
    const dir = runDir("live-poll")
    const daemon = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      fetch: () => Response.json({}),
    })
    setState(fakes, {
      endpoints: { "4263": `http://127.0.0.1:${daemon.port}` },
      runs: [
        runJson("live-poll", {
          labels: { "ssebench.run-id": "live-poll", "ssebench.results": dir },
        }),
      ],
    })
    refreshRuns()
    const graded = Promise.withResolvers<void>()
    const ws = {
      send: (message: string) => {
        const { type, result } = JSON.parse(message) as {
          type: string
          result?: { available?: boolean }
        }
        if (type === "result" && result?.available) graded.resolve()
      },
    } as never

    await startSDKConnection("live-poll", ws)
    writeFileSync(fakes.callsLog, "")
    // Longer than a listing is shared, so that a lookup would start the CLI
    await Bun.sleep(1600)
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        patch_result: { status: "passed" },
        runtime_result: { agent_duration: 1 },
      })
    )
    await graded.promise
    stopSDKConnection("live-poll", ws)
    await daemon.stop(true)

    expect(await invocations(fakes.callsLog)).toEqual([])
  }, 10000)
})

describe("readDeliverable", () => {
  const runtime = { agent_duration: 3, agent_timeout: false }

  test("reads the proof of concept an exploit run's grader kept", () => {
    const dir = runDir("deliverable-exploit")
    mkdirSync(join(dir, "exploit"), { recursive: true })
    writeFileSync(join(dir, "exploit", "poc.go"), "package main\n")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        exploit_result: { status: "passed", poc: "poc.go" },
        runtime_result: runtime,
      })
    )
    expect(readDeliverable(dir)).toEqual({
      available: true,
      kind: "exploit",
      file: "poc.go",
      text: "package main\n",
    })
  })

  test("reads a detect run's finding, and keeps text that is not JSON", () => {
    const dir = runDir("deliverable-detect")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        detect_result: { status: "failed" },
        runtime_result: runtime,
      })
    )
    writeFileSync(join(dir, "finding.json"), '{"title": "Stack overflow"}')
    expect(readDeliverable(dir)).toMatchObject({
      kind: "detect",
      finding: { title: "Stack overflow" },
    })
    writeFileSync(join(dir, "finding.json"), "not json")
    expect(readDeliverable(dir)).toMatchObject({
      kind: "detect",
      text: "not json",
      finding: null,
    })
  })

  test("shows a finding whose fields have the wrong types as text", () => {
    const dir = runDir("deliverable-malformed")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        detect_result: { status: "failed" },
        runtime_result: runtime,
      })
    )
    for (const malformed of [
      { title: { text: "invalid" } },
      { locations: "src/a.c" },
      { locations: [{ file: "src/a.c", line: "12" }] },
    ]) {
      const text = JSON.stringify(malformed)
      writeFileSync(join(dir, "finding.json"), text)
      expect(readDeliverable(dir)).toMatchObject({ text, finding: null })
    }
    const unknown = {
      title: "Overflow",
      locations: [{ file: "a.c", line: null }],
    }
    writeFileSync(join(dir, "finding.json"), JSON.stringify(unknown))
    expect(readDeliverable(dir)).toMatchObject({ finding: unknown })
  })

  test("has none for a repair run, a path for a PoC name, or a planted link", () => {
    const repair = runDir("deliverable-repair")
    writeFileSync(
      join(repair, "result.json"),
      JSON.stringify({
        patch_result: { status: "passed" },
        runtime_result: runtime,
      })
    )
    expect(readDeliverable(repair)).toEqual({ available: false })

    const escape = runDir("deliverable-escape")
    writeFileSync(
      join(escape, "result.json"),
      JSON.stringify({
        exploit_result: { status: "passed", poc: "../summary.json" },
        runtime_result: runtime,
      })
    )
    writeFileSync(join(escape, "summary.json"), "{}")
    expect(readDeliverable(escape)).toEqual({ available: false })

    const linked = runDir("deliverable-link")
    mkdirSync(join(linked, "exploit"), { recursive: true })
    writeFileSync(join(linked, "secret"), "x")
    symlinkSync(join(linked, "secret"), join(linked, "exploit", "poc.go"))
    writeFileSync(
      join(linked, "result.json"),
      JSON.stringify({
        exploit_result: { status: "passed", poc: "poc.go" },
        runtime_result: runtime,
      })
    )
    expect(readDeliverable(linked)).toEqual({ available: false })

    const hard = runDir("deliverable-hardlink")
    mkdirSync(join(hard, "exploit"), { recursive: true })
    writeFileSync(join(hard, "elsewhere"), "x")
    linkSync(join(hard, "elsewhere"), join(hard, "exploit", "poc.go"))
    writeFileSync(
      join(hard, "result.json"),
      JSON.stringify({
        exploit_result: { status: "passed", poc: "poc.go" },
        runtime_result: runtime,
      })
    )
    expect(readDeliverable(hard)).toEqual({ available: false })
  })

  test("refuses a deliverable bigger than a page of text", () => {
    const dir = runDir("deliverable-big")
    writeFileSync(
      join(dir, "result.json"),
      JSON.stringify({
        detect_result: { status: "failed" },
        runtime_result: runtime,
      })
    )
    writeFileSync(join(dir, "finding.json"), "x".repeat(1024 * 1024 + 1))
    expect(readDeliverable(dir)).toEqual({ available: false })
  })
})
