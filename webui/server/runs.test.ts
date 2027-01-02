import {
  afterAll,
  beforeAll,
  beforeEach,
  describe,
  expect,
  test,
} from "bun:test"
import { mkdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { forgetPastRuns } from "./pastRuns"
import { listRuns, refreshRuns } from "./runner"
import { getContainer, listContainers, resolveRun } from "./runs"
import {
  createFakes,
  injectionPayloads,
  invocations,
  pastJson,
  runJson,
  setState,
  type Fakes,
} from "./testing"

let fakes: Fakes
const savedEnv: Record<string, string | undefined> = {}

beforeAll(() => {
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
  rmSync(fakes.dir, { recursive: true, force: true })
})

beforeEach(() => {
  writeFileSync(fakes.callsLog, "")
  refreshRuns()
  forgetPastRuns()
})

describe("listContainers", () => {
  test("lists the backend's runs, then the finished runs it no longer has", async () => {
    setState(fakes, {
      runs: [
        runJson("live", { state: "running" }),
        runJson("kept", { state: "exited" }),
      ],
      past: [
        pastJson("kept", "/r/kept"),
        pastJson("gone", "/r/gone", { status: "passed" }),
      ],
    })

    const { containers, runnerError } = await listContainers()

    expect(runnerError).toBeUndefined()
    expect(containers.map((c) => [c.id, c.status, c.source])).toEqual([
      ["live", "running", "container"],
      ["kept", "exited", "container"],
      ["gone", "exited", "results"],
    ])
  })

  test("gives a run the grade its directory records, once it is not running", async () => {
    setState(fakes, {
      runs: [
        runJson("live", { state: "running" }),
        runJson("kept", { state: "exited" }),
      ],
      past: [
        pastJson("live", "/r/live", { status: "passed" }),
        pastJson("kept", "/r/kept", { status: "failed" }),
        pastJson("gone", "/r/gone", { status: "error" }),
        pastJson("odd", "/r/odd", { status: "unknown" }),
      ],
    })

    const { containers } = await listContainers()

    expect(containers.map((c) => [c.id, c.grade])).toEqual([
      ["live", undefined],
      ["kept", "failed"],
      ["gone", "error"],
      ["odd", undefined],
    ])
  })

  test("gives a container that runs on after grading the grade it wrote", async () => {
    const dir = (id: string) => {
      const path = `${fakes.dir}/results/${id}`
      mkdirSync(path, { recursive: true })
      return path
    }
    for (const id of ["graded", "silent"]) {
      writeFileSync(
        `${dir(id)}/result.json`,
        JSON.stringify({
          patch_result: { status: "failed" },
          runtime_result: {},
        })
      )
    }
    // The backend names a link, and the past runs name what it leads to
    symlinkSync(dir("silent"), `${fakes.dir}/results/link`)
    setState(fakes, {
      runs: [
        ["graded", dir("graded")],
        ["silent", `${fakes.dir}/results/link`],
        ["working", dir("working")],
      ].map(([id, path]) =>
        runJson(id, { state: "running", results_dir: path })
      ),
      past: [
        // Only the summary says that the model never answered
        pastJson("silent", dir("silent"), { status: "error" }),
        // An earlier run with the same ID
        pastJson("working", dir("earlier"), { status: "passed" }),
      ],
    })

    const { containers } = await listContainers()

    expect(containers.map((c) => [c.id, c.status, c.grade])).toEqual([
      ["graded", "running", "failed"],
      ["silent", "running", "error"],
      ["working", "running", undefined],
    ])
  })

  test("still lists the finished runs when the backend cannot be listed", async () => {
    setState(fakes, { past: [pastJson("gone", "/r/gone")] })
    const original = process.env.SSEBENCH_CLI
    const script = `${fakes.dir}/half.sh`
    writeFileSync(
      script,
      `#!/bin/sh\ncase "$2" in results) exec ${original} "$@" ;; *) echo 'docker is down' >&2; exit 1 ;; esac\n`,
      { mode: 0o755 }
    )
    process.env.SSEBENCH_CLI = script
    try {
      const { containers, runnerError } = await listContainers()
      expect(containers.map((c) => c.id)).toEqual(["gone"])
      expect(runnerError).toContain("docker is down")
    } finally {
      process.env.SSEBENCH_CLI = original
    }
  })

  test("finds one run by its ID", async () => {
    setState(fakes, { runs: [runJson("live")], past: [pastJson("gone", "/r")] })
    expect((await getContainer("gone"))?.source).toBe("results")
    expect((await getContainer("live"))?.source).toBe("container")
    expect(await getContainer("nope")).toBeNull()
  })
})

describe("resolveRun", () => {
  test("a run on the backend has the labels of its container and the directory they name", async () => {
    setState(fakes, {
      runs: [
        runJson("live", {
          results_dir: "/r/live",
          labels: { "ssebench.results": "/r/live", "ssebench.run-id": "live" },
        }),
      ],
    })
    expect(await resolveRun("live")).toEqual({
      id: "live",
      source: "container",
      status: "running",
      labels: { "ssebench.results": "/r/live", "ssebench.run-id": "live" },
      resultsDir: "/r/live",
    })
  })

  test("a finished run without a container is read-only history with labels made from its listing", async () => {
    setState(fakes, { past: [pastJson("gone", "/r/gone")] })
    expect(await resolveRun("gone")).toMatchObject({
      id: "gone",
      source: "results",
      status: "exited",
      resultsDir: "/r/gone",
      labels: {
        "ssebench.results": "/r/gone",
        "ssebench.task-id": "demo-task-1",
      },
    })
  })

  test("a run on the backend that has no directory label gets the one results/ lists", async () => {
    setState(fakes, {
      runs: [runJson("both", { state: "exited" })],
      past: [pastJson("both", "/r/both")],
    })
    expect((await resolveRun("both"))?.resultsDir).toBe("/r/both")
  })

  test("an unknown run, and an ID that is not one, resolve to nothing", async () => {
    setState(fakes, { runs: [runJson("live")] })
    expect(await resolveRun("nope")).toBeNull()
    for (const payload of injectionPayloads(fakes.marker)) {
      expect(await resolveRun(payload)).toBeNull()
    }
    expect(await invocations(fakes.callsLog)).toEqual([
      ["runs", "list", "--json"],
      ["runs", "results", "--json"],
    ])
  })
})

describe("resolveRun for a finished run it knows", () => {
  /** A run directory with a summary, which is what makes a run finished */
  function runDir(name: string): string {
    const dir = join(fakes.dir, name)
    mkdirSync(dir, { recursive: true })
    writeFileSync(join(dir, "summary.json"), "{}")
    return dir
  }

  /** Let both listings expire, as they do within seconds */
  function expire(): void {
    refreshRuns()
    forgetPastRuns()
  }

  test("answers before the CLI does", async () => {
    setState(fakes, { past: [pastJson("listed", runDir("listed"))] })
    await listContainers()
    expire()
    const hold = join(fakes.dir, "runner", "hold")
    writeFileSync(hold, "")

    try {
      expect((await resolveRun("listed"))?.source).toBe("results")
    } finally {
      rmSync(hold)
    }
  })

  test("survives a listing that it cannot read", async () => {
    const past = [pastJson("odd", runDir("odd"))]
    setState(fakes, { past })
    await resolveRun("odd")
    setState(fakes, { runs: [runJson("odd", { results_dir: 5 })], past })
    expire()

    expect((await resolveRun("odd"))?.source).toBe("results")
    await listRuns()
    await Bun.sleep(0)
  })

  test("does not answer for a run directory that was deleted", async () => {
    const dir = runDir("deleted")
    setState(fakes, { past: [pastJson("deleted", dir)] })
    await resolveRun("deleted")
    rmSync(dir, { recursive: true })
    setState(fakes, {})
    expire()

    expect(await resolveRun("deleted")).toBeNull()
  })

  test("notices that the ID was used again", async () => {
    const past = [pastJson("again", runDir("again"))]
    setState(fakes, { past })
    await resolveRun("again")
    setState(fakes, { runs: [runJson("again")], past })
    expire()

    const deadline = Date.now() + 4000
    let source = (await resolveRun("again"))?.source
    while (source !== "container" && Date.now() < deadline) {
      await Bun.sleep(20)
      source = (await resolveRun("again"))?.source
    }
    expect(source).toBe("container")
  })

  test("asks for a live run each time", async () => {
    const past = [pastJson("live", runDir("live"))]
    setState(fakes, { runs: [runJson("live")], past })
    await listContainers()
    expect((await resolveRun("live"))?.status).toBe("running")
    setState(fakes, { runs: [runJson("live", { state: "exited" })], past })
    expire()

    expect(await resolveRun("live")).toMatchObject({
      source: "container",
      status: "exited",
    })
  })

  test("remembers nothing while the backend does not answer", async () => {
    setState(fakes, {
      runs: [runJson("kept", { state: "exited" })],
      past: [pastJson("kept", runDir("kept"))],
    })
    const cli = process.env.SSEBENCH_CLI
    const script = join(fakes.dir, "no-backend.sh")
    writeFileSync(
      script,
      `#!/bin/sh\n[ "$2" = results ] && exec ${cli} "$@"\nexit 1\n`,
      { mode: 0o755 }
    )
    process.env.SSEBENCH_CLI = script
    try {
      expect((await resolveRun("kept"))?.source).toBe("results")
    } finally {
      process.env.SSEBENCH_CLI = cli
    }
    expire()

    expect((await resolveRun("kept"))?.source).toBe("container")
  })
})
