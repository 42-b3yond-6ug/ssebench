// Stops pi at a number of model calls, in pi's own request path: the call past
// the limit is never sent. pi-sse loads it when the run sets PI_MAX_CALLS,
// writes the limit to ~/.pi/agent/ssebench-limits.json, turns off compaction and
// cache warming, which call the model outside this hook, and reads the entry it
// appends to report the stop.

import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const config = JSON.parse(readFileSync(join(homedir(), ".pi", "agent", "ssebench-limits.json"), "utf8"));
const maxCalls = config.maxCalls;
// Anything else must not leave pi running without its limit.
if (!Number.isSafeInteger(maxCalls) || maxCalls < 1) {
  throw new Error(`invalid call limit ${JSON.stringify(maxCalls)}`);
}

export default function (pi: any) {
  let calls = 0;
  let reason: string | undefined;

  pi.on("before_provider_request", (_event: any, ctx: any) => {
    if (reason === undefined && calls >= maxCalls) {
      reason = `Stopped at the limit of ${maxCalls} model calls`;
      pi.appendEntry("ssebench-limit", { reason, calls });
    }
    if (reason !== undefined) {
      ctx.abort();
      throw new Error(reason);
    }
    calls += 1;
  });
}
