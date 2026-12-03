/**
 * Utility functions
 */

/**
 * Format a date as a relative time string (e.g., "2 mins ago", "1 hour ago")
 */
export function timeAgo(date: Date | string): string {
  const now = new Date()
  const then = typeof date === "string" ? new Date(date) : date
  const seconds = Math.floor((now.getTime() - then.getTime()) / 1000)

  if (seconds < 10) return "just now"
  if (seconds < 60) return `${seconds} secs ago`

  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} min${minutes !== 1 ? "s" : ""} ago`

  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} hour${hours !== 1 ? "s" : ""} ago`

  const days = Math.floor(hours / 24)
  if (days < 7) return `${days} day${days !== 1 ? "s" : ""} ago`

  const weeks = Math.floor(days / 7)
  if (weeks < 4) return `${weeks} week${weeks !== 1 ? "s" : ""} ago`

  const months = Math.floor(days / 30)
  if (months < 12) return `${months} month${months !== 1 ? "s" : ""} ago`

  const years = Math.floor(days / 365)
  return `${years} year${years !== 1 ? "s" : ""} ago`
}

/**
 * When something happened, as a list shows it: relative within the last day
 * ("5 mins ago"), else the date and time ("Oct 1, 02:55"), which tells apart
 * runs that "1 month ago" would make look alike
 */
export function shortTime(iso: string): string {
  const time = new Date(iso)
  if (Number.isNaN(time.getTime())) return ""
  if (Date.now() - time.getTime() < 24 * 60 * 60 * 1000) return timeAgo(time)
  return time.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    ...(time.getFullYear() !== new Date().getFullYear()
      ? { year: "numeric" }
      : {}),
  })
}
