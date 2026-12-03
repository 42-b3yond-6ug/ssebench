/**
 * Whether the viewport is too narrow for the sidebar and two docks side by
 * side: below Tailwind's `md` breakpoint, as on a phone.
 */

import { useSyncExternalStore } from "react"

const QUERY = "(max-width: 767px)"

function subscribe(onChange: () => void): () => void {
  const media = window.matchMedia(QUERY)
  media.addEventListener("change", onChange)
  return () => media.removeEventListener("change", onChange)
}

export function useNarrow(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => window.matchMedia(QUERY).matches,
    () => false
  )
}
