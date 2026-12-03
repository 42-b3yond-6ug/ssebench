import { describe, expect, test } from "bun:test"
import { exploitBuildRows } from "../src/lib/grades"
import {
  chooseAvailable,
  supportedByAll,
  TASK_KINDS,
} from "../src/lib/taskKinds"
import type { ExploitResult } from "../src/types/container"

// The evaluator's exploit_result of a reference run and of a dummy run that left no PoC
const passed = {
  status: "passed",
  poc: "poc.go",
  vulnerable: { build_success: true, verdict: "triggered", exit_code: 1 },
  patched: { build_success: true, verdict: "not_triggered", exit_code: 0 },
  decoy: { build_success: true, verdict: "triggered", exit_code: 1 },
  error_msg: null,
  error_log: null,
} as ExploitResult
const noPoc = {
  status: "failed",
  poc: null,
  vulnerable: null,
  patched: null,
  decoy: null,
  error_msg: "No proof of concept",
  error_log: "/tmp/sse-archive/exploit/poc.go does not exist",
} as ExploitResult

describe("exploitBuildRows", () => {
  test("lists each build that ran with the verdict a working PoC gets", () => {
    expect(exploitBuildRows(passed)).toEqual([
      { label: "Vulnerable", expected: "triggered", build: passed.vulnerable },
      { label: "Patched", expected: "not_triggered", build: passed.patched },
      { label: "Decoy", expected: "triggered", build: passed.decoy! },
    ])
  })

  test("shows the vulnerable and patched builds as not run, and no decoy, when nothing ran", () => {
    expect(exploitBuildRows(noPoc)).toEqual([
      { label: "Vulnerable", expected: "triggered", build: null },
      { label: "Patched", expected: "not_triggered", build: null },
    ])
    const withoutDecoy = { ...passed }
    delete withoutDecoy.decoy
    expect(exploitBuildRows(withoutDecoy).map((row) => row.label)).toEqual([
      "Vulnerable",
      "Patched",
    ])
  })
})

describe("chooseAvailable", () => {
  test("keeps the choice, else takes the first available, else nothing", () => {
    expect(chooseAvailable(["repair", "detect"], "detect")).toBe("detect")
    expect(chooseAvailable(["exploit", "detect"], "repair")).toBe("exploit")
    expect(chooseAvailable([], "repair")).toBeNull()
  })

  test("tasks that share no kind leave nothing to launch", () => {
    const shared = supportedByAll(TASK_KINDS, [["detect"], ["exploit"]])
    expect(shared).toEqual([])
    expect(chooseAvailable(shared, "repair")).toBeNull()
  })
})
