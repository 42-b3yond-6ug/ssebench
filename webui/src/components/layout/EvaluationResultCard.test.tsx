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
