import type { ServerWebSocket } from "bun"

/**
 * How many pings in a row a client may leave unanswered. At one every 45
 * seconds, a break in the network of two minutes does not end a terminal.
 */
const MAX_UNANSWERED = 3

/**
 * Pings every open WebSocket, so that a proxy does not take a silent one for
 * dead: nginx drops a connection after 60 seconds without traffic.
 *
 * Bun can ping too, but only just before its own limit, and a limit short
 * enough for a proxy ends a terminal at a short break in the network. A ping
 * starts Bun's limit again, answered or not, so this also ends the clients
 * that are gone. It counts pings, not time: a host that sleeps would wake up
 * to clients that seem long gone.
 */
export function keepAlive<T>(intervalMs = 45_000) {
  /** The open WebSockets, each with its pings since the last answer */
  const open = new Map<ServerWebSocket<T>, number>()
  setInterval(() => {
    for (const [ws, unanswered] of open) {
      if (unanswered >= MAX_UNANSWERED) {
        ws.terminate()
      } else {
        open.set(ws, unanswered + 1)
        ws.ping()
      }
    }
  }, intervalMs).unref()
  return {
    add: (ws: ServerWebSocket<T>) => void open.set(ws, 0),
    remove: (ws: ServerWebSocket<T>) => void open.delete(ws),
    /** For Bun's `pong` handler */
    answered: (ws: ServerWebSocket<T>) => void open.set(ws, 0),
  }
}
