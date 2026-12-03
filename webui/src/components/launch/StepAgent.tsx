/**
 * StepAgent - Agent selection step (Step 3)
 *
 * Compact 2-column agent cards: logo, name, maker and what the agent does.
 */

import { Bot, BadgeCheck, CircleSlash, SquareTerminal } from "lucide-react"
import { VendorIcon } from "../icons/VendorIcon"

interface StepAgentProps {
  agents: string[]
  selectedAgent: string
  onAgentSelect: (agent: string) => void
}

/** Agents that make no model calls: they check the task's grading, not a model */
const CONTROL_AGENTS = ["reference", "dummy"]

export function StepAgent({
  agents,
  selectedAgent,
  onAgentSelect,
}: StepAgentProps) {
  const getAgentInfo = (agent: string) => {
    switch (agent) {
      case "claude-code":
        return {
          displayName: "Claude Code",
          description: "Anthropic's official coding agent",
          vendor: "Anthropic",
          icon: <VendorIcon vendor="anthropic" size="lg" />,
        }
      case "codex":
        return {
          displayName: "Codex",
          description: "OpenAI's coding agent",
          vendor: "OpenAI",
          icon: <VendorIcon vendor="openai" size="lg" />,
        }
      case "pi":
        return {
          displayName: "pi",
          description: "Minimal open-source coding agent",
          vendor: "Open source",
          icon: <span className="font-serif text-2xl leading-none">π</span>,
        }
      case "opencode":
        return {
          displayName: "OpenCode",
          description: "Open-source terminal coding agent",
          vendor: "Open source",
          icon: <SquareTerminal className="h-7 w-7" strokeWidth={1.5} />,
        }
      case "reference":
        return {
          displayName: "reference",
          description: "Applies the task's known fix; needs no model",
          vendor: "SSEBench",
          icon: <BadgeCheck className="h-7 w-7" strokeWidth={1.5} />,
        }
      case "dummy":
        return {
          displayName: "dummy",
          description: "Changes nothing: a control run that must fail",
          vendor: "SSEBench",
          icon: <CircleSlash className="h-7 w-7" strokeWidth={1.5} />,
        }
      default:
        return {
          displayName: agent,
          description: null,
          vendor: null,
          icon: <Bot className="h-7 w-7" strokeWidth={1.5} />,
        }
    }
  }

  return (
    <div className="flex h-full flex-col overflow-y-auto p-6">
      <h2 className="text-fg-0 mb-4 text-lg font-semibold">Choose an agent</h2>

      {/* Coding agents first; the control runs check the task, not a model */}
      {[
        {
          title: null,
          list: agents.filter((a) => !CONTROL_AGENTS.includes(a)),
        },
        {
          title: "Control runs",
          list: agents.filter((a) => CONTROL_AGENTS.includes(a)),
        },
      ]
        .filter((group) => group.list.length > 0)
        .map((group) => (
          <div key={group.title ?? "agents"} className="mb-5">
            {group.title && (
              <h3 className="text-fg-3 mb-2 text-xs font-medium">
                {group.title}
              </h3>
            )}
            <div
              className="grid grid-cols-1 gap-3 md:grid-cols-2"
              role="radiogroup"
              aria-label={group.title ?? "Coding agents"}
            >
              {group.list.map((agent) => {
                const info = getAgentInfo(agent)
                const selected = selectedAgent === agent
                return (
                  <button
                    key={agent}
                    role="radio"
                    aria-checked={selected}
                    onClick={() => onAgentSelect(agent)}
                    className={`focus-visible:ring-gruvbox-orange/60 relative flex items-center gap-4 rounded-xl border px-4 py-3 text-left transition-colors outline-none focus-visible:ring-2 ${
                      selected
                        ? "border-gruvbox-orange/70 bg-gruvbox-orange/[0.07] ring-gruvbox-orange/30 ring-1"
                        : "border-border bg-bg-1 surface-raised hover:border-fg-4/40 hover:bg-bg-2 hover:shadow-md"
                    }`}
                  >
                    <span className="text-fg-3 flex h-10 w-10 flex-shrink-0 items-center justify-center">
                      {info.icon}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-baseline gap-2">
                        <span
                          className={`font-medium ${selected ? "text-gruvbox-orange" : "text-fg"}`}
                        >
                          {info.displayName}
                        </span>
                        {info.vendor && (
                          <span className="text-fg-4 text-xs">
                            {info.vendor}
                          </span>
                        )}
                      </span>
                      {info.description && (
                        <span className="text-fg-4 mt-0.5 block text-sm">
                          {info.description}
                        </span>
                      )}
                    </span>
                    {selected && (
                      <svg
                        className="text-gruvbox-orange absolute top-2 right-2 h-5 w-5"
                        fill="currentColor"
                        viewBox="0 0 20 20"
                        aria-hidden="true"
                      >
                        <path
                          fillRule="evenodd"
                          d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z"
                          clipRule="evenodd"
                        />
                      </svg>
                    )}
                  </button>
                )
              })}
            </div>
          </div>
        ))}
    </div>
  )
}
