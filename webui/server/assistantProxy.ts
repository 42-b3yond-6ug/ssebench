/**
 * Routes the OpenCode debugging assistant through the run's LiteLLM proxy.
 *
 * A container on the default `restricted` network reaches the proxy but not
 * the internet, so the assistant cannot call a provider directly there. The
 * container knows the proxy's URL and the run's model (SSE_BASE_URL,
 * SSE_MODEL_NAME). The assistant gets a key of its own from the proxy, not the
 * run's: what it spends must not count as the run's spend, which the run's
 * summary records.
 */

import { existsSync, readFileSync } from "fs"
import { join } from "path"
import { ssebenchPath } from "./config"
import { containerEnv } from "./runner"

/** What one assistant key may spend, in dollars */
export const ASSISTANT_BUDGET = 5

/**
 * The only proxy route the assistant calls. The proxy's other routes can fetch
 * a URL for the caller, which a container without internet must not get.
 */
export const ASSISTANT_ROUTES = ["/v1/chat/completions"]

export interface AssistantProvider {
  /** The proxy's URL from inside the run container */
  baseUrl: string
  apiKey: string
  model: string
}

/** A setting from the environment, else from `.env` in the checkout */
function setting(name: string): string {
  const fromEnv = process.env[name]?.trim()
  if (fromEnv) return fromEnv
  const file = join(ssebenchPath(), ".env")
  if (!existsSync(file)) return ""
  for (const line of readFileSync(file, "utf-8").split("\n")) {
    const match = line.match(
      /^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/
    )
    if (match?.[1] !== name) continue
    const value = match[2]
    return /^(["']).*\1$/.test(value) ? value.slice(1, -1) : value
  }
  return ""
}

/**
 * The proxy's address as this server reaches it, chosen as the CLI chooses it
 * (`host_url` of the Kubernetes backend). Never one from a run's container:
 * the master key goes there.
 */
function hostUrl(): string {
  if (setting("SSEBENCH_BACKEND") === "kubernetes") {
    const url =
      setting("SSEBENCH_K8S_PROXY_HOST_URL") ||
      (process.env.KUBERNETES_SERVICE_HOST && setting("SSEBENCH_K8S_PROXY_URL"))
    if (url) return url.replace(/\/+$/, "")
  }
  return `http://127.0.0.1:${setting("LITELLM_PORT") || "4000"}`
}

/** Why a run has no assistant, in words for the user */
export class AssistantUnavailable extends Error {}

const keys = new Map<string, string>()

/**
 * The provider for a container's assistant: the run's model through its
 * proxy, with a key made for the assistant.
 *
 * @throws {AssistantUnavailable} when there is none. A provider key of the
 * user's is no way out: whoever controls the container could read it there.
 */
export async function proxyProviderFor(
  containerId: string
): Promise<AssistantProvider> {
  const env = await containerEnv(containerId, [
    "SSE_BASE_URL",
    "SSE_MODEL_NAME",
  ])
  const baseUrl = env?.SSE_BASE_URL
  const model = env?.SSE_MODEL_NAME
  if (!env) {
    throw new AssistantUnavailable(
      "The web UI cannot run commands in this run's container."
    )
  }
  if (!baseUrl || !model) {
    throw new AssistantUnavailable(
      "The assistant uses the run's model, and this run's container has none."
    )
  }
  const master = setting("LITELLM_MASTER_KEY")
  if (!master) {
    throw new AssistantUnavailable(
      "The assistant needs a key from the LiteLLM proxy, which the web UI makes with LITELLM_MASTER_KEY. It is not set in .env: run `just setup`, then `just launch`."
    )
  }

  let apiKey = keys.get(containerId)
  if (!apiKey) {
    let response: Response
    try {
      response = await fetch(`${hostUrl()}/key/generate`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${master}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          models: [model],
          max_budget: ASSISTANT_BUDGET,
          allowed_routes: ASSISTANT_ROUTES,
          // Aliases are unique across the proxy's keys, and a restarted
          // server asks again for the same container.
          key_alias: `webui-assistant-${containerId.slice(0, 12)}-${crypto.randomUUID().slice(0, 8)}`,
        }),
        signal: AbortSignal.timeout(10_000),
      })
    } catch (error) {
      console.error("[OpenCode] Could not reach the proxy:", error)
      throw new AssistantUnavailable(
        `The LiteLLM proxy does not answer at ${hostUrl()}. Start it with \`just launch\`.`
      )
    }
    const { key } = (await response.json().catch(() => ({}))) as {
      key?: string
    }
    if (!response.ok || !key) {
      throw new AssistantUnavailable(
        `The LiteLLM proxy made no key for the assistant (HTTP ${response.status}). Check that LITELLM_MASTER_KEY is the key the proxy was started with.`
      )
    }
    apiKey = key
    keys.set(containerId, apiKey)
  }
  return { baseUrl, apiKey, model }
}

/**
 * The OpenCode configuration that makes `provider` the assistant's only
 * model, as an OpenAI-compatible endpoint.
 */
export function buildAssistantConfig(provider: AssistantProvider) {
  return {
    provider: {
      ssebench: {
        npm: "@ai-sdk/openai-compatible",
        name: "SSEBench LiteLLM",
        options: {
          baseURL: provider.baseUrl.replace(/\/+$/, "") + "/v1",
          apiKey: provider.apiKey,
        },
        models: { [provider.model]: { name: provider.model } },
      },
    },
    model: `ssebench/${provider.model}`,
    // OpenCode would start these programs by itself, from the project's folders
    lsp: false,
    formatter: false,
    share: "disabled",
  }
}
