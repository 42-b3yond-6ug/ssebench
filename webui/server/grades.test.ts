import { describe, expect, test } from "bun:test"
import { exploitBuildRows, verdictOf } from "../src/lib/grades"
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

describe("verdictOf", () => {
  const repair = (fields: Record<string, unknown>) =>
    ({
      available: true,
      patch_result: {
        status: "failed",
        build_success: true,
        pov_passed: 1,
        pov_total: 1,
        func_test_success: true,
        intent_test_success: true,
        error_msg: null,
        error_log: null,
        ...fields,
      },
    }) as never

  test("is null until there is a grade", () => {
    expect(verdictOf(null)).toBeNull()
    expect(verdictOf({ available: false })).toBeNull()
  })

  test("names the checks a failed repair failed", () => {
    expect(verdictOf(repair({ intent_test_success: false }))).toEqual({
      status: "failed",
      detail: "intent",
    })
    expect(verdictOf(repair({ build_success: false, pov_passed: 0 }))).toEqual({
      status: "failed",
      detail: "build, security",
    })
    expect(verdictOf(repair({ status: "passed" }))).toEqual({
      status: "passed",
      detail: "",
    })
  })

  test("gives a detect grade its score, and an exploit grade its status", () => {
    const detect = {
      available: true,
      detect_result: { status: "failed", score: 7.5 },
    } as never
    expect(verdictOf(detect)).toEqual({ status: "failed", detail: "7.5/100" })
    const matched = {
      available: true,
      detect_result: {
        status: "passed",
        grader: "vulngym",
        score: null,
        vulngym: { line_tolerance: 5 },
      },
    } as never
    expect(verdictOf(matched)).toEqual({
      status: "passed",
      detail: "location ±5",
    })
    expect(
      verdictOf({ available: true, exploit_result: passed } as never)
    ).toEqual({ status: "passed", detail: "" })
    expect(
      verdictOf({ available: true, exploit_result: noPoc } as never)
    ).toEqual({ status: "failed", detail: "no PoC" })
  })
})
