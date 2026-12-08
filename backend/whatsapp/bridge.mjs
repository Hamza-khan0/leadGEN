import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import { once } from "node:events";
import { mkdir, open, readFile, readdir, rename, unlink } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { requestLoopback } from "../loopback.mjs";
import { loadProjectEnv } from "../project-env.mjs";
import { linkedAccountChats, pairWhatsApp } from "./pairing.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const ID = /^[a-f0-9]{32}$/;
const RECEIPT_ROUTE = /^\/receipt\/([a-f0-9]{32})$/;
const MAX_BODY = 128 * 1024;

function respond(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  response.end(JSON.stringify(body));
}

function authorized(header, token) {
  if (typeof header !== "string") return false;
  const actual = Buffer.from(header);
  const expected = Buffer.from("Bearer " + token);
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

async function readJson(request) {
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > MAX_BODY) throw new Error("Bridge payload too large");
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

async function readRecord(path) {
  try {
    return JSON.parse(await readFile(path, "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return null;
    throw error;
  }
}

async function writeExclusive(path, record) {
  const file = await open(path, "wx", 0o600);
  try {
    await file.writeFile(JSON.stringify(record), "utf8");
    await file.sync();
  } finally {
    await file.close();
  }
}

async function writeReceipt(path, record) {
  const temporary = path + "." + randomUUID() + ".tmp";
  try {
    await writeExclusive(temporary, record);
    await rename(temporary, path);
  } finally {
    await unlink(temporary).catch(() => {});
  }
}

function isPayload(value) {
  return value && typeof value === "object" &&
    typeof value.message_id === "string" && ID.test(value.message_id) &&
    typeof value.attempt_id === "string" && ID.test(value.attempt_id) &&
    typeof value.chat_id === "string" && typeof value.text === "string" &&
    value.text.trim().length > 0 && Array.from(value.text).length <= 16000;
}

const DIRECT_CHAT = /@(?:c\.us|lid)$/;
const SPOOL_FILE = /^\d{16}-[a-f0-9-]+\.json$/;

async function startInbox(client, allowed, selfChat, aliases, directory, { url, token, pollMs = 1000, onError = console.error }) {
  const endpoint = new URL(url);
  if (endpoint.protocol !== "http:" || endpoint.hostname !== "127.0.0.1" || !endpoint.port ||
      endpoint.pathname !== "/api/whatsapp/inbound" || endpoint.username || endpoint.password ||
      endpoint.search || endpoint.hash || !token || !/^[!-~]+$/.test(token)) {
    throw new Error("Set the WhatsApp inbound URL to http://127.0.0.1:<port>/api/whatsapp/inbound and provide the API token");
  }
  const rejected = join(directory, "rejected");
  await mkdir(rejected, { recursive: true, mode: 0o700 });
  let writes = Promise.resolve();
  let draining = false;
  let stopped = false;
  let nextTry = 0;
  let retryDelay = pollMs;
  let lastSequence = 0;

  async function deliver() {
    if (stopped || draining || Date.now() < nextTry) return;
    draining = true;
    try {
      const files = (await readdir(directory)).filter((file) => SPOOL_FILE.test(file)).sort().slice(0, 50);
      for (const file of files) {
        const path = join(directory, file);
        let event;
        try {
          event = JSON.parse(await readFile(path, "utf8"));
          if (!event || typeof event !== "object" || Array.isArray(event)) throw new SyntaxError("Invalid inbox event");
        } catch (error) {
          if (error.code === "ENOENT") continue;
          if (!(error instanceof SyntaxError)) throw error;
          await rename(path, join(rejected, file));
          onError("WhatsApp inbox event parked because its saved data could not be read");
          continue;
        }
        if (!allowed.has(event.chat_id)) {
          await rename(path, join(rejected, file));
          onError("WhatsApp inbox event parked because its chat is outside the allowlist");
          continue;
        }
        const body = JSON.stringify(event);
        const response = await requestLoopback(endpoint, {
          method: "POST", timeout: 5000, limit: 262144,
          headers: { Authorization: "Bearer " + token, "Content-Type": "application/json",
            "Content-Length": Buffer.byteLength(body) },
          body,
        });
        if (response.status === 202 || response.status === 200) {
          await unlink(path);
        } else if ([400, 403, 409, 422].includes(response.status)) {
          await rename(path, join(rejected, file));
          onError("WhatsApp inbox event rejected with HTTP " + response.status);
        } else {
          throw new Error("Temporary WhatsApp inbox response");
        }
        retryDelay = pollMs;
      }
    } catch {
      if (retryDelay === pollMs) onError("WhatsApp inbox handoff unavailable; saved events will retry");
      nextTry = Date.now() + retryDelay;
      retryDelay = Math.min(retryDelay * 2, 30000);
    } finally {
      draining = false;
    }
  }

  function onMessage(message) {
    if (stopped || !message || message.type !== "chat" || message.isStatus) return;
    const fromMe = message.fromMe === true;
    const reportedChat = fromMe ? message.to : message.from;
    const chat = aliases.has(reportedChat) ? selfChat : reportedChat;
    const id = message.id?._serialized;
    const body = message.body;
    if (typeof chat !== "string" || chat.length > 256 || !DIRECT_CHAT.test(chat) ||
        !allowed.has(chat) || typeof id !== "string" || !id || id.length > 256 || typeof body !== "string") return;
    if (!body.trim() || Array.from(body).length > 16000) return;
    if (chat === selfChat) {
      const trimmed = body.trimEnd();
      if (!trimmed.endsWith(".") || !trimmed.slice(0, -1).trim()) return;
    } else if (fromMe) {
      return;
    }
    const event = { chat_id: chat, provider_message_id: id, origin: "user", text: body };
    const sequence = Math.max(Date.now(), lastSequence + 1);
    lastSequence = sequence;
    const path = join(directory, String(sequence).padStart(16, "0") + "-" + randomUUID() + ".json");
    writes = writes.then(async () => {
      await writeReceipt(path, event);
      void deliver();
    }).catch(() => onError("WhatsApp inbox could not save an incoming event"));
  }

  client.on("message_create", onMessage);
  const timer = setInterval(() => void deliver(), pollMs);
  timer.unref();
  return () => {
    stopped = true;
    clearInterval(timer);
    client.off("message_create", onMessage);
  };
}

export async function startDeliveryBridge(client, {
  token = process.env.LEADGEN_WHATSAPP_BRIDGE_TOKEN,
  chats = (process.env.LEADGEN_WHATSAPP_CHATS || "").split(","),
  selfChat = process.env.LEADGEN_WHATSAPP_SELF_CHAT?.trim() || null,
  selfChatAliases = [],
  port = Number(process.env.LEADGEN_WHATSAPP_BRIDGE_PORT || "8790"),
  directory = join(ROOT, ".runtime", "whatsapp-bridge", "receipts"),
  inbound = process.env.LEADGEN_WHATSAPP_INBOUND_URL ? {
    url: process.env.LEADGEN_WHATSAPP_INBOUND_URL, token: process.env.LEADGEN_WHATSAPP_TOKEN,
  } : null,
} = {}) {
  if (!token || !/^[!-~]+$/.test(token)) {
    throw new Error("Set LEADGEN_WHATSAPP_BRIDGE_TOKEN to a bearer token without whitespace");
  }
  const allowed = new Set(chats.map((chat) => chat.trim()).filter(Boolean));
  if (!allowed.size) throw new Error("Set LEADGEN_WHATSAPP_CHATS to the authorized chat IDs");
  const directChats = [...allowed].filter((chat) => DIRECT_CHAT.test(chat));
  if (selfChat !== null && !directChats.includes(selfChat)) {
    throw new Error("Set LEADGEN_WHATSAPP_SELF_CHAT to an authorized direct chat ID");
  }
  const sharedChat = selfChat ?? (directChats.length === 1 ? directChats[0] : null);
  const aliases = new Set(sharedChat ? selfChatAliases : []);
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    throw new Error("The WhatsApp bridge port must be between 0 and 65535");
  }

  await mkdir(directory, { recursive: true, mode: 0o700 });
  const active = new Set();
  const receiptPath = (id) => join(directory, id + ".sent.json");

  async function ready() {
    try {
      return await client.getState() === "CONNECTED";
    } catch {
      return false;
    }
  }

  async function send(response, payload) {
    const { message_id, attempt_id, chat_id, text } = payload;
    const fingerprint = createHash("sha256").update(JSON.stringify([chat_id, text])).digest("hex");
    if (active.has(message_id)) {
      return respond(response, 409, { outcome: "uncertain", error_code: "bridge_send_in_progress" });
    }
    active.add(message_id);
    try {
      const receipt = await readRecord(receiptPath(message_id));
      if (receipt) {
        if (receipt.fingerprint !== fingerprint) {
          return respond(response, 409, { outcome: "failed", error_code: "bridge_payload_conflict" });
        }
        return respond(response, 200, { outcome: "sent", provider_message_id: receipt.provider_message_id });
      }

      const attemptPath = join(directory, message_id + "." + attempt_id + ".pending.json");
      if (await readRecord(attemptPath)) {
        return respond(response, 409, { outcome: "uncertain", error_code: "bridge_attempt_unconfirmed" });
      }

      if (!await ready()) {
        return respond(response, 503, { outcome: "retry", error_code: "whatsapp_not_ready" });
      }
      try {
        await writeExclusive(attemptPath, { chat_id, fingerprint });
      } catch (error) {
        if (error.code === "EEXIST") {
          return respond(response, 409, { outcome: "uncertain", error_code: "bridge_attempt_unconfirmed" });
        }
        return respond(response, 503, { outcome: "retry", error_code: "bridge_reservation_failed" });
      }

      // Keep stored package text and receipt fingerprints stable, including for older queued messages.
      const outboundText = chat_id === sharedChat && text.trimEnd().endsWith(".")
        ? text.trimEnd() + "\n\n— LeadGEN" : text;
      const message = await client.sendMessage(chat_id, outboundText, {
        sendSeen: false, linkPreview: false, waitUntilMsgSent: true,
      });
      const providerId = message?.id?._serialized;
      if (typeof providerId !== "string" || !providerId.trim() || providerId.length > 256) {
        return respond(response, 502, { outcome: "uncertain", error_code: "whatsapp_receipt_missing" });
      }
      await writeReceipt(receiptPath(message_id), {
        chat_id, fingerprint, outcome: "sent", provider_message_id: providerId,
      });
      return respond(response, 200, { outcome: "sent", provider_message_id: providerId });
    } catch {
      return respond(response, 502, { outcome: "uncertain", error_code: "bridge_send_uncertain" });
    } finally {
      active.delete(message_id);
    }
  }

  const server = createServer(async (request, response) => {
    if (!authorized(request.headers.authorization, token)) {
      return respond(response, 401, { outcome: "failed", error_code: "bridge_unauthorized" });
    }
    try {
      if (request.method === "GET" && request.url === "/health") {
        const connected = await ready();
        return respond(response, connected ? 200 : 503, { ready: connected });
      }
      const receipt = request.method === "GET" && RECEIPT_ROUTE.exec(request.url);
      if (receipt) {
        const saved = await readRecord(receiptPath(receipt[1]));
        if (!saved || !allowed.has(saved.chat_id)) return respond(response, 404, { receipt: null });
        return respond(response, 200, {
          outcome: "sent", chat_id: saved.chat_id, provider_message_id: saved.provider_message_id,
        });
      }
      if (request.method === "POST" && request.url === "/send") {
        let payload;
        try {
          payload = await readJson(request);
        } catch {
          return respond(response, 400, { outcome: "failed", error_code: "bridge_invalid_payload" });
        }
        if (!isPayload(payload)) {
          return respond(response, 400, { outcome: "failed", error_code: "bridge_invalid_payload" });
        }
        if (!allowed.has(payload.chat_id)) {
          return respond(response, 403, { outcome: "failed", error_code: "bridge_chat_not_allowed" });
        }
        return await send(response, payload);
      }
      return respond(response, 404, { error: "Route not found" });
    } catch {
      return respond(response, 500, { error: "Bridge request failed" });
    }
  });

  const listening = once(server, "listening");
  server.listen(port, "127.0.0.1");
  await listening;
  if (inbound) {
    try {
      const detach = await startInbox(client, allowed, sharedChat, aliases, join(directory, "inbox"), inbound);
      server.once("close", detach);
    } catch (error) {
      server.close();
      throw error;
    }
  }
  return server;
}

async function runStandalone() {
  loadProjectEnv([
    "LEADGEN_WHATSAPP_TOKEN", "LEADGEN_WHATSAPP_CHATS", "LEADGEN_WHATSAPP_SELF_CHAT",
    "LEADGEN_WHATSAPP_BRIDGE_TOKEN", "LEADGEN_WHATSAPP_BRIDGE_PORT", "LEADGEN_WHATSAPP_INBOUND_URL",
    "LEADGEN_WHATSAPP_BROWSER_PATH", "LEADGEN_PERSONAL_ASSISTANT_DIR",
  ]);
  const assistant = process.env.LEADGEN_PERSONAL_ASSISTANT_DIR || join(dirname(ROOT.replace(/[\\/]$/, "")), "personal assistant");
  const requireAssistant = createRequire(join(resolve(assistant), "package.json"));
  const { Client, LocalAuth } = requireAssistant("whatsapp-web.js");
  const pairing = process.argv.includes("--pair");
  const selfChat = process.env.LEADGEN_WHATSAPP_SELF_CHAT?.trim();
  const client = new Client({
    authStrategy: new LocalAuth({ dataPath: join(ROOT, ".runtime", "whatsapp-bridge", "auth") }),
    webVersionCache: { type: "none" },
    puppeteer: {
      headless: true,
      ...(process.env.LEADGEN_WHATSAPP_BROWSER_PATH
        ? { executablePath: process.env.LEADGEN_WHATSAPP_BROWSER_PATH } : {}),
    },
  });
  if (pairing) {
    return pairWhatsApp(client, {
      QRCode: requireAssistant("qrcode-terminal/vendor/QRCode"),
      level: requireAssistant("qrcode-terminal/vendor/QRCode/QRErrorCorrectLevel").L,
      envPath: join(ROOT, ".env"),
    });
  }
  if (!selfChat && !(process.env.LEADGEN_WHATSAPP_CHATS || "").split(",").some(
    (chat) => DIRECT_CHAT.test(chat.trim())
  )) {
    throw new Error("Link your WhatsApp account with node backend/whatsapp/bridge.mjs --pair");
  }

  let server;
  let stopping = false;
  async function stop(error) {
    if (stopping) return;
    stopping = true;
    if (error) {
      process.exitCode = 1;
      process.stderr.write(error + "\n");
    }
    server?.close();
    await client.destroy().catch(() => {});
  }
  client.once("qr", () => void stop("WhatsApp needs to be linked again. Run node backend/whatsapp/bridge.mjs --pair."));
  client.once("auth_failure", () => void stop("WhatsApp authentication failed."));
  client.once("disconnected", () => void stop("WhatsApp disconnected."));
  client.once("ready", async () => {
    if (stopping) return;
    try {
      const selfChatAliases = selfChat ? await linkedAccountChats(client) : [];
      if (stopping) return;
      if (selfChat && !selfChatAliases.includes(selfChat)) {
        await stop("The linked account differs from your configured self-chat. Run WhatsApp pairing again.");
        return;
      }
      server = await startDeliveryBridge(client, { selfChatAliases });
      if (stopping) {
        server.close();
        return;
      }
      process.stdout.write("WhatsApp connected.\n");
    } catch (error) {
      await stop("WhatsApp bridge could not start: " + error.message);
    }
  });
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.once(signal, () => void stop());
  }
  try {
    await client.initialize();
  } catch {
    await stop("Could not start WhatsApp Web.");
  }
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  runStandalone().catch((error) => {
    process.stderr.write("WhatsApp bridge startup failed: " + error.message + "\n");
    process.exitCode = 1;
  });
}
