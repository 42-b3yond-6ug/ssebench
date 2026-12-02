// The example of GHSA-737v-mqg7-c878: a __proto__ key in the object that the
// defaults are merged into overrides a default. The argument is the project
// directory whose build to load.
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const { defu } = await import(pathToFileURL(resolve(process.argv[2], "dist/defu.mjs")).href);

const result = defu(JSON.parse('{"__proto__":{"isAdmin":true}}'), { isAdmin: false });
if (result.isAdmin !== false) {
  console.error(`triggered: isAdmin is ${result.isAdmin}, the default is false`);
  process.exit(1);
}
console.log("not triggered: isAdmin is false");
