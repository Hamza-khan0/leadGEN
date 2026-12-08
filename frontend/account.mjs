import { randomBytes, scryptSync, timingSafeEqual } from "node:crypto";
import { readFile } from "node:fs/promises";

export const accountFile = new URL("../.runtime/dashboard-account.json", import.meta.url);
export const defaultEmail = "owner@leadgen.example";
const scryptOptions = { N: 32768, r: 8, p: 1, maxmem: 64 * 1024 * 1024 };

function normalizeEmail(value) {
  return typeof value === "string" ? value.trim().toLowerCase() : "";
}

function hashPassword(password, salt) {
  return scryptSync(password, salt, 64, scryptOptions);
}

export function createAccount(email, password) {
  const address = normalizeEmail(email);
  if (address.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
    throw new Error("Choose a valid email address for dashboard sign-in");
  }
  if (typeof password !== "string" || password.length < 12 || Buffer.byteLength(password) > 256) {
    throw new Error("Choose a dashboard password between 12 characters and 256 bytes");
  }
  const salt = randomBytes(16);
  return { email: address, salt: salt.toString("hex"), hash: hashPassword(password, salt).toString("hex") };
}

export async function loadAccount() {
  let saved;
  try {
    saved = JSON.parse(await readFile(accountFile, "utf8"));
  } catch (error) {
    if (error.code !== "ENOENT") throw new Error("Could not read the saved dashboard account");
    const legacyPassword = process.env.LEADGEN_DASHBOARD_PASSWORD;
    if (legacyPassword) return createAccount(process.env.LEADGEN_DASHBOARD_EMAIL || defaultEmail, legacyPassword);
    throw new Error("Create a dashboard account with npm run account:create before starting it");
  }
  if (!saved || typeof saved.email !== "string" ||
      typeof saved.salt !== "string" || !/^[a-f0-9]{32}$/.test(saved.salt) ||
      typeof saved.hash !== "string" || !/^[a-f0-9]{128}$/.test(saved.hash)) {
    throw new Error("The saved dashboard account is invalid");
  }
  return saved;
}

export function verifyAccount(account, email, password) {
  const guess = typeof password === "string" && Buffer.byteLength(password) <= 256 ? password : "";
  const matches = timingSafeEqual(
    hashPassword(guess, Buffer.from(account.salt, "hex")), Buffer.from(account.hash, "hex"),
  );
  return matches && normalizeEmail(email) === account.email;
}
