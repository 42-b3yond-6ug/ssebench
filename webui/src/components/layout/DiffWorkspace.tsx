/**
 * Diff Workspace - Main center panel
 *
 * Displays unified diff from SDK /diff endpoint.
 * Parses git diff format and renders with syntax highlighting.
 */

import { useState, useMemo } from "react"
import { useSDKDataContext } from "../../context/useSDKDataContext"
import { useNarrow } from "../../hooks/useNarrow"
import { useDeliverable } from "../../hooks/useDeliverable"
import type { DeliverableResponse, Finding } from "../../types/container"
import { useContainers } from "../../context/useContainers"
import hljs from "highlight.js/lib/core"
import "../../styles/hljs-gruvbox.css"

// Import commonly used languages
import go from "highlight.js/lib/languages/go"
import python from "highlight.js/lib/languages/python"
import javascript from "highlight.js/lib/languages/javascript"
import typescript from "highlight.js/lib/languages/typescript"
import rust from "highlight.js/lib/languages/rust"
import c from "highlight.js/lib/languages/c"
import cpp from "highlight.js/lib/languages/cpp"
import csharp from "highlight.js/lib/languages/csharp"
import java from "highlight.js/lib/languages/java"
import ruby from "highlight.js/lib/languages/ruby"
import php from "highlight.js/lib/languages/php"
import shell from "highlight.js/lib/languages/shell"
import bash from "highlight.js/lib/languages/bash"
import json from "highlight.js/lib/languages/json"
import yaml from "highlight.js/lib/languages/yaml"
import xml from "highlight.js/lib/languages/xml"
import css from "highlight.js/lib/languages/css"
import sql from "highlight.js/lib/languages/sql"
import markdown from "highlight.js/lib/languages/markdown"

// Register languages
hljs.registerLanguage("go", go)
hljs.registerLanguage("python", python)
hljs.registerLanguage("javascript", javascript)
hljs.registerLanguage("typescript", typescript)
hljs.registerLanguage("rust", rust)
hljs.registerLanguage("c", c)
hljs.registerLanguage("cpp", cpp)
hljs.registerLanguage("csharp", csharp)
hljs.registerLanguage("java", java)
hljs.registerLanguage("ruby", ruby)
hljs.registerLanguage("php", php)
hljs.registerLanguage("shell", shell)
hljs.registerLanguage("bash", bash)
hljs.registerLanguage("json", json)
hljs.registerLanguage("yaml", yaml)
hljs.registerLanguage("xml", xml)
hljs.registerLanguage("css", css)
hljs.registerLanguage("sql", sql)
hljs.registerLanguage("markdown", markdown)

// Map file extensions to highlight.js language names
const extToLang: Record<string, string> = {
  go: "go",
  py: "python",
  js: "javascript",
  jsx: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  ts: "typescript",
  tsx: "typescript",
  mts: "typescript",
  cts: "typescript",
  rs: "rust",
  c: "c",
  h: "c",
  cpp: "cpp",
  cc: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  cs: "csharp",
  java: "java",
  rb: "ruby",
  php: "php",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  json: "json",
  yaml: "yaml",
  yml: "yaml",
  xml: "xml",
  html: "xml",
  htm: "xml",
  css: "css",
  sql: "sql",
  md: "markdown",
}

// Get language from file path
function getLanguage(filePath: string): string | undefined {
  const ext = filePath.split(".").pop()?.toLowerCase()
  return ext ? extToLang[ext] : undefined
}

// Types for parsed diff
interface DiffHunk {
  oldStart: number
  oldCount: number
  newStart: number
  newCount: number
  lines: DiffLine[]
}

interface DiffFile {
  oldPath: string
  newPath: string
  hunks: DiffHunk[]
}

interface DiffLine {
  type: "add" | "remove" | "context"
  content: string
  oldLineNo?: number
  newLineNo?: number
}

// Parse unified diff into structured format
function parseDiff(diffText: string): DiffFile[] {
  if (!diffText.trim()) return []

  const files: DiffFile[] = []
  const lines = diffText.split("\n")
  let currentFile: DiffFile | null = null
  let currentHunk: DiffHunk | null = null
  let oldLineNo = 0
  let newLineNo = 0

  for (const line of lines) {
    // File header: diff --git a/path b/path
    if (line.startsWith("diff --git")) {
      if (currentFile) files.push(currentFile)
      const match = line.match(/diff --git a\/(.*) b\/(.*)/)
      currentFile = {
        oldPath: match?.[1] || "",
        newPath: match?.[2] || "",
        hunks: [],
      }
      currentHunk = null
      continue
    }

    // Skip index line
    if (line.startsWith("index ")) continue

    // Old file path: --- a/path. In a hunk, it is a removed line `-- ...`
    if (!currentHunk && line.startsWith("--- ")) {
      if (currentFile) {
        const path = line.slice(4)
        if (path !== "/dev/null") {
          currentFile.oldPath = path.startsWith("a/") ? path.slice(2) : path
        }
      }
      continue
    }

    // New file path: +++ b/path. In a hunk, it is an added line `++ ...`
    if (!currentHunk && line.startsWith("+++ ")) {
      if (currentFile) {
        const path = line.slice(4)
        if (path !== "/dev/null") {
          currentFile.newPath = path.startsWith("b/") ? path.slice(2) : path
        }
      }
      continue
    }

    // Hunk header: @@ -old,count +new,count @@
    if (line.startsWith("@@")) {
      const match = line.match(/@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/)
      if (match && currentFile) {
        currentHunk = {
          oldStart: parseInt(match[1]),
          oldCount: parseInt(match[2] || "1"),
          newStart: parseInt(match[3]),
          newCount: parseInt(match[4] || "1"),
          lines: [],
        }
        oldLineNo = currentHunk.oldStart
        newLineNo = currentHunk.newStart
        currentFile.hunks.push(currentHunk)
      }
      continue
    }

    // Diff lines
    if (currentHunk) {
      if (line.startsWith("+")) {
        currentHunk.lines.push({
          type: "add",
          content: line.slice(1),
          newLineNo: newLineNo++,
        })
      } else if (line.startsWith("-")) {
        currentHunk.lines.push({
          type: "remove",
          content: line.slice(1),
          oldLineNo: oldLineNo++,
        })
      } else if (
        line.startsWith(" ") ||
        // An empty context line that lost its space, unless the hunk is
        // complete: then it is only the end of the text
        (line === "" && oldLineNo < currentHunk.oldStart + currentHunk.oldCount)
      ) {
        currentHunk.lines.push({
          type: "context",
          content: line.slice(1) || "",
          oldLineNo: oldLineNo++,
          newLineNo: newLineNo++,
        })
      }
    }
  }

  if (currentFile) files.push(currentFile)
  return files
}

// Highlight a single line of code
function highlightLine(content: string, language?: string): string {
  if (!language || !content.trim()) {
    // Escape HTML for non-highlighted content
    return content
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
  }

  try {
    const result = hljs.highlight(content, { language, ignoreIllegals: true })
    return result.value
  } catch {
    // Fallback to escaped content
    return content
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
  }
}

// Diff line component
function DiffLineRow({
  line,
  language,
  compact = false,
}: {
  line: DiffLine
  language?: string
  /** Smaller text and gutters, for a column of a split view */
  compact?: boolean
}) {
  const styles = {
    add: "bg-diff-add-bg",
    remove: "bg-diff-remove-bg",
    context: "",
  }

  const prefix = {
    add: "+",
    remove: "-",
    context: " ",
  }

  const prefixColors = {
    add: "text-diff-add",
    remove: "text-diff-remove",
    context: "text-fg-4",
  }

  const highlightedContent = useMemo(
    () => highlightLine(line.content, language),
    [line.content, language]
  )

  return (
    <div
      className={`diff-row flex min-w-fit font-mono ${compact ? "text-xs leading-5" : "text-sm"} ${styles[line.type]}`}
    >
      {/* A column of a split shows one number: the line's own side */}
      {compact ? (
        <span className="text-fg-4 w-9 flex-shrink-0 px-1 text-right select-none">
          {(line.type === "remove" ? line.oldLineNo : line.newLineNo) || ""}
        </span>
      ) : (
        <>
          <span className="text-fg-4 w-10 flex-shrink-0 px-1.5 text-right select-none">
            {line.oldLineNo || ""}
          </span>
          <span className="text-fg-4 w-10 flex-shrink-0 px-1.5 text-right select-none">
            {line.newLineNo || ""}
          </span>
        </>
      )}
      <span
        className={`w-4 flex-shrink-0 text-center select-none ${prefixColors[line.type]}`}
      >
        {prefix[line.type]}
      </span>
      <span
        className="diff-code hljs px-2 whitespace-pre"
        style={{ "--indent": indentOf(line.content) } as React.CSSProperties}
        dangerouslySetInnerHTML={{ __html: highlightedContent }}
      />
    </div>
  )
}

/** The columns a line's leading whitespace takes, a tab as four */
function indentOf(text: string): number {
  let columns = 0
  for (const char of text) {
    if (char === " ") columns += 1
    else if (char === "\t") columns += 4
    else break
  }
  return columns
}

// Chevron icon component
function ChevronIcon({ expanded }: { expanded: boolean }) {
  return (
    <svg
      className={`h-4 w-4 transition-transform duration-200 ${expanded ? "rotate-90" : ""}`}
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={2}
        d="M9 5l7 7-7 7"
      />
    </svg>
  )
}

// File icon based on extension
function FileIcon({ filename }: { filename: string }) {
  const ext = filename.split(".").pop()?.toLowerCase()

  // Color based on file type
  const colors: Record<string, string> = {
    go: "text-[#00ADD8]",
    py: "text-[#3776AB]",
    js: "text-[#F7DF1E]",
    jsx: "text-[#61DAFB]",
    ts: "text-[#3178C6]",
    tsx: "text-[#61DAFB]",
    rs: "text-[#DEA584]",
    c: "text-[#A8B9CC]",
    cpp: "text-[#00599C]",
    cs: "text-[#512BD4]",
    java: "text-[#ED8B00]",
    rb: "text-[#CC342D]",
    php: "text-[#777BB4]",
    json: "text-gruvbox-yellow",
    yaml: "text-gruvbox-purple",
    yml: "text-gruvbox-purple",
    md: "text-fg-3",
  }

  return (
    <svg
      className={`h-4 w-4 flex-shrink-0 ${colors[ext || ""] || "text-fg-4"}`}
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth={1.5}
        d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
      />
    </svg>
  )
}

// Stat bar showing additions/deletions ratio
function StatBar({
  additions,
  deletions,
}: {
  additions: number
  deletions: number
}) {
  const total = additions + deletions
  if (total === 0) return null

  const blocks = 5 // Number of blocks to show
  const addBlocks = Math.round((additions / total) * blocks)
  const delBlocks = blocks - addBlocks

  return (
    <div className="flex gap-0.5">
      {Array.from({ length: addBlocks }).map((_, i) => (
        <div key={`add-${i}`} className="bg-gruvbox-green h-2 w-2 rounded-sm" />
      ))}
      {Array.from({ length: delBlocks }).map((_, i) => (
        <div key={`del-${i}`} className="bg-gruvbox-red h-2 w-2 rounded-sm" />
      ))}
    </div>
  )
}

// File diff header - clickable to toggle collapse
function DiffFileHeader({
  file,
  additions,
  deletions,
  isExpanded,
  onToggle,
}: {
  file: DiffFile
  additions: number
  deletions: number
  isExpanded: boolean
  onToggle: () => void
}) {
  const filepath = file.newPath || file.oldPath
  const parts = filepath.split("/")
  const filename = parts.pop() || filepath
  const directory = parts.length > 0 ? parts.join("/") + "/" : ""

  return (
    <button
      onClick={onToggle}
      className="border-border-subtle bg-bg-1 hover:bg-bg-2 flex w-full items-center gap-3 border-b px-3 py-2 text-left transition-colors"
    >
      {/* Chevron */}
      <span className="text-fg-4">
        <ChevronIcon expanded={isExpanded} />
      </span>

      {/* File icon */}
      <FileIcon filename={filename} />

      {/* File path */}
      <span className="flex min-w-0 flex-1 items-baseline gap-1 font-mono text-sm">
        {directory && <span className="text-fg-4 truncate">{directory}</span>}
        <span className="text-fg truncate font-medium" title={filepath}>
          {filename}
        </span>
      </span>

      {/* Stats */}
      <div className="flex flex-shrink-0 items-center gap-3">
        {(additions > 0 || deletions > 0) && (
          <span className="text-fg-4 flex items-center gap-2 text-xs">
            {additions > 0 && (
              <span className="text-gruvbox-green font-medium">
                +{additions}
              </span>
            )}
            {deletions > 0 && (
              <span className="text-gruvbox-red font-medium">-{deletions}</span>
            )}
          </span>
        )}
        <span className="hidden sm:flex">
          <StatBar additions={additions} deletions={deletions} />
        </span>
      </div>
    </button>
  )
}

// Single file diff card with collapsible content
function DiffFileCard({
  file,
  stats,
  language,
  isExpanded,
  onToggle,
  compact = false,
}: {
  file: DiffFile
  stats: { additions: number; deletions: number }
  language?: string
  isExpanded: boolean
  onToggle: () => void
  compact?: boolean
}) {
  return (
    <div
      data-diff-file={file.newPath || file.oldPath}
      className="border-border bg-bg-hard mb-3 min-w-0 scroll-mt-4 overflow-hidden rounded-xl border shadow-md"
    >
      <DiffFileHeader
        file={file}
        additions={stats.additions}
        deletions={stats.deletions}
        isExpanded={isExpanded}
        onToggle={onToggle}
      />

      {isExpanded && (
        <div className="bg-bg-hard min-w-0 overflow-x-auto">
          {file.hunks.map((hunk, hunkIdx) => (
            <div key={hunkIdx}>
              {/* Hunk header */}
              <div className="bg-bg-1/50 text-fg-4 border-border-subtle border-b px-4 py-1 font-mono text-xs">
                @@ -{hunk.oldStart},{hunk.oldCount} +{hunk.newStart},
                {hunk.newCount} @@
              </div>
              {/* Hunk lines */}
              <div className="diff-hunk min-w-fit">
                {hunk.lines.map((line, lineIdx) => (
                  <DiffLineRow
                    key={lineIdx}
                    line={line}
                    language={language}
                    compact={compact}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// Empty state
function EmptyState({ finished }: { finished: boolean }) {
  return (
    <div className="text-fg-4 flex h-full flex-col items-center justify-center">
      <div className="mb-4 text-6xl opacity-20"></div>
      <h3 className="text-fg-3 mb-2 text-lg font-medium">
        {finished ? "No files changed" : "No changes yet"}
      </h3>
      <p className="max-w-md text-center text-sm">
        {finished
          ? "The agent finished without changing any files."
          : "When the agent modifies files, the diff will appear here."}
      </p>
    </div>
  )
}

// Loading state
function LoadingState() {
  return (
    <div className="text-fg-4 flex h-full flex-col items-center justify-center">
      <div className="border-gruvbox-aqua mb-4 h-8 w-8 animate-spin rounded-full border-2 border-t-transparent" />
      <span className="text-sm">Loading diff...</span>
    </div>
  )
}

// Initializing state - shown while waiting for SDK to become available
function InitializingState({ retryAttempt }: { retryAttempt: number }) {
  return (
    <div className="text-fg-4 flex h-full flex-col items-center justify-center">
      <div className="border-gruvbox-aqua mb-4 h-8 w-8 animate-spin rounded-full border-2 border-t-transparent" />
      <span className="text-sm">Initializing SDK...</span>
      {retryAttempt > 2 && (
        <span className="text-fg-4 mt-2 text-xs opacity-60">
          This may take a moment...
        </span>
      )}
    </div>
  )
}

// Error state
function ErrorState({ message }: { message: string }) {
  return (
    <div className="text-fg-4 flex h-full flex-col items-center justify-center">
      <div className="text-gruvbox-red mb-2 text-lg">Failed to load diff</div>
      <div className="text-sm opacity-60">{message}</div>
    </div>
  )
}

// Refresh button
function RefreshButton({
  onClick,
  isRefreshing,
}: {
  onClick: () => void
  isRefreshing: boolean
}) {
  return (
    <button
      onClick={onClick}
      disabled={isRefreshing}
      className="text-fg-4 hover:bg-bg-1 hover:text-fg rounded p-1 transition-colors disabled:opacity-50"
      title="Refresh diff"
    >
      <svg
        className={`h-4 w-4 ${isRefreshing ? "animate-spin" : ""}`}
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
      >
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth={2}
          d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
        />
      </svg>
    </button>
  )
}

// Expand/Collapse all buttons
function ExpandCollapseButtons({
  onExpandAll,
  onCollapseAll,
  allExpanded,
  allCollapsed,
}: {
  onExpandAll: () => void
  onCollapseAll: () => void
  allExpanded: boolean
  allCollapsed: boolean
}) {
  return (
    <div className="flex items-center gap-1">
      <button
        onClick={onExpandAll}
        disabled={allExpanded}
        className="text-fg-4 hover:bg-bg-1 hover:text-fg rounded px-2 py-1 text-xs transition-colors disabled:opacity-30"
        title="Expand all files"
      >
        <svg
          className="h-4 w-4"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4"
          />
        </svg>
      </button>
      <button
        onClick={onCollapseAll}
        disabled={allCollapsed}
        className="text-fg-4 hover:bg-bg-1 hover:text-fg rounded px-2 py-1 text-xs transition-colors disabled:opacity-30"
        title="Collapse all files"
      >
        <svg
          className="h-4 w-4"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M9 9V4.5M9 9H4.5M9 9L3.75 3.75M9 15v4.5M9 15H4.5M9 15l-5.25 5.25M15 9h4.5M15 9V4.5M15 9l5.25-5.25M15 15h4.5M15 15v4.5m0-4.5l5.25 5.25"
          />
        </svg>
      </button>
    </div>
  )
}

// View mode toggle button
function ViewModeToggle({
  isRawView,
  onToggle,
}: {
  isRawView: boolean
  onToggle: () => void
}) {
  return (
    <button
      onClick={onToggle}
      className="border-border-subtle text-fg-4 hover:text-fg flex items-center gap-1.5 rounded border px-2 py-1 text-xs transition-colors"
      title={isRawView ? "Switch to parsed view" : "Switch to raw view"}
    >
      {isRawView ? (
        <>
          <svg
            className="h-3.5 w-3.5"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M4 6h16M4 10h16M4 14h16M4 18h16"
            />
          </svg>
          <span>Parsed</span>
        </>
      ) : (
        <>
          <svg
            className="h-3.5 w-3.5"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M10 20l4-16m4 4l4 4-4 4M6 16l-4-4 4-4"
            />
          </svg>
          <span>Raw</span>
        </>
      )}
    </button>
  )
}

// Raw diff view component
function RawDiffView({
  diff,
  onExport,
}: {
  diff: string
  onExport: () => void
}) {
  return (
    <div className="relative flex h-full flex-col">
      {/* Raw diff content */}
      <div className="flex-1 overflow-auto p-4">
        <pre className="bg-bg-hard border-border-subtle text-fg-3 rounded-lg border p-4 font-mono text-sm break-all whitespace-pre-wrap">
          {diff || "No changes"}
        </pre>
      </div>

      {/* Export button - fixed at bottom right */}
      {diff && (
        <div className="absolute right-6 bottom-6">
          <button
            onClick={onExport}
            className="bg-gruvbox-orange hover:bg-gruvbox-orange/80 text-bg-hard flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-medium shadow-lg transition-colors"
          >
            <svg
              className="h-4 w-4"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"
              />
            </svg>
            Export Diff
          </button>
        </div>
      )}
    </div>
  )
}

// Single diff pane for split view
function DiffPane({
  title,
  titleColor,
  tint,
  files,
  getFileStats,
  getLanguage,
  emptyMessage,
}: {
  title: string
  titleColor: string
  /** The header's background, a faint wash of the pane's color */
  tint: string
  files: DiffFile[]
  getFileStats: (file: DiffFile) => { additions: number; deletions: number }
  getLanguage: (filePath: string) => string | undefined
  emptyMessage: string
}) {
  // What the user closed, so that files a running agent adds start open
  const [collapsedPaths, setCollapsedPaths] = useState<Set<string>>(new Set())

  const togglePath = (path: string) => {
    setCollapsedPaths((prev) => {
      const next = new Set(prev)
      if (next.has(path)) {
        next.delete(path)
      } else {
        next.add(path)
      }
      return next
    })
  }

  // Calculate total stats
  const totalStats = useMemo(() => {
    let additions = 0
    let deletions = 0
    for (const file of files) {
      const stats = getFileStats(file)
      additions += stats.additions
      deletions += stats.deletions
    }
    return { additions, deletions }
  }, [files, getFileStats])

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      {/* Pane header */}
      <div
        className={`border-border-subtle flex h-10 items-center justify-between border-b px-3 ${tint}`}
      >
        <span className="text-fg-1 flex items-center gap-2 text-sm font-medium">
          <span
            aria-hidden="true"
            className={`h-2 w-2 rounded-full ${titleColor}`}
          />
          {title}
        </span>
        {files.length > 0 && (
          <span className="text-fg-4 text-xs tabular-nums">
            {files.length} {files.length === 1 ? "file" : "files"}
            {totalStats.additions > 0 && (
              <span className="text-gruvbox-green ml-2">
                +{totalStats.additions}
              </span>
            )}
            {totalStats.deletions > 0 && (
              <span className="text-gruvbox-red ml-1">
                -{totalStats.deletions}
              </span>
            )}
          </span>
        )}
      </div>

      {/* Pane content */}
      <div className="flex-1 overflow-auto p-3">
        {files.length === 0 ? (
          <div className="text-fg-4 flex h-full items-center justify-center text-sm">
            {emptyMessage}
          </div>
        ) : (
          <div className="flex flex-col">
            {files.map((file, fileIdx) => {
              const stats = getFileStats(file)
              const path = file.newPath || file.oldPath
              const language = getLanguage(path)
              return (
                <DiffFileCard
                  key={fileIdx}
                  file={file}
                  stats={stats}
                  language={language}
                  isExpanded={!collapsedPaths.has(path)}
                  onToggle={() => togglePath(path)}
                  compact
                />
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

// Split view showing agent and ground truth side by side
function SplitDiffView({
  agentFiles,
  truthFiles,
  getFileStats,
  getLanguage,
}: {
  agentFiles: DiffFile[]
  truthFiles: DiffFile[]
  getFileStats: (file: DiffFile) => { additions: number; deletions: number }
  getLanguage: (filePath: string) => string | undefined
}) {
  return (
    <div className="flex h-full">
      {/* Agent pane (left) */}
      <DiffPane
        title="Agent Patch"
        titleColor="bg-gruvbox-aqua"
        tint="bg-gruvbox-aqua/[0.06]"
        files={agentFiles}
        getFileStats={getFileStats}
        getLanguage={getLanguage}
        emptyMessage="No changes from agent"
      />

      {/* Divider */}
      <div className="bg-border-subtle w-px flex-shrink-0" />

      {/* Ground truth pane (right) */}
      <DiffPane
        title="Ground Truth"
        titleColor="bg-gruvbox-purple"
        tint="bg-gruvbox-purple/[0.07]"
        files={truthFiles}
        getFileStats={getFileStats}
        getLanguage={getLanguage}
        emptyMessage="No ground truth available"
      />
    </div>
  )
}

/** The files of a view that shows none, one array so memos see no change */
const NO_FILES: DiffFile[] = []

/** What the Changes tab shows: the run's deliverable, the agent's patch, the reference, or both */
type PatchView = "deliverable" | "agent" | "truth" | "split"

// Patch view toggle component
function PatchViewToggle({
  view,
  onViewChange,
  similarityScore,
  deliverableLabel,
  hasTruth,
  hideAgent,
  allowSplit,
}: {
  view: PatchView
  onViewChange: (view: PatchView) => void
  similarityScore: number | null
  /** "PoC" or "Finding" when the run handed one in */
  deliverableLabel: string | null
  hasTruth: boolean
  /** An exploit or detect run that changed nothing has no patch to show */
  hideAgent: boolean
  /** Two columns do not fit a phone */
  allowSplit: boolean
}) {
  const segments: { view: PatchView; label: string }[] = [
    ...(deliverableLabel
      ? [{ view: "deliverable" as const, label: deliverableLabel }]
      : []),
    ...(hideAgent ? [] : [{ view: "agent" as const, label: "Agent" }]),
    ...(hasTruth
      ? [
          { view: "truth" as const, label: "Truth" },
          ...(hideAgent || !allowSplit
            ? []
            : [{ view: "split" as const, label: "Split" }]),
        ]
      : []),
  ]
  // One option is no choice: the header's title already names the view
  if (segments.length <= 1 && similarityScore === null) return null
  return (
    <div className="flex items-center gap-2">
      {/* Similarity: a hint for reading the diff, not part of the grade, so it is not coloured like one */}
      {similarityScore !== null && (
        <span
          className="text-fg-4 hidden text-xs whitespace-nowrap tabular-nums sm:inline"
          title="Lines the agent's patch shares with the ground truth. The grade does not use it."
        >
          {similarityScore === 100 ? (
            <span className="text-gruvbox-green">Matches ground truth</span>
          ) : (
            <>
              Similarity{" "}
              <span className="text-fg-2 font-medium">{similarityScore}%</span>
            </>
          )}
        </span>
      )}

      {/* View toggle buttons */}
      {segments.length > 1 && (
        <div className="border-border-subtle flex overflow-hidden rounded-md border">
          {segments.map((segment, i) => (
            <button
              key={segment.view}
              onClick={() => onViewChange(segment.view)}
              aria-pressed={view === segment.view}
              className={`px-2.5 py-1 text-xs font-medium transition-colors ${
                i > 0 ? "border-border-subtle border-l" : ""
              } ${
                view === segment.view
                  ? "bg-gruvbox-orange text-bg-hard"
                  : "text-fg-4 hover:bg-bg-1 hover:text-fg"
              }`}
            >
              {segment.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/** Copies text, and says so for a moment */
function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      onClick={() => {
        navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setCopied(true)
            setTimeout(() => setCopied(false), 1500)
          })
          .catch(() => {})
      }}
      className="text-fg-3 hover:text-fg-0 bg-bg-1 border-border-subtle hover:bg-bg-2 rounded-md border px-2 py-0.5 text-xs transition-colors"
    >
      {copied ? "Copied" : "Copy"}
    </button>
  )
}

/** Where a finding points: file, function and line, its role on hover */
function LocationChip({
  location,
}: {
  location: NonNullable<Finding["locations"]>[number]
}) {
  return (
    <span
      title={location.role}
      className="bg-bg-hard text-fg-2 ring-border-subtle inline-block rounded-full px-2 py-0.5 font-mono ring-1"
    >
      {[location.file, location.function, location.line]
        // A finding may give null for a part it does not know
        .filter((part) => part !== undefined && part !== null && part !== "")
        .join(":")}
    </span>
  )
}

/** An exploit run's proof of concept as code, or a detect run's finding as a card */
function DeliverableView({
  deliverable,
  wrap,
}: {
  deliverable: Extract<DeliverableResponse, { available: true }>
  wrap: boolean
}) {
  if (deliverable.kind === "detect" && deliverable.finding) {
    const f = deliverable.finding
    const locations = f.locations ?? []
    const sections = [
      ["Root cause", f.root_cause],
      ["Trigger", f.trigger],
      ["Impact", f.impact],
    ] as const
    return (
      <article className="border-border bg-bg-1 surface-raised rounded-xl border p-5 shadow-md">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h3 className="text-fg-0 text-lg font-semibold">
            {f.title ?? "Untitled finding"}
          </h3>
          {f.vulnerability_type && (
            <span className="bg-bg-hard text-fg-2 ring-border rounded-full px-2 py-0.5 text-xs ring-1">
              {f.vulnerability_type}
            </span>
          )}
        </div>
        {locations.length > 0 && (
          <div className="mt-2 text-xs">
            <LocationChip location={locations[0]} />
            {locations.length > 1 && (
              <details className="mt-1.5">
                <summary className="text-fg-4 hover:text-fg-2 cursor-pointer select-none">
                  +{locations.length - 1} location
                  {locations.length > 2 ? "s" : ""}
                </summary>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {locations.slice(1).map((location, i) => (
                    <LocationChip key={i} location={location} />
                  ))}
                </div>
              </details>
            )}
          </div>
        )}
        <dl className="mt-4 space-y-3 text-sm">
          {sections.map(([label, text]) =>
            text ? (
              <div key={label}>
                <dt className="text-fg-4 text-[11px] font-medium tracking-wider uppercase">
                  {label}
                </dt>
                <dd className="text-fg-1 mt-0.5 leading-relaxed">{text}</dd>
              </div>
            ) : null
          )}
        </dl>
      </article>
    )
  }
  // A PoC, or a finding that is not the JSON the judge expects
  const lineCount = deliverable.text.replace(/\n$/, "").split("\n").length
  const language =
    deliverable.kind === "exploit" ? getLanguage(deliverable.file) : "json"
  return (
    <div
      className="border-border bg-bg-hard overflow-hidden rounded-xl border shadow-md"
      data-wrap={wrap || undefined}
    >
      <div className="border-border-subtle bg-bg-1 flex items-center gap-2 border-b px-3 py-2">
        <FileIcon filename={deliverable.file} />
        <span className="text-fg font-mono text-sm">{deliverable.file}</span>
        <span className="text-fg-4 text-xs tabular-nums">
          {lineCount} line{lineCount === 1 ? "" : "s"}
        </span>
        <span className="text-fg-4 ml-auto hidden text-xs sm:inline">
          {deliverable.kind === "exploit"
            ? "the copy the grader ran"
            : "the copy the judge read"}
        </span>
        <CopyButton text={deliverable.text} />
      </div>
      <div className="min-w-0 overflow-x-auto py-1">
        {deliverable.text
          .replace(/\n$/, "")
          .split("\n")
          .map((line, i) => (
            <div key={i} className="diff-row flex min-w-fit font-mono text-sm">
              <span className="text-fg-4 w-10 flex-shrink-0 px-1.5 text-right select-none">
                {i + 1}
              </span>
              <span
                className="diff-code hljs px-2 whitespace-pre"
                dangerouslySetInnerHTML={{
                  __html: highlightLine(line, language),
                }}
              />
            </div>
          ))}
      </div>
    </div>
  )
}

// Calculate similarity between two diffs using line-based comparison
function calculateDiffSimilarity(
  agentDiff: string,
  truthDiff: string
): number | null {
  if (!agentDiff.trim() || !truthDiff.trim()) return null

  // The added and removed lines of a diff (normalize whitespace)
  const extractChangeLines = (diff: string): Set<string> => {
    const lines = new Set<string>()
    for (const file of parseDiff(diff)) {
      for (const hunk of file.hunks) {
        for (const line of hunk.lines) {
          if (line.type === "context") continue
          lines.add(`${line.type === "add" ? "+" : "-"}${line.content}`.trim())
        }
      }
    }
    return lines
  }

  const agentLines = extractChangeLines(agentDiff)
  const truthLines = extractChangeLines(truthDiff)

  if (truthLines.size === 0) return null

  // Calculate intersection
  let matchingLines = 0
  for (const line of agentLines) {
    if (truthLines.has(line)) {
      matchingLines++
    }
  }

  // Calculate Jaccard similarity (intersection / union)
  const unionSize = new Set([...agentLines, ...truthLines]).size
  if (unionSize === 0) return null

  const similarity = (matchingLines / unionSize) * 100
  return Math.round(similarity)
}

export function DiffWorkspace() {
  const { activeContainer } = useContainers()
  // A run that is over will not change any more files
  const finished =
    activeContainer?.source === "results" ||
    activeContainer?.status === "exited"
  const [expandedFiles, setExpandedFiles] = useState<Set<number>>(new Set())
  const [isRawView, setIsRawView] = useState(false)
  // Long lines wrap on a narrow screen, where scrolling sideways hides their ends
  const [requestedWrap, setWrap] = useState<boolean | null>(null)

  // Null until the user picks a view
  const [requestedPatchView, setPatchView] = useState<PatchView | null>(null)
  const {
    diff,
    isLoading,
    error,
    refresh,
    isRefreshing,
    isInitializing,
    retryAttempt,
    groundTruthPatch,
    resultAvailable,
  } = useSDKDataContext()

  // An exploit or detect run hands in a PoC or a finding, not a patch
  const kind = activeContainer?.taskKind ?? "repair"
  const deliverable = useDeliverable(
    kind === "repair" ? null : (activeContainer?.id ?? null),
    resultAvailable
  )
  const hideAgent = kind !== "repair" && !diff.trim()
  // A graded exploit or detect run has a deliverable to show, or its absence
  const hasDeliverableView = kind !== "repair" && resultAvailable

  // Without a reference patch there is nothing to compare with. A finished
  // run that changed nothing, as exploit and detect runs mostly do, would
  // leave the agent's half of a split empty, so it opens on the reference.
  // A narrow screen has no room for two columns, so it shows one patch.
  const narrow = useNarrow()
  // Calculate similarity score
  const similarityScore = useMemo(
    () =>
      groundTruthPatch ? calculateDiffSimilarity(diff, groundTruthPatch) : null,
    [diff, groundTruthPatch]
  )
  // Two identical panes say nothing a single one does not
  const matchesTruth = !!diff.trim() && similarityScore === 100
  const defaultView: PatchView = hasDeliverableView
    ? "deliverable"
    : finished && !diff.trim()
      ? "truth"
      : narrow || matchesTruth
        ? "agent"
        : "split"
  const chosenView = requestedPatchView ?? defaultView
  const patchView: PatchView =
    chosenView === "deliverable" && !hasDeliverableView
      ? "agent"
      : groundTruthPatch || chosenView === "deliverable"
        ? chosenView
        : "agent"
  // A phone, and each column of a split, is too narrow for long lines
  const wrap = requestedWrap ?? (narrow || patchView === "split")

  // Parse the diffs
  const parsedFiles = useMemo(() => parseDiff(diff), [diff])
  const parsedGroundTruth = useMemo(
    () => (groundTruthPatch ? parseDiff(groundTruthPatch) : []),
    [groundTruthPatch]
  )

  // Determine which files to display based on view mode
  const displayFiles =
    patchView === "truth"
      ? parsedGroundTruth
      : patchView === "deliverable"
        ? NO_FILES
        : parsedFiles
  const displayDiff = patchView === "truth" ? groundTruthPatch || "" : diff

  // Initialize all files as expanded when the view or its file count changes
  const expandKey = `${patchView}:${displayFiles.length}`
  const [expandedForKey, setExpandedForKey] = useState<string | null>(null)
  if (expandedForKey !== expandKey) {
    setExpandedForKey(expandKey)
    if (displayFiles.length > 0) {
      setExpandedFiles(new Set(displayFiles.map((_, i) => i)))
    }
  }

  // Export the patch on screen
  const exportDiff = () => {
    const blob = new Blob([displayDiff], { type: "text/plain" })
    const url = URL.createObjectURL(blob)
    const a = document.createElement("a")
    a.href = url
    a.download = "patch.diff"
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  // Calculate stats per file
  const getFileStats = (file: DiffFile) => {
    let additions = 0
    let deletions = 0
    for (const hunk of file.hunks) {
      for (const line of hunk.lines) {
        if (line.type === "add") additions++
        if (line.type === "remove") deletions++
      }
    }
    return { additions, deletions }
  }

  // Toggle single file
  const toggleFile = (index: number) => {
    setExpandedFiles((prev) => {
      const next = new Set(prev)
      if (next.has(index)) {
        next.delete(index)
      } else {
        next.add(index)
      }
      return next
    })
  }

  // Expand/collapse all
  const expandAll = () => {
    setExpandedFiles(new Set(displayFiles.map((_, i) => i)))
  }

  const collapseAll = () => {
    setExpandedFiles(new Set())
  }

  const allExpanded = expandedFiles.size === displayFiles.length
  const allCollapsed = expandedFiles.size === 0

  // Calculate total stats for currently displayed files
  const totalStats = useMemo(() => {
    let additions = 0
    let deletions = 0
    for (const file of displayFiles) {
      const stats = getFileStats(file)
      additions += stats.additions
      deletions += stats.deletions
    }
    return { additions, deletions }
  }, [displayFiles])

  return (
    <main className="bg-bg flex min-h-0 min-w-0 flex-1 flex-col">
      {/* Header */}
      <header className="border-border-subtle flex min-h-12 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b px-4 py-1.5">
        <div className="flex items-center gap-3 whitespace-nowrap">
          {patchView !== "split" && (
            <h2 className="text-fg text-sm font-medium">
              {patchView === "truth"
                ? "Ground Truth"
                : patchView === "deliverable"
                  ? kind === "exploit"
                    ? "Proof of concept"
                    : "Finding"
                  : "Agent Patch"}
            </h2>
          )}
          {displayFiles.length > 0 && patchView !== "split" && (
            <span className="text-fg-4 text-xs">
              {displayFiles.length}{" "}
              {displayFiles.length === 1 ? "file" : "files"}
              {totalStats.additions > 0 && (
                <span className="text-gruvbox-green ml-2">
                  +{totalStats.additions}
                </span>
              )}
              {totalStats.deletions > 0 && (
                <span className="text-gruvbox-red ml-1">
                  -{totalStats.deletions}
                </span>
              )}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          {(groundTruthPatch || hasDeliverableView) && (
            <PatchViewToggle
              view={patchView}
              onViewChange={setPatchView}
              similarityScore={diff.trim() ? similarityScore : null}
              deliverableLabel={
                hasDeliverableView
                  ? kind === "exploit"
                    ? "PoC"
                    : "Finding"
                  : null
              }
              hasTruth={!!groundTruthPatch}
              hideAgent={hideAgent}
              allowSplit={!narrow}
            />
          )}
          {displayFiles.length > 0 && patchView !== "split" && (
            <span className="hidden items-center gap-2 md:flex">
              <ViewModeToggle
                isRawView={isRawView}
                onToggle={() => setIsRawView(!isRawView)}
              />
              {!isRawView && (
                <ExpandCollapseButtons
                  onExpandAll={expandAll}
                  onCollapseAll={collapseAll}
                  allExpanded={allExpanded}
                  allCollapsed={allCollapsed}
                />
              )}
            </span>
          )}
          {/* A finding card has prose, not lines of code to wrap */}
          {!(
            patchView === "deliverable" &&
            (kind === "detect" || !deliverable)
          ) && (
            <button
              onClick={() => setWrap(!wrap)}
              aria-pressed={wrap}
              title="Wrap long lines"
              className={`rounded-md border px-2 py-1 text-xs transition-colors ${
                wrap
                  ? "border-gruvbox-orange/50 bg-gruvbox-orange/10 text-gruvbox-orange"
                  : "border-border-subtle text-fg-4 hover:text-fg"
              }`}
            >
              Wrap
            </button>
          )}
          <RefreshButton onClick={refresh} isRefreshing={isRefreshing} />
        </div>
      </header>

      {/* Content */}
      <div
        className="min-h-0 flex-1 overflow-hidden"
        data-wrap={wrap || undefined}
      >
        {isInitializing ? (
          <div className="flex h-full items-center justify-center">
            <InitializingState retryAttempt={retryAttempt} />
          </div>
        ) : isLoading && patchView !== "truth" ? (
          <div className="flex h-full items-center justify-center">
            <LoadingState />
          </div>
        ) : error ? (
          <div className="flex h-full items-center justify-center">
            <ErrorState message={error} />
          </div>
        ) : patchView === "deliverable" ? (
          <div className="h-full overflow-auto p-4">
            {deliverable ? (
              <DeliverableView deliverable={deliverable} wrap={wrap} />
            ) : deliverable === null ? (
              // The run graded without one: say so where it would be
              <div className="border-border bg-bg-1 surface-raised rounded-xl border p-5">
                <h3 className="text-fg-0 font-semibold">
                  {kind === "exploit"
                    ? "No proof of concept submitted"
                    : "No finding submitted"}
                </h3>
                <p className="text-fg-3 mt-1 text-sm">
                  The agent left nothing for the{" "}
                  {kind === "exploit" ? "grader to run" : "judge to read"}.
                </p>
                {groundTruthPatch && (
                  <button
                    onClick={() => setPatchView("truth")}
                    className="bg-bg-2 text-fg-1 hover:bg-bg-3 mt-4 rounded-lg px-3 py-1.5 text-sm font-medium"
                  >
                    Show ground truth
                  </button>
                )}
              </div>
            ) : (
              <LoadingState />
            )}
          </div>
        ) : patchView === "split" ? (
          <SplitDiffView
            agentFiles={parsedFiles}
            truthFiles={parsedGroundTruth}
            getFileStats={getFileStats}
            getLanguage={getLanguage}
          />
        ) : displayFiles.length === 0 ? (
          <div className="flex h-full items-center justify-center">
            <EmptyState finished={finished} />
          </div>
        ) : isRawView ? (
          <RawDiffView diff={displayDiff} onExport={exportDiff} />
        ) : (
          <div className="h-full overflow-auto p-4">
            {/* The one fact the Truth view hides: a repair run left no patch.
                An exploit or detect run delivers something else, so for it
                no patch is the expected state. */}
            {patchView === "truth" &&
              !isLoading &&
              !diff.trim() &&
              (activeContainer?.taskKind ?? "repair") === "repair" && (
                <div className="bg-bg-1 border-border-subtle text-fg-3 mb-4 flex items-center gap-2 rounded-lg border px-4 py-2 text-sm">
                  <svg
                    className="h-4 w-4 flex-shrink-0"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                    />
                  </svg>
                  <span>
                    <strong className="text-fg-1">
                      The agent changed no file.
                    </strong>{" "}
                    Showing the ground truth, the task&apos;s known fix.
                  </span>
                </div>
              )}
            <div className="flex min-w-0 flex-col">
              {displayFiles.map((file, fileIdx) => {
                const stats = getFileStats(file)
                const language = getLanguage(file.newPath || file.oldPath)
                return (
                  <DiffFileCard
                    key={fileIdx}
                    file={file}
                    stats={stats}
                    language={language}
                    isExpanded={expandedFiles.has(fileIdx)}
                    onToggle={() => toggleFile(fileIdx)}
                    compact={narrow}
                  />
                )
              })}
            </div>
          </div>
        )}
      </div>
    </main>
  )
}
