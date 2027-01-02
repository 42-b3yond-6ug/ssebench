import { expect, test } from "bun:test"
import { DockContext, type DockContextType } from "../dock/useDock"
import {
  SDKDataContext,
  type SDKDataContextValue,
} from "../../context/useSDKDataContext"
import { installDom, render } from "../../testing/dom"
import { FileListView } from "./FileListView"

installDom()

const list = (...paths: string[]) => (
  <SDKDataContext.Provider
    value={
      {
        files: paths.map((path) => ({
          path,
          status: "modified",
          additions: 1,
          deletions: 0,
        })),
        isLoading: true,
      } as SDKDataContextValue
    }
  >
    <DockContext.Provider value={{} as DockContextType}>
      <FileListView />
    </DockContext.Provider>
  </SDKDataContext.Provider>
)

test("the files show as soon as they are known, before the patch", async () => {
  const { container, rerender } = await render(list())
  expect(container.textContent).toContain("Loading files...")

  await rerender(list("src/a.c"))
  expect(container.textContent).toContain("a.c")
  expect(container.textContent).not.toContain("Loading files...")
})
