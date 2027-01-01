/** The assistant's chat on a fake server, for the tests of its behaviour */

import { spyOn } from "bun:test"
import { act, createElement, type ReactNode } from "react"
import { ChatInterface } from "../components/ai/ChatInterface"
import { SettingsPanelContext } from "../context/usePanels"
import { SettingsProvider } from "../context/SettingsContext"
import {
  SDKDataContext,
  type SDKDataContextValue,
} from "../context/useSDKDataContext"
import type { OpenCodeMessage } from "../types/opencode"
import { FakeWebSocket } from "./dom"

/** A run of these tests alone: the page remembers each run's conversation */
export const CHAT_RUN = "run-chat"
const SESSIONS = `/api/containers/${CHAT_RUN}/opencode/sessions`

export class FakeAssistant {
  /** What the client asked for, other than reads, as `<path> <body>` */
  readonly calls: string[] = []
  /** The stored messages of each session */
  readonly messages: Record<string, OpenCodeMessage[]> = {}
  /** The IDs of the stored conversations */
  sessions: string[] = []
  /** The HTTP status of the permission replies */
  replyStatus = 200
  /** Set to make the reads of messages wait in `heldReads` */
  holdsReads = false
  /** Each lets one read go on, with what was stored when it was asked for */
  readonly heldReads: (() => void)[] = []
  private readonly turns: ((status: number) => void)[] = []

  constructor() {
    const answer = async (
      input: unknown,
      init?: RequestInit
    ): Promise<Response> => {
      const path = String(input)
      if (path.endsWith("/health")) {
        return Response.json({ healthy: true, proxyModel: "test-model" })
      }
      if (init?.method !== "POST" && /sessions(\?|$)/.test(path)) {
        return Response.json(
          this.sessions.map((id) => ({ id, title: `Chat ${id}` }))
        )
      }
      const [session, rest] = path.slice(SESSIONS.length + 1).split("/")
      if (init?.method !== "POST") {
        const response = Response.json(this.messages[session] ?? [])
        if (this.holdsReads) {
          await new Promise<void>((resolve) => this.heldReads.push(resolve))
        }
        return response
      }
      this.calls.push(`${path.slice(SESSIONS.length)} ${init.body}`)
      if (!session) return Response.json({ id: "ses_a" })
      // OpenCode answers a prompt when its turn is over
      if (rest === "messages") {
        const status = await new Promise<number>((resolve) =>
          this.turns.push(resolve)
        )
        return Response.json({}, { status })
      }
      if (rest === "permissions" && this.replyStatus !== 200) {
        return Response.json({ error: "no" }, { status: this.replyStatus })
      }
      return Response.json({})
    }
    this.fetchSpy = spyOn(globalThis, "fetch").mockImplementation(
      answer as typeof fetch
    )
  }

  private readonly fetchSpy: { mockRestore: () => void }

  /** Give `fetch` back */
  stop(): void {
    this.fetchSpy.mockRestore()
  }

  /** The server sends an event of the session the client shows */
  async emit(type: string, properties: unknown): Promise<void> {
    await act(async () => {
      const ws = FakeWebSocket.live.find((s) => s.url.includes("/events-ws?"))
      ws?.receive({ type, data: { type, properties } })
    })
  }

  /** The oldest open prompt is answered, or fails with an HTTP error */
  async finishTurn(status = 200): Promise<void> {
    await act(async () => this.turns.shift()?.(status))
  }
}

/** Puts a component inside the contexts that the assistant's tab provides */
export function assistantContext(node: ReactNode): ReactNode {
  const data = { project: { source: "/src" } } as SDKDataContextValue
  return createElement(
    SettingsProvider,
    null,
    createElement(
      SDKDataContext.Provider,
      { value: data },
      createElement(
        SettingsPanelContext.Provider,
        { value: { openSettings: () => {} } },
        node
      )
    )
  )
}

export function chat(props: { sessionId: string }): ReactNode {
  return assistantContext(
    createElement(ChatInterface, { containerId: CHAT_RUN, ...props })
  )
}
