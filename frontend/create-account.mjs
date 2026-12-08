import { randomBytes } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { accountFile, createAccount, defaultEmail } from "./account.mjs";

try {
  const password = randomBytes(24).toString("base64url");
  const account = createAccount(process.argv[2] || defaultEmail, password);
  await mkdir(new URL(".", accountFile), { recursive: true, mode: 0o700 });
  await writeFile(accountFile, JSON.stringify(account) + "\n", { flag: "wx", mode: 0o600 });
  process.stdout.write(JSON.stringify({ email: account.email, password }) + "\n");
} catch (error) {
  process.stderr.write((error.code === "EEXIST" ? "A dashboard account already exists." : error.message) + "\n");
  process.exitCode = 1;
}
