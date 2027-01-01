import { afterAll, describe, expect, test } from "bun:test"
import {
  mkdirSync,
  mkdtempSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { readGrade, resultsDir } from "./results"

const root = mkdtempSync(join(tmpdir(), "ssebench-results-"))
afterAll(() => rmSync(root, { recursive: true, force: true }))

const grade = {
  patch_result: { build_success: true, pov_passed: 1, pov_total: 1 },
  runtime_result: {
    agent_duration: 3,
    agent_timeout: false,
    evaluator_timeout: false,
  },
  config: { agent: "dummy" },
}

/** The run directory of a run, and the labels its container carries */
function run(runId: string, task = "demo-1") {
  const dir = join(root, "results", task, "test-model", "dummy", runId)
  return {
    dir,
    labels: {
      "ssebench.task-id": task,
      "ssebench.run-id": runId,
      "ssebench.results": dir,
    },
  }
}

describe("resultsDir", () => {
  test("is null without the label: a directory is never guessed from the task, model and agent", () => {
    expect(
      resultsDir({
        "ssebench.task-id": "demo-1",
        "ssebench.model": "test-model",
        "ssebench.agent": "dummy",
      })
    ).toBe(null)
    expect(resultsDir({})).toBe(null)
  })

  test("refuses paths that leave the results tree", () => {
    for (const bad of ["relative/dir", "/data/../etc", "..", ""]) {
      expect(resultsDir({ "ssebench.results": bad })).toBe(null)
    }
  })
})

describe("readGrade", () => {
  test("does not follow a link in place of the grade", () => {
    const { dir, labels } = run("linked", "demo-7")
    mkdirSync(dir, { recursive: true })
    const elsewhere = join(root, "elsewhere.json")
    writeFileSync(elsewhere, JSON.stringify(grade))
    symlinkSync(elsewhere, join(dir, "result.json"))
    expect(readGrade(labels)).toBe(null)
  })
})
