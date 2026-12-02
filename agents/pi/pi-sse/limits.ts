// Stops pi at a number of model calls or a cost, in pi's own request path: a
// call past the limit is never sent, and a response that reaches the cost limit
// runs none of its tool calls. pi-sse loads it when PI_MAX_CALLS or
// PI_MAX_COST_USD is set, and reads the entry it appends to report the stop.

const maxCalls = Number(process.env.PI_MAX_CALLS || 0);
const maxCost = Number(process.env.PI_MAX_COST_USD || 0);

export default function (pi: any) {
  let calls = 0;
  let cost = 0;
  let reason: string | undefined;

  const stop = (why: string, ctx: any) => {
    if (reason === undefined) {
      reason = why;
      pi.appendEntry("ssebench-limit", { reason, calls, cost });
    }
    ctx.abort();
  };

  pi.on("before_provider_request", (_event: any, ctx: any) => {
    if (reason === undefined && maxCalls > 0 && calls >= maxCalls) {
      stop(`Stopped at the limit of ${maxCalls} model calls`, ctx);
    }
    if (reason !== undefined) {
      ctx.abort();
      throw new Error(reason);
    }
    calls += 1;
  });

  pi.on("message_end", (event: any, ctx: any) => {
    const message = event.message;
    if (message?.role !== "assistant") return;
    cost += Number(message.usage?.cost?.total || 0);
    if (maxCost > 0 && cost >= maxCost) {
      stop(`Stopped at the cost limit of ${maxCost} USD`, ctx);
    }
  });

  pi.on("tool_call", () => {
    if (reason !== undefined) return { block: true, reason, terminate: true };
  });
}
