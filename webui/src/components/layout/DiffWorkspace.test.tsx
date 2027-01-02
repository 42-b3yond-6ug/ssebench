import { afterEach, describe, expect, test } from "bun:test"
import { act } from "react"
import {
  ContainerContext,
  type ContainerContextValue,
} from "../../context/useContainers"
import {
  SDKDataContext,
  type SDKDataContextValue,
} from "../../context/useSDKDataContext"
import { SDKDataProvider } from "../../context/SDKDataContext"
import { FakeWebSocket, installDom, render } from "../../testing/dom"
import { DiffWorkspace } from "./DiffWorkspace"

installDom()

/** A diff that adds one line to each of the files */
const adds = (...paths: string[]) =>
  paths
    .map(
      (path) =>
        `diff --git a/${path} b/${path}\n--- a/${path}\n+++ b/${path}\n@@ -1 +1,2 @@\n top\n+line in ${path}\n`
    )
    .join("")

const workspace = (
  diff: string,
  groundTruthPatch: string | null = null,
  isLoading = false
) => (
  <ContainerContext.Provider
    value={
      {
        activeContainer: { id: "run-a", status: "running" },
      } as ContainerContextValue
    }
  >
    <SDKDataContext.Provider
      value={{ diff, groundTruthPatch, isLoading } as SDKDataContextValue}
    >
      <DiffWorkspace />
    </SDKDataContext.Provider>
  </ContainerContext.Provider>
)

async function press(container: HTMLElement, label: string) {
  const button = [...container.querySelectorAll("button")].find((b) =>
    b.textContent?.includes(label)
  )
  if (!button) throw new Error(`no button ${label}`)
  await act(async () => button.click())
}

describe("the Changes tab", () => {
  const createObjectURL = URL.createObjectURL
  afterEach(() => {
    URL.createObjectURL = createObjectURL
  })

  test("shows changed lines that look like file headers", async () => {
    const { container } = await render(
      workspace(
        "diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,2 @@\n select 1;\n--- old note\n+++ count\n"
      )
    )

    expect(container.textContent).toContain("-- old note")
    expect(container.textContent).toContain("++ count")
    expect(container.querySelector('[title="q.sql"]')).not.toBeNull()
  })

  test("shows the lines of a hunk and no more", async () => {
    const { container } = await render(
      workspace(
        "diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1,3 +1,4 @@\n top\n\n+new\n end\n"
      )
    )

    const lines = [...container.querySelectorAll(".diff-hunk > *")]
    expect(lines).toHaveLength(4)
    expect(lines[3].textContent).toContain("end")
  })

  test("does not call patches equal that differ in such a line", async () => {
    const truth = adds("a.sql")
    const { container } = await render(
      workspace(truth.replace("+line", "+++ x\n+line"), truth)
    )

    expect(container.textContent).not.toContain("Matches ground truth")
  })

  test("exports the patch on screen", async () => {
    const saved: Blob[] = []
    URL.createObjectURL = (blob) => {
      saved.push(blob as Blob)
      return "blob:saved"
    }
    const truth = adds("truth.c")
    const { container } = await render(workspace(adds("agent.c"), truth))

    await press(container, "Truth")
    await press(container, "Raw")
    await press(container, "Export Diff")

    expect(await saved[0].text()).toBe(truth)
  })

  test("opens files that the agent adds while the split is on screen", async () => {
    const truth = adds("truth.c")
    const { container, rerender } = await render(workspace("", truth))

    await rerender(workspace(adds("a.c", "b.c"), truth))
    expect(container.textContent).toContain("line in a.c")
    expect(container.textContent).toContain("line in b.c")

    // A file the user closed stays closed when one that sorts before it comes
    await press(container, "b.c")
    await rerender(workspace(adds("a.c", "a2.c", "b.c"), truth))
    expect(container.textContent).toContain("line in a2.c")
    expect(container.textContent).not.toContain("line in b.c")
  })

  test("says that the patch of a live run is loading until it comes", async () => {
    const { container } = await render(
      <ContainerContext.Provider
        value={{ activeContainer: null } as ContainerContextValue}
      >
        <SDKDataProvider containerId="run-a">
          <DiffWorkspace />
        </SDKDataProvider>
      </ContainerContext.Provider>
    )
    const [ws] = FakeWebSocket.all
    await act(async () => {
      ws.accept()
      ws.receive({ type: "status", status: "ready", changesPending: true })
    })
    expect(container.textContent).toContain("Loading diff...")

    await act(async () => ws.receive({ type: "diff", diff: adds("a.c") }))
    expect(container.textContent).not.toContain("Loading diff...")
    expect(container.textContent).toContain("line in a.c")
  })

  test("shows the known fix while the agent's patch is loading", async () => {
    const { container } = await render(workspace("", adds("truth.c"), true))
    expect(container.textContent).toContain("Loading diff...")

    await press(container, "Truth")
    expect(container.textContent).toContain("line in truth.c")
    expect(container.textContent).not.toContain("The agent changed no file")
  })
})
