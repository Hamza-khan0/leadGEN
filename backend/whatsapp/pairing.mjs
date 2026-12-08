import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { readFile, rename, unlink, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { parseEnv } from "node:util";

const ACCOUNT_ID = /^\d+@(?:c\.us|lid)$/;
const SELF_CHAT = "LEADGEN_WHATSAPP_SELF_CHAT";
const CHATS = "LEADGEN_WHATSAPP_CHATS";

export async function linkedAccountChats(client) {
  const primary = client.info?.wid?._serialized;
  if (!ACCOUNT_ID.test(primary ?? "")) {
    throw new Error("Could not identify the linked WhatsApp account");
  }

  let alternate;
  try {
    [alternate] = await client.getContactLidAndPhone([primary]);
  } catch {
    // The client may only expose one identifier for this account.
  }
  const aliases = [primary];
  if (alternate?.lid && /^\d+@lid$/.test(alternate.lid) && primary.endsWith("@c.us")) {
    aliases.push(alternate.lid);
  }
  if (alternate?.pn && /^\d+@c\.us$/.test(alternate.pn) && primary.endsWith("@lid")) {
    aliases.push(alternate.pn);
  }
  return aliases;
}

export async function saveLinkedChat(path, aliases) {
  const original = await readFile(path, "utf8");
  const settings = parseEnv(original);
  const previous = settings[SELF_CHAT];
  const selfChat = aliases.includes(previous) ? previous : aliases[0];
  const chats = (settings[CHATS] || "").split(",").map((chat) => chat.trim());
  const allowed = new Set(chats.filter((chat) => chat && chat !== "test-chat" &&
    chat !== previous && !aliases.includes(chat)));
  allowed.add(selfChat);
  if (settings[SELF_CHAT] === selfChat && settings[CHATS] === [...allowed].join(",")) return;

  const newline = original.includes("\r\n") ? "\r\n" : "\n";
  const remaining = original.replace(
    /^[ \t]*(?:export[ \t]+)?LEADGEN_WHATSAPP_(?:SELF_CHAT|CHATS)[ \t]*=[^\r\n]*(?:\r?\n|$)/gm, "",
  );
  const separator = remaining && !remaining.endsWith("\n") ? newline : "";
  const updated = remaining + separator + SELF_CHAT + "=" + selfChat + newline +
    CHATS + "=" + [...allowed].join(",") + newline;
  const parsed = parseEnv(updated);
  if (parsed[SELF_CHAT] !== selfChat || parsed[CHATS] !== [...allowed].join(",") ||
      Object.entries(settings).some(([key, value]) =>
        key !== SELF_CHAT && key !== CHATS && parsed[key] !== value)) {
    throw new Error("Could not update the WhatsApp settings safely");
  }

  const temporary = path + "." + randomUUID() + ".tmp";
  try {
    await writeFile(temporary, updated, { encoding: "utf8", flag: "wx", mode: 0o600 });
    await rename(temporary, path);
  } finally {
    await unlink(temporary).catch(() => {});
  }
}

function renderCode(QRCode, level, value) {
  const qr = new QRCode(-1, level);
  qr.addData(value);
  qr.make();
  const size = qr.getModuleCount();
  const cells = [];
  for (let row = 0; row < size; row++) {
    for (let column = 0; column < size; column++) {
      if (qr.isDark(row, column)) cells.push("M" + column + " " + row + "h1v1h-1z");
    }
  }
  return '<svg role="img" aria-label="WhatsApp pairing QR code" width="360" height="360" ' +
    'style="max-width:100%;height:auto" shape-rendering="crispEdges" viewBox="-4 -4 ' +
    (size + 8) + ' ' + (size + 8) + '"><rect x="-4" y="-4" width="' + (size + 8) +
    '" height="' + (size + 8) + '" fill="white"/><path d="' + cells.join("") + '"/></svg>';
}

export async function pairWhatsApp(client, { QRCode, level, envPath, port = 8791 }) {
  let status = "Starting WhatsApp Web. The QR code will appear here.";
  let code = "";
  let finished = false;
  let timeout;
  const server = createServer((request, response) => {
    const expectedHost = "127.0.0.1:" + server.address().port;
    if (request.headers.host !== expectedHost || request.method !== "GET" || request.url !== "/") {
      response.writeHead(404, { "Cache-Control": "no-store" }).end();
      return;
    }
    response.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
    });
    response.end('<!doctype html><html lang="en"><head><meta charset="utf-8">' +
      '<meta name="viewport" content="width=device-width,initial-scale=1">' +
      (finished ? '' : '<meta http-equiv="refresh" content="4">') +
      '<title>Link WhatsApp to LeadGEN</title></head>' +
      '<body style="max-width:38rem;margin:3rem auto;padding:0 1rem;font:1.1rem system-ui">' +
      '<h1>Link WhatsApp to LeadGEN</h1><p>' + status + '</p>' + code + '</body></html>');
  });

  const listening = once(server, "listening");
  server.listen(port, "127.0.0.1");
  await listening;
  process.stdout.write("WhatsApp pairing page: http://127.0.0.1:" + server.address().port + "/\n");

  function finish(message, exitCode) {
    if (finished) return;
    finished = true;
    code = "";
    status = message;
    clearTimeout(timeout);
    process.stdout.write(message + "\n");
    process.exitCode = exitCode;
    setTimeout(() => server.close(), 60_000);
    void client.destroy().catch(() => {});
  }

  timeout = setTimeout(() => finish("Pairing timed out. Start pairing again to get a new QR code.", 1), 15 * 60_000);
  client.on("qr", (value) => {
    if (finished) return;
    try {
      code = renderCode(QRCode, level, value);
      status = "On your phone, open WhatsApp → Linked Devices → Link a Device, then scan this code.";
    } catch {
      finish("Could not display the WhatsApp QR code.", 1);
    }
  });
  client.on("authenticated", () => {
    if (finished) return;
    code = "";
    status = "WhatsApp authenticated. Saving your LeadGEN connection.";
  });
  client.once("ready", async () => {
    if (finished) return;
    try {
      const aliases = await linkedAccountChats(client);
      if (finished) return;
      await saveLinkedChat(envPath, aliases);
      finish("WhatsApp linked. LeadGEN saved your self-chat automatically.", 0);
    } catch {
      finish("WhatsApp linked, but LeadGEN could not save your self-chat. Run pairing again.", 1);
    }
  });
  client.once("auth_failure", () => finish("WhatsApp authentication failed. Start pairing again.", 1));
  client.once("disconnected", () => finish("WhatsApp disconnected. Start pairing again.", 1));
  for (const signal of ["SIGINT", "SIGTERM"]) {
    process.once(signal, async () => {
      await client.destroy().catch(() => {});
      process.exit(0);
    });
  }
  try {
    await client.initialize();
  } catch {
    finish("Could not start WhatsApp Web. Start pairing again.", 1);
  }
}
