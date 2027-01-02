/**
 * File List View - Shows a list of changed files from SDK /files endpoint
 *
 * Displays files with their status (added, modified, deleted) and line counts.
 */

import { useSDKDataContext } from "../../context/useSDKDataContext"
import { ViewContainer } from "./ViewContainer"
import { useDock } from "../dock/useDock"
import type { ChangedFile } from "../../types/container"

// File item component
function FileItem({
  file,
  onClick,
}: {
  file: ChangedFile
  onClick?: () => void
}) {
  const statusColors: Record<string, string> = {
    modified: "text-gruvbox-yellow",
    added: "text-gruvbox-green",
    deleted: "text-gruvbox-red",
    renamed: "text-gruvbox-blue",
  }

  const statusLabels: Record<string, string> = {
    modified: "M",
    added: "A",
    deleted: "D",
    renamed: "R",
  }

  // The directory is context; the file name is what is read
  const slash = file.path.lastIndexOf("/")
  const dir = slash >= 0 ? file.path.slice(0, slash + 1) : ""
  const filename = file.path.slice(slash + 1)

  return (
    <button
      onClick={onClick}
      className="group hover:bg-bg-2 border-border-subtle flex w-full items-center gap-3 border-b px-3 py-2.5 text-left text-sm transition-colors last:border-b-0"
      title={`Show ${file.path} in Changes`}
    >
      <span
        className={`font-mono text-xs ${statusColors[file.status] || "text-fg-4"}`}
      >
        {statusLabels[file.status] || "?"}
      </span>
      <span className="min-w-0 flex-1 truncate font-mono text-[13px]">
        <span className="text-fg-4">{dir}</span>
        <span className="text-fg-1">{filename}</span>
      </span>
      {(file.additions > 0 || file.deletions > 0) && (
        <span className="text-fg-4 flex-shrink-0 text-xs">
          {file.additions > 0 && (
            <span className="text-gruvbox-green">+{file.additions}</span>
          )}
          {file.additions > 0 && file.deletions > 0 && " "}
          {file.deletions > 0 && (
            <span className="text-gruvbox-red">-{file.deletions}</span>
          )}
        </span>
      )}
      {/* Where a click goes */}
      <span className="text-fg-4 group-hover:text-gruvbox-orange flex-shrink-0 text-xs transition-colors">
        Diff →
      </span>
    </button>
  )
}

// Loading state
function LoadingState() {
  return (
    <div className="text-fg-4 flex flex-col items-center justify-center py-8">
      <div className="border-gruvbox-aqua mb-2 h-5 w-5 animate-spin rounded-full border-2 border-t-transparent" />
      <span className="text-xs">Loading files...</span>
    </div>
  )
}

// Initializing state - shown while waiting for SDK to become available
function InitializingState({ retryAttempt }: { retryAttempt: number }) {
  return (
    <div className="text-fg-4 flex flex-col items-center justify-center py-8">
      <div className="border-gruvbox-aqua mb-2 h-5 w-5 animate-spin rounded-full border-2 border-t-transparent" />
      <span className="text-xs">Initializing...</span>
      {retryAttempt > 2 && (
        <span className="mt-1 text-xs opacity-60">Please wait...</span>
      )}
    </div>
  )
}

// Error state
function ErrorState({ message }: { message: string }) {
  return (
    <div className="text-fg-4 px-4 py-8 text-center text-sm">
      <div className="text-gruvbox-red mb-2">Failed to load files</div>
      <div className="text-xs opacity-60">{message}</div>
    </div>
  )
}

// Empty state
function EmptyState() {
  return (
    <div className="text-fg-4 px-4 py-8 text-center text-sm">
      No file changed
    </div>
  )
}

export function FileListView() {
  const {
    files,
    isLoading,
    error,
    totalAdditions,
    totalDeletions,
    isInitializing,
    retryAttempt,
  } = useSDKDataContext()
  const { setActivePanel } = useDock()

  // A file opens on its card in Changes, once that tab has rendered
  const showInDiff = (path: string) => {
    setActivePanel("center", "changes")
    setTimeout(() => {
      document
        .querySelector(`[data-diff-file="${CSS.escape(path)}"]`)
        ?.scrollIntoView({ behavior: "smooth", block: "start" })
    }, 100)
  }

  return (
    <ViewContainer className="bg-bg">
      {/* Header */}
      <header className="border-border-subtle flex h-12 items-center border-b px-4">
        <h2 className="text-fg text-sm font-medium">Changed files</h2>
        {files.length > 0 && (
          <span className="text-fg-4 ml-3 text-xs tabular-nums">
            {files.length}
            <span className="text-gruvbox-green ml-2">+{totalAdditions}</span>
            <span className="text-gruvbox-red ml-1">-{totalDeletions}</span>
          </span>
        )}
      </header>

      {/* File list */}
      <div className="flex-1 overflow-y-auto p-4">
        {isInitializing ? (
          <InitializingState retryAttempt={retryAttempt} />
        ) : isLoading && files.length === 0 ? (
          <LoadingState />
        ) : error ? (
          <ErrorState message={error} />
        ) : files.length === 0 ? (
          <EmptyState />
        ) : (
          <div className="border-border bg-bg-1 surface-raised flex flex-col overflow-hidden rounded-xl border shadow-md">
            {files.map((file) => (
              <FileItem
                key={file.path}
                file={file}
                onClick={() => showInDiff(file.path)}
              />
            ))}
          </div>
        )}
      </div>
    </ViewContainer>
  )
}
