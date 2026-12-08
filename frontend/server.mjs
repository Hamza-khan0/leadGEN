import { createHash, randomBytes } from "node:crypto";
import { createServer } from "node:http";
import { readFile, readdir } from "node:fs/promises";
import { requestLoopback } from "../backend/loopback.mjs";
import { loadProjectEnv } from "../backend/project-env.mjs";
import { loadAccount, verifyAccount } from "./account.mjs";

loadProjectEnv([
  "LEADGEN_DASHBOARD_PORT", "LEADGEN_DASHBOARD_API_URL", "LEADGEN_DASHBOARD_EMAIL",
  "LEADGEN_DASHBOARD_PASSWORD", "LEADGEN_WHATSAPP_TOKEN", "LEADGEN_WHATSAPP_CHATS",
]);

const binding = "127.0.0.1";
const port = Number(process.env.LEADGEN_DASHBOARD_PORT || "4173");

const apiToken = process.env.LEADGEN_WHATSAPP_TOKEN || "";
const chats = [...new Set((process.env.LEADGEN_WHATSAPP_CHATS || "").split(",").map((chat) => chat.trim()).filter(Boolean))];
const backend = new URL(process.env.LEADGEN_DASHBOARD_API_URL || "http://127.0.0.1:8000");
const cookie = "leadgen_dashboard";
const lifetime = 8 * 60 * 60;

const sessions = new Map();
let failedLogins = 0;
let failureWindowEnd = 0;
let retryAt = 0;

if (!Number.isInteger(port) || port < 1 || port > 65535 ||
    backend.protocol !== "http:" || backend.hostname !== binding || !backend.port ||
    backend.username || backend.password || backend.pathname !== "/" || backend.search || backend.hash) {
  throw new Error("Set a valid dashboard port and a loopback FastAPI URL");
}
if (!/^[!-~]+$/.test(apiToken) ||
    !chats.length || chats.some((chat) => chat.length > 256 || !/^[!-~]+$/.test(chat))) {
  throw new Error("Set the internal API token and the authorized chat IDs");
}
const account = await loadAccount();
const chatScope = createHash("sha256").update(JSON.stringify([...chats].sort())).digest("hex");
const host = binding + ":" + port;
const origin = "http://" + host;

const listParams = "after limit chat_id";
const routes = [
  ["GET", /^\/leads$/, listParams + " campaign_id search source_url seen_since"],
  ["GET", /^\/leads\/[a-f0-9]{32}$/, "after limit"],
  ["GET", /^\/campaigns$/, listParams],
  ["GET", /^\/campaigns\/[a-f0-9]{32}\/runs$/, "after limit"],
  ["GET", /^\/dashboard\/stats$/, "chat_id"],
  ["GET", /^\/packaging\/jobs$/, listParams + " delivery"],
  ["GET", /^\/packaging\/jobs\/[a-f0-9]{32}$/, ""],
  ["GET", /^\/campaigns\/[a-f0-9]{32}$/, ""],
  ["GET", /^\/scraper\/runs\/[a-f0-9]{32}\/sources$/, ""],
  ["GET", /^\/(?:summary|drafting)\/jobs\/[a-f0-9]{32}$/, ""],
  ["GET", /^\/settings$/, "chat_id"],
  ["PATCH", /^\/settings$/, "chat_id"],
];

const headers = {
  "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'",
  "Referrer-Policy": "no-referrer",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Cross-Origin-Resource-Policy": "same-origin",
  "Cache-Control": "no-store",
};
const assets = new Map();
const types = { ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".woff": "font/woff" };
try {
  assets.set("/", { type: "text/html; charset=utf-8", body: await readFile(new URL("./dist/index.html", import.meta.url)) });
  const assetDirectory = new URL("./dist/assets/", import.meta.url);
  for (const file of await readdir(assetDirectory, { withFileTypes: true })) {
    const type = types[file.name.slice(file.name.lastIndexOf("."))];
    if (file.isFile() && type && /^[a-zA-Z0-9_.-]+$/.test(file.name)) {
      assets.set("/assets/" + file.name, { type, body: await readFile(new URL(file.name, assetDirectory)) });
    }
  }
} catch (error) {
  if (error.code === "ENOENT") throw new Error("Build the dashboard with npm run build before starting it");
  throw error;
}

function respond(response, status, payload, extraHeaders = {}) {
  response.writeHead(status, { ...headers, "Content-Type": "application/json; charset=utf-8", ...extraHeaders });
  response.end(JSON.stringify(payload));
}

function expireSessions(now) {
  for (const [token, expires] of sessions) {
    if (now >= expires) sessions.delete(token);
  }
}

function sessionToken(request) {
  const entries = (request.headers.cookie || "").split(";").map((entry) => entry.trim());
  return entries.find((entry) => entry.startsWith(cookie + "="))?.slice(cookie.length + 1);
}

function sessionCookie(token, maxAge) {
  return cookie + "=" + token + "; Path=/; HttpOnly; SameSite=Strict; Max-Age=" + maxAge;
}

async function readJSON(request) {
  if (!/^application\/json(?:\s*;|$)/i.test(request.headers["content-type"] || "")) return null;
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > 4096) return null;
    chunks.push(chunk);
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

async function login(request, response, existing) {
  const data = await readJSON(request);
  const now = Date.now();
  // Evaluate the cooldown after the async read so concurrent requests share the same gate.
  if (now < retryAt) {
    return respond(response, 429, { error: "Too many attempts. Try again in a minute." }, {
      "Retry-After": String(Math.ceil((retryAt - now) / 1000)),
    });
  }
  if (now >= failureWindowEnd) {
    failedLogins = 0;
    failureWindowEnd = now + 60_000;
  }
  if (!verifyAccount(account, data?.email, data?.password)) {
    if (++failedLogins >= 5) {
      failedLogins = 0;
      retryAt = now + 60_000;
    }
    return respond(response, 401, { error: "Incorrect email or password." });
  }

  failedLogins = 0;
  failureWindowEnd = 0;
  retryAt = 0;
  sessions.delete(existing);
  expireSessions(now);
  if (sessions.size >= 32) sessions.delete(sessions.keys().next().value);
  const token = randomBytes(32).toString("base64url");
  sessions.set(token, Date.now() + lifetime * 1000);
  return respond(response, 200, { chats }, { "Set-Cookie": sessionCookie(token, lifetime) });
}

async function proxy(request, response, url) {
  const path = url.pathname.slice("/data".length);
  const match = routes.find(([method, pattern]) => method === request.method && pattern.test(path));
  if (!match) return respond(response, 404, { error: "That dashboard operation is unavailable." });
  const allowedParams = new Set(match[2].split(" ").filter(Boolean));
  const query = new URLSearchParams();
  for (const [key, value] of url.searchParams) {
    if (!allowedParams.has(key) || query.has(key) || value.length > 256 ||
        (key === "chat_id" && !chats.includes(value))) {
      return respond(response, 400, { error: "Invalid dashboard filters." });
    }
    query.set(key, value);
  }

  let body;
  if (request.method === "PATCH") {
    const values = await readJSON(request);
    const keys = Object.keys(values || {});
    if (!keys.length || keys.some((key) => !["summary", "drafting"].includes(key) || typeof values[key] !== "boolean")) {
      return respond(response, 400, { error: "Choose a valid agent setting." });
    }
    body = JSON.stringify(values);
  }

  try {
    const target = new URL("/api" + path, backend);
    target.search = query.toString();
    const result = await requestLoopback(target, {
      method: request.method, body, timeout: 8000, limit: 2_000_000,
      headers: {
        Authorization: "Bearer " + apiToken, "X-LeadGEN-Dashboard-Scope": chatScope,
        Accept: "application/json", "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body || ""),
      },
    });
    if (result.status !== 200) {
      if (result.status === 404 || result.status === 403) {
        return respond(response, result.status, { error: "This record is unavailable in your workspace." });
      }
      if ([400, 409, 422].includes(result.status)) {
        return respond(response, result.status, { error: "The backend rejected this filter or update." });
      }
      return respond(response, 502, { error: "The dashboard could not get a response from the backend." });
    }
    return respond(response, 200, JSON.parse(result.data.toString("utf8")));
  } catch {
    return respond(response, 502, { error: "The backend is unavailable. Check that FastAPI is running and try again." });
  }
}

const server = createServer({ requestTimeout: 15_000, headersTimeout: 10_000 }, async (request, response) => {
  try {
    const fetchSite = request.headers["sec-fetch-site"];
    if (request.headers.host !== host || request.socket.remoteAddress !== binding ||
        (fetchSite && !["same-origin", "none"].includes(fetchSite)) ||
        (request.headers.origin && request.headers.origin !== origin)) {
      return respond(response, 403, { error: "Open the dashboard at its local address." });
    }
    if (!request.url?.startsWith("/") || request.url.startsWith("//")) {
      return respond(response, 400, { error: "Invalid request." });
    }
    const url = new URL(request.url, origin);
    if (url.origin !== origin) return respond(response, 400, { error: "Invalid request." });
    const { pathname } = url;
    const method = request.method;
    const asset = assets.get(pathname);
    if (asset && (method === "GET" || method === "HEAD")) {
      response.writeHead(200, {
        ...headers, "Content-Type": asset.type,
        "Cache-Control": pathname === "/" ? "no-store" : "public, max-age=31536000, immutable",
      });
      return response.end(method === "HEAD" ? undefined : asset.body);
    }
    if (method !== "GET" && request.headers.origin !== origin) {
      return respond(response, 403, { error: "This action must originate from the dashboard." });
    }

    const now = Date.now();
    const token = sessionToken(request);
    if (method === "POST" && pathname === "/session/login") return await login(request, response, token);
    expireSessions(now);
    if (!sessions.has(token)) return respond(response, 401, { error: "Sign in to your leadGEN workspace." });
    if (method === "GET" && pathname === "/session") return respond(response, 200, { chats });
    if (method === "POST" && pathname === "/session/logout") {
      sessions.delete(token);
      return respond(response, 200, {}, { "Set-Cookie": sessionCookie("", 0) });
    }
    if (pathname.startsWith("/data/")) return await proxy(request, response, url);
    return respond(response, 404, { error: "Page unavailable." });
  } catch {
    return respond(response, 500, { error: "The dashboard could not complete the request." });
  }
});
server.maxHeadersCount = 40;
server.listen(port, binding, () => process.stdout.write("LeadGEN dashboard " + origin + "\n"));
