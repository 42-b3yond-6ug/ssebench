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
 *
 * A ping, and so its answer, waits behind what is still on its way. A client
 * on a slow connection is there as long as it takes some of that.
 */
export function keepAlive<T>(intervalMs = 45_000) {
  /**
   * The open WebSockets, each with its pings since the last sign of life and
   * the bytes that waited for the client at the last ping
   */
  const open = new Map<
    ServerWebSocket<T>,
    { unanswered: number; waiting: number }
  >()
  setInterval(() => {
    for (const [ws, client] of open) {
      const waiting = ws.getBufferedAmount()
      if (waiting < client.waiting) client.unanswered = 0
      client.waiting = waiting
      if (client.unanswered >= MAX_UNANSWERED) {
        ws.terminate()
      } else {
        client.unanswered++
        ws.ping()
      }
    }
  }, intervalMs).unref()
  return {
    add: (ws: ServerWebSocket<T>) =>
      void open.set(ws, { unanswered: 0, waiting: 0 }),
    remove: (ws: ServerWebSocket<T>) => void open.delete(ws),
    /** For Bun's `pong` handler */
    answered: (ws: ServerWebSocket<T>) => {
      const client = open.get(ws)
      if (client) client.unanswered = 0
    },
  }
}
