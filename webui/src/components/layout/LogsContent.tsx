/**
 * Logs Content - Container logs viewer
 *
 * Displays the container's logs, as the runner backend has them.
 * Streams logs in real-time with auto-scroll functionality.
 */

import { useState, useEffect, useRef, useCallback, useMemo } from "react"
import { useContainerLogs } from "../../hooks/useContainerLogs"
import { useContainers } from "../../context/useContainers"

interface LogsContentProps {
  /** Container ID to show logs for */
  containerId: string | null
  /** Told the number of lines and whether they still stream, which the Logs tab shows */
  onLogCountChange?: (count: number, live: boolean) => void
}

export function LogsContent({
  containerId,
  onLogCountChange,
}: LogsContentProps) {
  const [isAtBottom, setIsAtBottom] = useState(true)
  const logsEndRef = useRef<HTMLDivElement>(null)
  const logsContainerRef = useRef<HTMLDivElement>(null)
  const { logs, isConnected, error } = useContainerLogs(containerId)
  const { containers } = useContainers()
  // A run that is not running has all the logs it will have: nothing streams
  const isLive =
    containers.find((c) => c.id === containerId)?.status === "running"

  useEffect(() => {
    onLogCountChange?.(logs.length, isConnected && isLive)
  }, [logs.length, isConnected, isLive, onLogCountChange])

  // The files a finished run's log joins, each under a "==> name <==" line
  const sections = useMemo(
    () =>
      logs
        .filter((line) => /^==> .+ <==$/.test(line))
        .map((line) => line.slice(4, -4)),
    [logs]
  )
  const [activeSection, setActiveSection] = useState<string | null>(null)

  // Where the reader is: at the end or not, and in which file. Measured after
  // every scroll, jump and new line, since a jump to where the view already
  // is fires no scroll event.
  const measure = useCallback((box: HTMLElement) => {
    const { scrollTop, scrollHeight, clientHeight } = box
    setIsAtBottom(scrollHeight - scrollTop - clientHeight < 50)
    let current: string | null = null
    for (const el of box.querySelectorAll<HTMLElement>("[data-log-section]")) {
      if (el.offsetTop - box.offsetTop <= scrollTop + 16) {
        current = el.dataset.logSection ?? null
      }
    }
    setActiveSection(current)
  }, [])

  const showSection = useCallback(
    (name: string) => {
      const box = logsContainerRef.current
      box
        ?.querySelector<HTMLElement>(`[data-log-section="${CSS.escape(name)}"]`)
        ?.scrollIntoView({ block: "start" })
      if (box) requestAnimationFrame(() => measure(box))
    },
    [measure]
  )

  useEffect(() => {
    const box = logsContainerRef.current
    if (!box) return
    const frame = requestAnimationFrame(() => measure(box))
    return () => cancelAnimationFrame(frame)
  }, [logs.length, measure])

  // A finished run opens on the evaluator's log, where its grade comes from
  const sectionsKey = sections.join("|")
  useEffect(() => {
    if (isLive || !sectionsKey.includes("evaluator.log")) return
    const evaluator = sectionsKey
      .split("|")
      .find((n) => n.includes("evaluator"))
    if (evaluator) showSection(evaluator)
  }, [isLive, sectionsKey, showSection])

  // A live log follows its end while the user is there; a finished one
  // opens at its start, as its end is only the grade the card already shows
  useEffect(() => {
    if (logsEndRef.current && logs.length > 0 && isAtBottom && isLive) {
      logsEndRef.current.scrollIntoView({ behavior: "smooth" })
    }
  }, [logs, isAtBottom, isLive])

  const handleScroll = useCallback(
    (e: React.UIEvent<HTMLDivElement>) => measure(e.currentTarget),
    [measure]
  )

  // Jump to bottom
  const jumpToBottom = useCallback(() => {
    if (logsEndRef.current) {
      logsEndRef.current.scrollIntoView({ behavior: "smooth" })
      setIsAtBottom(true)
    }
  }, [])

  return (
    <div className="bg-bg-hard relative flex h-full flex-col">
      {/* State and actions float over the log, which keeps every row for lines */}
      <div className="pointer-events-none absolute top-2 right-4 z-10 flex items-center gap-2">
        <div className="pointer-events-auto flex items-center gap-2">
          {containerId && (
            <>
              {/* A finished or streaming log says so on its tab; only trouble shows here */}
              {isConnected ? null : error ? (
                <span className="bg-gruvbox-red/20 text-gruvbox-red rounded px-2 py-0.5 text-xs font-medium">
                  Error
                </span>
              ) : (
                <span className="bg-gruvbox-yellow/20 text-gruvbox-yellow flex items-center gap-1.5 rounded px-2 py-0.5 text-xs font-medium">
                  <span className="bg-gruvbox-yellow h-1.5 w-1.5 animate-pulse rounded-full" />
                  Connecting
                </span>
              )}
            </>
          )}
        </div>
      </div>

      {/* The files a finished run kept, to jump between, and the way back down */}
      {(sections.length > 0 || (!isAtBottom && logs.length > 0)) && (
        <div className="border-border-subtle bg-bg-hard flex flex-shrink-0 items-center gap-1.5 border-b px-3 py-1.5">
          {sections.map((name) => (
            <button
              key={name}
              onClick={() => showSection(name)}
              aria-current={activeSection === name ? "true" : undefined}
              className={`rounded-full px-2.5 py-0.5 text-xs ring-1 transition-colors ${
                activeSection === name
                  ? "bg-gruvbox-orange/12 text-gruvbox-orange ring-gruvbox-orange/40"
                  : "bg-bg-1 text-fg-3 ring-border-subtle hover:text-fg-0 hover:ring-gruvbox-orange/40"
              }`}
            >
              {name}
            </button>
          ))}
          <span className="ml-auto" />
          {!isAtBottom && logs.length > 0 && (
            <button
              onClick={jumpToBottom}
              className="text-fg-3 hover:text-fg bg-bg-1 border-border-subtle flex items-center gap-1 rounded border px-2 py-0.5 text-xs transition-colors"
              title="Jump to bottom"
            >
              <svg
                className="h-3 w-3"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M19 14l-7 7m0 0l-7-7m7 7V3"
                />
              </svg>
              Bottom
            </button>
          )}
        </div>
      )}

      {/* Logs container */}
      <div
        ref={logsContainerRef}
        onScroll={handleScroll}
        className="bg-bg-hard flex-1 overflow-y-auto p-3 font-mono text-xs"
      >
        {!containerId ? (
          <div className="text-fg-4 flex h-full flex-col items-center justify-center">
            <svg
              className="mb-4 h-12 w-12 opacity-20"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={1.5}
                d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4"
              />
            </svg>
            <p className="mb-2 text-sm">No container selected</p>
            <p className="text-center text-xs opacity-60">
              Attach to a container to view its logs
            </p>
          </div>
        ) : logs.length === 0 ? (
          <div className="text-fg-4 flex h-full flex-col items-center justify-center">
            <svg
              className="mb-4 h-12 w-12 opacity-20"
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
            <p className="mb-2 text-sm">
              {isConnected
                ? "No logs yet"
                : error
                  ? "Connection error"
                  : "Connecting..."}
            </p>
            <p className="text-center text-xs opacity-60">
              {error || "Waiting for container logs"}
            </p>
          </div>
        ) : (
          <div className="space-y-0.5">
            {logs.map((line, i) => (
              <LogLine key={i} line={line} />
            ))}
            <div ref={logsEndRef} />
          </div>
        )}
      </div>
    </div>
  )
}

// Log line with syntax coloring
function LogLine({ line }: { line: string }) {
  let className = "text-fg-3"

  if (line.includes("[ssebench]")) {
    className = "text-gruvbox-aqua"
  } else if (line.includes("ERROR") || line.includes("error:")) {
    className = "text-gruvbox-red"
  } else if (line.includes("WARNING") || line.includes("warning:")) {
    className = "text-gruvbox-yellow"
  } else if (/^==> .+ <==$/.test(line)) {
    // A file's section in the logs a finished run kept
    return (
      <div
        data-log-section={line.slice(4, -4)}
        className="text-gruvbox-orange/80 border-border-subtle mt-2 scroll-mt-2 border-t pt-2 font-semibold first:mt-0 first:border-t-0 first:pt-0"
      >
        {line}
      </div>
    )
  } else if (line.startsWith("#")) {
    // Docker build steps
    className = "text-fg-4"
  }

  return <div className={className}>{line}</div>
}
