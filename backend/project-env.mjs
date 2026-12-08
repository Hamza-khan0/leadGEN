import { readFileSync } from "node:fs";
import { parseEnv } from "node:util";

export function loadProjectEnv(names) {
  let values;
  try {
    values = parseEnv(readFileSync(new URL("../.env", import.meta.url), "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return;
    throw error;
  }
  for (const name of names) {
    if (process.env[name] === undefined && Object.hasOwn(values, name)) {
      process.env[name] = values[name];
    }
  }
}
