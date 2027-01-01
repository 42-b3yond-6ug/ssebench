/**
 * A DOM for the tests of hooks and components.
 *
 * The server's tests run in the same process and need Bun's own globals, so
 * the browser's are there only while a file that called `installDom` runs.
 */

import { afterAll, afterEach, beforeAll } from "bun:test"
import { Window } from "happy-dom"
import { act, createElement, type ReactNode } from "react"
import type { Root } from "react-dom/client"

/** A WebSocket whose server side is the test */
export class FakeWebSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  /** Every socket the code under test has created, oldest first */
  static all: FakeWebSocket[] = []

  readyState = FakeWebSocket.CONNECTING
  sent: string[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  onclose:
    | ((event: { code: number; reason: string; wasClean: boolean }) => void)
    | null = null

  constructor(readonly url: string) {
    FakeWebSocket.all.push(this)
  }

  /** The sockets the client has not closed */
  static get live(): FakeWebSocket[] {
    return FakeWebSocket.all.filter((ws) => ws.readyState <= FakeWebSocket.OPEN)
  }

  send(data: string): void {
    this.sent.push(data)
  }

  close(): void {
    if (this.readyState >= FakeWebSocket.CLOSING) return
    this.readyState = FakeWebSocket.CLOSING
    // A browser reports the close after the handshake, not inside close()
    setTimeout(() => this.finish(1005), 0)
  }

  /** The server accepts the connection */
  accept(): void {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.()
  }

  /** The server sends a message */
  receive(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) })
  }

  /** The connection ends from the other side */
  finish(code: number): void {
    if (this.readyState === FakeWebSocket.CLOSED) return
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.({ code, reason: "", wasClean: code !== 1006 })
  }
}

const WINDOW_GLOBALS = [
  "document",
  "navigator",
  "location",
  "sessionStorage",
  "localStorage",
  "HTMLElement",
  "Node",
  "MutationObserver",
  "ResizeObserver",
  "getComputedStyle",
  "requestAnimationFrame",
  "cancelAnimationFrame",
] as const

/** Gives the tests of the calling file a DOM and the fake WebSocket */
export function installDom(): void {
  const saved = new Map<string, PropertyDescriptor | undefined>()
  let window: Window

  beforeAll(() => {
    window = new Window({ url: "http://localhost/" })
    const globals: Record<string, unknown> = {
      window,
      WebSocket: FakeWebSocket,
      IS_REACT_ACT_ENVIRONMENT: true,
    }
    for (const name of WINDOW_GLOBALS) globals[name] = window[name]
    for (const [name, value] of Object.entries(globals)) {
      saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
      Object.defineProperty(globalThis, name, {
        value,
        configurable: true,
        writable: true,
      })
    }
  })

  afterEach(async () => {
    for (const root of roots.splice(0)) await act(async () => root.unmount())
    document.body.replaceChildren()
    FakeWebSocket.all = []
  })

  afterAll(async () => {
    for (const [name, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else Reflect.deleteProperty(globalThis, name)
    }
    await window.happyDOM.close()
  })
}

const roots: Root[] = []

export interface Rendered {
  container: HTMLElement
  rerender: (node: ReactNode) => Promise<void>
}

export async function render(node: ReactNode): Promise<Rendered> {
  // react-dom looks for a DOM when it loads
  const { createRoot } = await import("react-dom/client")
  const container = document.createElement("div")
  document.body.append(container)
  const root = createRoot(container)
  roots.push(root)
  const rerender = (next: ReactNode) => act(async () => root.render(next))
  await rerender(node)
  return { container, rerender }
}

export interface RenderedHook<Props, Result> {
  /** What the hook returned last */
  current: () => Result
  rerender: (props: Props) => Promise<void>
}

export async function renderHook<Props, Result>(
  hook: (props: Props) => Result,
  props: NoInfer<Props>,
  /** Puts the hook inside the context providers it needs */
  wrap: (node: ReactNode) => ReactNode = (node) => node
): Promise<RenderedHook<Props, Result>> {
  const results: Result[] = []
  function Probe({ value }: { value: Props }) {
    results.push(hook(value))
    return null
  }
  const probe = (value: Props) => wrap(createElement(Probe, { value }))
  const view = await render(probe(props))
  return {
    current: () => results[results.length - 1],
    rerender: (next) => view.rerender(probe(next)),
  }
}
