/**
 * Focus for an overlay (a dialog or a drawer): it moves in when the overlay
 * opens, stays there on Tab, and goes back to whatever had it on close.
 */

import { useEffect, type RefObject } from "react"

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function useDialogFocus(
  ref: RefObject<HTMLElement | null>,
  open: boolean
): void {
  useEffect(() => {
    if (!open) return
    const opener = document.activeElement as HTMLElement | null
    // A field marked data-autofocus takes it (so typing filters at once), else the overlay
    ;(
      ref.current?.querySelector<HTMLElement>("[data-autofocus]") ?? ref.current
    )?.focus()

    const trapTab = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !ref.current) return
      const focusable = [
        ...ref.current.querySelectorAll<HTMLElement>(FOCUSABLE),
      ].filter((el) => el.offsetParent !== null)
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      const active = document.activeElement
      if (e.shiftKey && (active === first || active === ref.current)) {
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
  }, [ref, open])
}
