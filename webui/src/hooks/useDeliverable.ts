/**
 * What an exploit or detect run handed in, once it is graded.
 */

import { useEffect, useState } from "react"
import { fetchDeliverable } from "../lib/api"
import type { DeliverableResponse } from "../types/container"

/**
 * The deliverable of the run `containerId`: undefined until it is known, null
 * when the run has none. `graded` asks again once the grade arrives, which is
 * when the grader has kept its copy.
 */
export function useDeliverable(
  containerId: string | null,
  graded: boolean
): Extract<DeliverableResponse, { available: true }> | null | undefined {
  const [loaded, setLoaded] = useState<{
    key: string
    value: Extract<DeliverableResponse, { available: true }> | null
  } | null>(null)
  const key = `${containerId}:${graded}`

  useEffect(() => {
    if (!containerId || !graded) return
    let cancelled = false
    fetchDeliverable(containerId)
      .then((deliverable) => {
        if (!cancelled) {
          setLoaded({ key, value: deliverable.available ? deliverable : null })
        }
      })
      .catch(() => {
        if (!cancelled) setLoaded({ key, value: null })
      })
    return () => {
      cancelled = true
    }
  }, [containerId, graded, key])

  if (!containerId || !graded) return null
  return loaded?.key === key ? loaded.value : undefined
}
