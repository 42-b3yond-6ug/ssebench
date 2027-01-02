import { afterAll, beforeAll, describe, expect, test } from "bun:test"
import { rmSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import type { Server } from "bun"
import { buildAssistantConfig } from "./assistantProxy"
import { createFakes, runJson, setState, SHORT_ID } from "./testing"

const fakes = createFakes()
const savedEnv = { ...process.env }
let proxy: Server<unknown>
const requests: { url: string; auth: string | null; body: unknown }[] = []
let proxyStatus = 200

beforeAll(() => {
  proxy = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    async fetch(req) {
      requests.push({
        url: new URL(req.url).pathname,
        auth: req.headers.get("authorization"),
        body: await req.json(),
      })
      return proxyStatus === 200
        ? Response.json({ key: "sk-assistant-1" })
        : new Response("no", { status: proxyStatus })
    },
  })
  Object.assign(process.env, fakes.env, {
    LITELLM_PORT: String(proxy.port),
    LITELLM_MASTER_KEY: "sk-master",
  })
})

afterAll(() => {
  proxy.stop(true)
  process.env = savedEnv
  rmSync(fakes.dir, { recursive: true, force: true })
})

/** The run of a container whose environment is `env` */
function runWithEnv(id: string, env: Record<string, string>) {
  setState(fakes, {
    runs: [runJson(id)],
    env: { [id]: env },
  })
}

const runEnv = {
  SSE_BASE_URL: "http://litellm:4000",
  SSE_MODEL_NAME: "claude-x",
  SSE_API_KEY: "sk-of-the-run",
}

describe("proxyProviderFor", () => {
  test("makes a key of its own for the run's model", async () => {
    const { proxyProviderFor } = await import("./assistantProxy")
    runWithEnv(SHORT_ID, runEnv)

    const provider = await proxyProviderFor(SHORT_ID)

    expect(provider).toEqual({
      baseUrl: "http://litellm:4000",
      apiKey: "sk-assistant-1",
      model: "claude-x",
    })
    expect(requests).toEqual([
      {
        url: "/key/generate",
        auth: "Bearer sk-master",
        body: {
          models: ["claude-x"],
          max_budget: 5,
          allowed_routes: ["/v1/chat/completions"],
          key_alias: expect.stringMatching(
            new RegExp(`^webui-assistant-${SHORT_ID}-[0-9a-f]{8}$`)
          ),
        },
      },
    ])
    // Not the run's own key, whose spend the run's summary records
    expect(provider.apiKey).not.toBe("sk-of-the-run")
  })

  test("asks the proxy once per container", async () => {
    const { proxyProviderFor } = await import("./assistantProxy")
    const before = requests.length
    await proxyProviderFor(SHORT_ID)
    expect(requests.length).toBe(before)
  })

  test("asks the proxy of a cluster, as the CLI does", async () => {
    const { proxyProviderFor } = await import("./assistantProxy")
    const url = `http://127.0.0.1:${process.env.LITELLM_PORT}`
    const before = { ...process.env }
    const inCluster = { KUBERNETES_SERVICE_HOST: "10.0.0.1" }
    for (const [id, env] of Object.entries({
      "in-a-cluster": { ...inCluster, SSEBENCH_K8S_PROXY_URL: `${url}/` },
      "beside-a-cluster": { SSEBENCH_K8S_PROXY_HOST_URL: url },
    })) {
      runWithEnv(id, runEnv)
      Object.assign(process.env, env, {
        SSEBENCH_BACKEND: "kubernetes",
        LITELLM_PORT: "1",
      })
      expect((await proxyProviderFor(id)).apiKey).toBe("sk-assistant-1")
      for (const key of [...Object.keys(env), "SSEBENCH_BACKEND"]) {
        if (before[key] === undefined) delete process.env[key]
      }
      Object.assign(process.env, before)
    }
  })

  test("says that a container without a model has no assistant", async () => {
    const { proxyProviderFor } = await import("./assistantProxy")
    const other = "f".repeat(12)
    runWithEnv(other, { SSE_BASE_URL: "", SSE_MODEL_NAME: "" })
    expect(proxyProviderFor(other)).rejects.toThrow("the run's model")
  })

  test("says what to set up when the proxy makes no key", async () => {
    const { AssistantUnavailable, proxyProviderFor } =
      await import("./assistantProxy")
    const id = "a".repeat(12)
    runWithEnv(id, runEnv)
    const problem = async () => {
      const error = await proxyProviderFor(id).catch((e: unknown) => e)
      expect(error).toBeInstanceOf(AssistantUnavailable)
      return (error as Error).message
    }

    proxyStatus = 401
    expect(await problem()).toContain("HTTP 401")
    proxyStatus = 200

    const { LITELLM_PORT, LITELLM_MASTER_KEY } = process.env
    process.env.LITELLM_PORT = "1"
    expect(await problem()).toContain("does not answer")
    process.env.LITELLM_PORT = LITELLM_PORT
    delete process.env.LITELLM_MASTER_KEY
    expect(await problem()).toContain("LITELLM_MASTER_KEY")
    process.env.LITELLM_MASTER_KEY = LITELLM_MASTER_KEY

    expect((await proxyProviderFor(id)).model).toBe("claude-x")
  })
})

describe("buildAssistantConfig", () => {
  test("names the proxy as the only model, as an OpenAI-compatible endpoint", () => {
    expect(
      buildAssistantConfig({
        baseUrl: "http://litellm:4000/",
        apiKey: "sk-a",
        model: "claude-x",
      })
    ).toEqual({
      provider: {
        ssebench: {
          npm: "@ai-sdk/openai-compatible",
          name: "SSEBench LiteLLM",
          options: { baseURL: "http://litellm:4000/v1", apiKey: "sk-a" },
          models: { "claude-x": { name: "claude-x" } },
        },
      },
      model: "ssebench/claude-x",
      lsp: false,
      formatter: false,
      share: "disabled",
    })
  })
})

test("reads the proxy's admin key from .env when the environment has none", async () => {
  delete process.env.LITELLM_MASTER_KEY
  writeFileSync(
    join(fakes.env.SSEBENCH_PATH, ".env"),
    "# keys\nLITELLM_MASTER_KEY='sk-from-file'\n"
  )
  const before = requests.length
  const { proxyProviderFor } = await import("./assistantProxy")
  const id = "b".repeat(12)
  runWithEnv(id, runEnv)

  await proxyProviderFor(id)

  expect(requests[before].auth).toBe("Bearer sk-from-file")
})
