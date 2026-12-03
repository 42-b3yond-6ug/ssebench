/**
 * Base Modal Component
 *
 * Reusable modal wrapper with resizable dimensions, backdrop, and keyboard shortcuts.
 * Provides consistent modal experience across the application.
 */

import { useEffect, useState, useRef, useCallback } from "react"

interface BaseModalProps {
  isOpen: boolean
  onClose: () => void
  /** The dialog's accessible name */
  label: string
  children: React.ReactNode
  defaultWidth?: number
  defaultHeight?: number
  minWidth?: number
  minHeight?: number
  maxWidth?: number
  maxHeight?: number
}

export function BaseModal({
  isOpen,
  onClose,
  label,
  children,
  defaultWidth = 1200,
  defaultHeight = 750,
  minWidth = 800,
  minHeight = 500,
  maxWidth,
  maxHeight,
}: BaseModalProps) {
  const [size, setSize] = useState({
    width: defaultWidth,
    height: defaultHeight,
  })
  const [isResizing, setIsResizing] = useState(false)
  const modalRef = useRef<HTMLDivElement>(null)
  const resizeStartRef = useRef({ x: 0, y: 0, width: 0, height: 0, edge: "" })

  // Calculate max dimensions based on viewport
  const viewportMaxWidth = maxWidth ?? window.innerWidth * 0.95
  const viewportMaxHeight = maxHeight ?? window.innerHeight * 0.9

  // Reset size each time the modal opens
  const [wasOpen, setWasOpen] = useState(isOpen)
  if (isOpen !== wasOpen) {
    setWasOpen(isOpen)
    if (isOpen) setSize({ width: defaultWidth, height: defaultHeight })
  }

  // Handle escape key
  useEffect(() => {
    if (!isOpen) return

    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isResizing) {
        onClose()
      }
    }

    document.addEventListener("keydown", handleEscape)
    return () => document.removeEventListener("keydown", handleEscape)
  }, [isOpen, onClose, isResizing])

  // Focus moves into the dialog when it opens, stays there on Tab, and goes
  // back to whatever had it when the dialog closes
  useEffect(() => {
    if (!isOpen) return
    const opener = document.activeElement as HTMLElement | null
    // A field marked data-autofocus takes it (so typing filters at once), else the dialog
    ;(
      modalRef.current?.querySelector<HTMLElement>("[data-autofocus]") ??
      modalRef.current
    )?.focus()

    const trapTab = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !modalRef.current) return
      const focusable = [
        ...modalRef.current.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        ),
      ].filter((el) => el.offsetParent !== null)
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      const active = document.activeElement
      if (e.shiftKey && (active === first || active === modalRef.current)) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      }
    }
    document.addEventListener("keydown", trapTab)
    return () => {
      document.removeEventListener("keydown", trapTab)
      opener?.focus()
    }
  }, [isOpen])

  // Prevent body scroll when modal is open
  useEffect(() => {
    if (isOpen) {
      document.body.style.overflow = "hidden"
    } else {
      document.body.style.overflow = ""
    }
    return () => {
      document.body.style.overflow = ""
    }
  }, [isOpen])

  // Resize handlers
  const startResize = useCallback(
    (e: React.MouseEvent, edge: string) => {
      e.preventDefault()
      e.stopPropagation()

      setIsResizing(true)
      resizeStartRef.current = {
        x: e.clientX,
        y: e.clientY,
        width: size.width,
        height: size.height,
        edge,
      }
    },
    [size]
  )

  useEffect(() => {
    if (!isResizing) return

    const handleMouseMove = (e: MouseEvent) => {
      const { x, y, width, height, edge } = resizeStartRef.current
      const deltaX = e.clientX - x
      const deltaY = e.clientY - y

      let newWidth = width
      let newHeight = height

      // Calculate new dimensions based on edge
      if (edge.includes("right")) {
        newWidth = width + deltaX
      } else if (edge.includes("left")) {
        newWidth = width - deltaX
      }

      if (edge.includes("bottom")) {
        newHeight = height + deltaY
      } else if (edge.includes("top")) {
        newHeight = height - deltaY
      }

      // Apply constraints
      newWidth = Math.max(minWidth, Math.min(newWidth, viewportMaxWidth))
      newHeight = Math.max(minHeight, Math.min(newHeight, viewportMaxHeight))

      setSize({ width: newWidth, height: newHeight })
    }

    const handleMouseUp = () => {
      setIsResizing(false)
    }

    document.addEventListener("mousemove", handleMouseMove)
    document.addEventListener("mouseup", handleMouseUp)

    return () => {
      document.removeEventListener("mousemove", handleMouseMove)
      document.removeEventListener("mouseup", handleMouseUp)
    }
  }, [isResizing, minWidth, minHeight, viewportMaxWidth, viewportMaxHeight])

  if (!isOpen) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      {/* Backdrop */}
      <div
        className="fade-in absolute inset-0 bg-black/55 backdrop-blur-[3px]"
        onClick={onClose}
      />

      {/* Modal panel */}
      <div
        ref={modalRef}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        className="animate-in bg-bg-soft border-border relative overflow-hidden rounded-2xl border shadow-2xl outline-none"
        style={{
          width: `${size.width}px`,
          height: `${size.height}px`,
          maxWidth: `${viewportMaxWidth}px`,
          maxHeight: `${viewportMaxHeight}px`,
        }}
      >
        {children}

        {/* Resize handles */}
        {/* Top */}
        <div
          className="absolute top-0 right-0 left-0 h-1 cursor-n-resize"
          onMouseDown={(e) => startResize(e, "top")}
        />

        {/* Right */}
        <div
          className="absolute top-0 right-0 bottom-0 w-1 cursor-e-resize"
          onMouseDown={(e) => startResize(e, "right")}
        />

        {/* Bottom */}
        <div
          className="absolute right-0 bottom-0 left-0 h-1 cursor-s-resize"
          onMouseDown={(e) => startResize(e, "bottom")}
        />

        {/* Left */}
        <div
          className="absolute top-0 bottom-0 left-0 w-1 cursor-w-resize"
          onMouseDown={(e) => startResize(e, "left")}
        />

        {/* Corner handles for better UX */}
        {/* Top-left */}
        <div
          className="absolute top-0 left-0 h-3 w-3 cursor-nw-resize"
          onMouseDown={(e) => startResize(e, "top-left")}
        />

        {/* Top-right */}
        <div
          className="absolute top-0 right-0 h-3 w-3 cursor-ne-resize"
          onMouseDown={(e) => startResize(e, "top-right")}
        />

        {/* Bottom-left */}
        <div
          className="absolute bottom-0 left-0 h-3 w-3 cursor-sw-resize"
          onMouseDown={(e) => startResize(e, "bottom-left")}
        />

        {/* Bottom-right */}
        <div
          className="absolute right-0 bottom-0 h-3 w-3 cursor-se-resize"
          onMouseDown={(e) => startResize(e, "bottom-right")}
        />
      </div>
    </div>
  )
}
