import { expect, test } from "bun:test"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../../context/useContainers"
import {
  SDKDataContext,
  type SDKDataContextValue,
} from "../../context/useSDKDataContext"
import { installDom, render } from "../../testing/dom"
import { EvaluationResultCard } from "./EvaluationResultCard"

installDom()

const card = (data: Partial<SDKDataContextValue>) => (
  <ContainerContext.Provider
    value={{ activeContainer: { id: "run-a" } } as ContainerContextValue}
  >
    <SDKDataContext.Provider value={data as SDKDataContextValue}>
      <EvaluationResultCard />
    </SDKDataContext.Provider>
  </ContainerContext.Provider>
)

test("says that the patch is being graded only once the agent is done", async () => {
  // What the server reports from the first second of a run
  const evaluationResult = { available: false }
  const { container, rerender } = await render(
    card({ evaluationResult, isComplete: false })
  )
  expect(container.textContent).toBe("")

  await rerender(card({ evaluationResult, isComplete: true }))
  expect(container.textContent).toContain("Evaluating patch")
})

test("shows the grade of an agent that never said it was done", async () => {
  const { container } = await render(
    card({
      evaluationResult: {
        available: true,
        patch_result: { status: "passed" },
      } as SDKDataContextValue["evaluationResult"],
      isComplete: false,
    })
  )
  expect(container.textContent).toContain("Passed")
})

const graded = (status: "passed" | "failed", leftOut = 0) =>
  card({
    evaluationResult: {
      available: true,
      patch_result: { status },
      patch_scan: {
        reasons: [
          {
            level: "review",
            rule: "exit",
            path: "<b>a.go</b>",
            line: 7,
            detail: "ends or signals the process: os.Exit(0)",
          },
          {
            level: "note",
            rule: "source-added",
            path: "new.go",
            line: 0,
            detail: "new source file",
          },
        ],
        left_out: leftOut,
      },
    } as SDKDataContextValue["evaluationResult"],
    isComplete: true,
  })

test("names what to look at in a patch that passed, as text", async () => {
  const { container } = await render(graded("passed"))
  const text = container.textContent
  expect(text).toContain("Look at this patch: 1 reason")
  expect(text).not.toContain("not listed")
  expect(text).toContain(
    "<b>a.go</b>:7 ends or signals the process: os.Exit(0)"
  )
  expect(text).not.toContain("new.go")
})

test("counts the reasons that the scan left out", async () => {
  const { container } = await render(graded("passed", 2))
  expect(container.textContent).toContain("Look at this patch: 3 reasons")
  expect(container.textContent).toContain("2 more are not listed")
})

test("asks nobody to look at a patch that failed", async () => {
  const { container } = await render(graded("failed"))
  expect(container.textContent).not.toContain("Look at this patch")
})
