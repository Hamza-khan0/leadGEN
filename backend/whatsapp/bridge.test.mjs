import assert from "node:assert/strict";
import { EventEmitter } from 'node:events';
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { createServer } from 'node:http';
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from 'node:test';
import { setTimeout as delay } from "node:timers/promises";
import { startDeliveryBridge } from "./bridge.mjs";
import { linkedAccountChats, saveLinkedChat } from "./pairing.mjs";

const message = {
  message_id: "a".repeat(32), attempt_id: "b".repeat(32), chat_id: "origin-chat",
  text: "Lead\nFixture lead\n\nDraft for review\nHello.",
};

async function fixture() {
  const directory = await mkdtemp(join(tmpdir(), "leadgen-bridge-test-"));
  let connected = true;
  let fail = false;
  const sends = [];
  const client = {
    getState: async () => connected ? "CONNECTED" : "UNPAIRED",
    async sendMessage(chat, text, options) {
      sends.push({ chat, text, options });
      if (fail) throw new Error("Test send outcome lost");
      return { id: { _serialized: "provider-fixture" } };
    },
  };
  let server;
  async function start() {
    server = await startDeliveryBridge(client, { directory, chats: ["origin-chat"], token: "fixture", port: 0 });
  }
  async function close() {
    if (server) {
      const closing = new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
      server.closeAllConnections();
      await closing;
      server = null;
    }
  }
  async function call(path, value, token = "fixture") {
    const response = await fetch("http://127.0.0.1:" + server.address().port + path, {
      method: value ? "POST" : "GET",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: value ? JSON.stringify(value) : undefined,
    });
    return { status: response.status, body: await response.json() };
  }
  await start();
  return {
    call, sends, start, close,
    disconnect() { connected = false; },
    fail() { fail = true; },
    async cleanup() {
      await close();
      await rm(directory, { recursive: true, force: true });
    },
  };
}

test("authorized output calls the existing client and reuses the receipt after restart", async () => {
  const env = await fixture();
  try {
    assert.equal((await env.call("/send", message, "bad-token")).status, 401);
    assert.equal((await env.call("/send", { ...message, chat_id: "different-chat" })).status, 403);
    assert.equal((await env.call("/health")).status, 200);
    assert.equal((await env.call("/send", message)).body.provider_message_id, "provider-fixture");
    assert.deepEqual(env.sends, [{
      chat: message.chat_id, text: message.text,
      options: { sendSeen: false, linkPreview: false, waitUntilMsgSent: true },
    }]);

    await env.close();
    await env.start();
    assert.deepEqual((await env.call("/receipt/" + message.message_id)).body, {
      outcome: "sent", chat_id: message.chat_id, provider_message_id: "provider-fixture",
    });
    assert.equal((await env.call("/send", { ...message, attempt_id: "c".repeat(32) })).body.outcome, "sent");
    assert.equal(env.sends.length, 1);
    assert.equal((await env.call("/send", { ...message, text: "Different payload" })).status, 409);
  } finally {
    await env.cleanup();
  }
});

test("a disconnected client retries safely and an unconfirmed attempt is held across restart", async () => {
  const offline = await fixture();
  try {
    offline.disconnect();
    assert.equal((await offline.call("/health")).status, 503);
    assert.equal((await offline.call("/send", message)).body.outcome, "retry");
    assert.equal(offline.sends.length, 0);
  } finally {
    await offline.cleanup();
  }

  const lost = await fixture();
  try {
    lost.fail();
    assert.equal((await lost.call("/send", message)).body.outcome, "uncertain");
    await lost.close();
    await lost.start();
    assert.equal((await lost.call("/send", message)).body.error_code, "bridge_attempt_unconfirmed");
    assert.equal((await lost.call("/receipt/" + message.message_id)).status, 404);
    assert.equal(lost.sends.length, 1);
  } finally {
    await lost.cleanup();
  }
});

async function waitFor(predicate) {
  for (let i = 0; i < 150; i++) {
    if (await predicate()) return;
    await delay(20);
  }
  assert.fail("WhatsApp fixture did not reach expected state");
}

async function closeServer(server) {
  const closed = new Promise((resolve) => server.close(resolve));
  server.closeAllConnections();
  await closed;
}

test("authorized incoming chat messages survive disconnect and bridge restart", async () => {
  const directory = await mkdtemp(join(tmpdir(), "leadgen-inbox-test-"));
  const chat = "origin@lid";
  const alias = "me@c.us";
  const requests = [];
  let available = false;
  const api = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    requests.push({
      path: request.url, auth: request.headers.authorization,
      event: JSON.parse(Buffer.concat(chunks)),
    });
    response.writeHead(available ? 202 : 503);
    response.end();
  });
  await new Promise((resolve) => api.listen(0, "127.0.0.1", resolve));
  const client = new EventEmitter();
  client.getState = async () => "CONNECTED";
  const otherChat = "other@c.us";
  const options = { token: "bridge-token", chats: [chat, otherChat, "authorized@g.us"], selfChat: chat,
    selfChatAliases: [chat, alias], directory, port: 0,
    inbound: { url: "http://127.0.0.1:" + api.address().port + "/api/whatsapp/inbound",
      token: "api-token", pollMs: 20, onError() {} } };
  let bridge;
  const emit = (body, id, extra = {}) => client.emit("message_create", {
    body, type: "chat", fromMe: true, from: "me@c.us", to: chat, id: { _serialized: id }, ...extra,
  });
  const sends = [];
  client.sendMessage = async (destination, text) => {
    sends.push(text);
    assert.equal(destination, chat);
    emit(text, "service-echo", { to: alias });
    return { id: { _serialized: "service-echo" } };
  };
  try {
    bridge = await startDeliveryBridge(client, options);
    const outbound = { ...message, chat_id: chat, text: "The draft is ready.  " };
    const sendUrl = "http://127.0.0.1:" + bridge.address().port + "/send";
    for (let attempt = 0; attempt < 2; attempt++) {
      const reply = await fetch(sendUrl, {
        method: "POST", headers: { Authorization: "Bearer bridge-token", "Content-Type": "application/json" },
        body: JSON.stringify(outbound),
      });
      assert.equal(reply.status, 200);
      assert.equal((await reply.json()).provider_message_id, "service-echo");
    }
    assert.deepEqual(sends, ["The draft is ready.\n\n— LeadGEN"]);
    emit("Lead: service output", "outgoing");
    emit("Casual note without the marker", "unmarked");
    emit(".", "empty-marker");
    emit("Not an authorized chat.", "blocked", { to: "blocked@lid" });
    emit("A group message.", "group", { to: "authorized@g.us" });
    emit("A media caption.", "media", { type: "image" });
    emit("My text sent to another chat.", "other-outgoing", { to: otherChat });
    emit("Find bookshops in Lahore.", "request-1", { to: alias });
    await waitFor(() => requests.length === 1);
    await closeServer(bridge);
    bridge = null;

    const damaged = "0000000000000001-a.json";
    await writeFile(join(directory, "inbox", damaged), "null");
    available = true;
    requests.length = 0;
    bridge = await startDeliveryBridge(client, options);
    await waitFor(() => requests.length === 1);
    assert.deepEqual(requests[0], {
      path: "/api/whatsapp/inbound", auth: "Bearer api-token",
      event: { chat_id: chat, provider_message_id: "request-1", origin: "user", text: "Find bookshops in Lahore." },
    });
    emit("FIT-0123456789abcdef0123456789abcdef Only in Lahore. ", "request-2");
    emit("A plain message from another number", "request-3", { from: otherChat, to: "me@c.us", fromMe: false });
    await waitFor(async () => requests.length === 3 &&
      !(await readdir(join(directory, "inbox"))).some((name) => name.endsWith(".json")));
    assert.equal(requests[1].event.text, "FIT-0123456789abcdef0123456789abcdef Only in Lahore. ");
    assert.equal(requests[2].event.text, "A plain message from another number");
    assert.deepEqual(await readdir(join(directory, "inbox", "rejected")), [damaged]);
  } finally {
    if (bridge) await closeServer(bridge);
    await closeServer(api);
    await rm(directory, { recursive: true, force: true });
  }
});

test("pairing discovers the linked account and updates only its WhatsApp settings", async (t) => {
  const directory = await mkdtemp(join(tmpdir(), "leadgen-qr-test-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const envPath = join(directory, ".env");
  const client = {
    info: { wid: { _serialized: "12345@c.us" } },
    async getContactLidAndPhone(ids) {
      assert.deepEqual(ids, ["12345@c.us"]);
      return [{ pn: "12345@c.us", lid: "67890@lid" }];
    },
  };
  const aliases = await linkedAccountChats(client);
  assert.deepEqual(aliases, ["12345@c.us", "67890@lid"]);
  await assert.rejects(linkedAccountChats({ info: { wid: { _serialized: "12345@g.us" } } }));

  const otherSettings = "# Other settings\r\nOPENAI_API_KEY=fixture-value\r\nLEADGEN_WHATSAPP_TOKEN=fixture-token\r\n";
  await writeFile(envPath, otherSettings + "LEADGEN_WHATSAPP_SELF_CHAT=\r\n" +
    "LEADGEN_WHATSAPP_CHATS=test-chat,23456@c.us\r\n");
  const expected = otherSettings + "LEADGEN_WHATSAPP_SELF_CHAT=12345@c.us\r\n" +
    "LEADGEN_WHATSAPP_CHATS=23456@c.us,12345@c.us\r\n";
  await saveLinkedChat(envPath, aliases);
  assert.equal(await readFile(envPath, "utf8"), expected);
  await saveLinkedChat(envPath, [...aliases].reverse());
  assert.equal(await readFile(envPath, "utf8"), expected);
});
