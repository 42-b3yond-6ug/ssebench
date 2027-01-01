import { expect, test } from "bun:test"
import { writeSync } from "node:fs"
import { followOutput, openOutput } from "./lines"

test("the server gets its turn while a process prints without a pause", async () => {
  const output = openOutput()
  const printed = Buffer.alloc(1024 * 1024, "working\n")
  writeSync(output, printed)

  let size = 0
  let sizeAtTurn = -1
  setImmediate(() => (sizeAtTurn = size))
  for await (const chunk of followOutput(output, () => true))
    size += chunk.length

  expect(size).toBe(printed.length)
  expect(sizeAtTurn).toBeWithin(0, printed.length)
})
