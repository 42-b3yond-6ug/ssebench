import type { ServerWebSocket } from "bun"

/**
 * Pings every open WebSocket, so that a proxy does not take a silent one for
 * dead: nginx drops a connection after 60 seconds without traffic.
 *
 * Bun can ping too, but only just before its own limit, and a limit short
 * enough for a proxy ends a terminal at a short break in the network.
 */
export function keepAlive<T>(intervalMs = 45_000) {
  const open = new Set<ServerWebSocket<T>>()
  setInterval(() => open.forEach((ws) => ws.ping()), intervalMs).unref()
  return {
    add: (ws: ServerWebSocket<T>) => void open.add(ws),
    remove: (ws: ServerWebSocket<T>) => void open.delete(ws),
  }
}
