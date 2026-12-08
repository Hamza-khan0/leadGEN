import { request } from "node:http";

export function requestLoopback(url, { method, headers, body, timeout, limit }) {
  if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.username || url.password) {
    throw new Error("Expected a direct loopback connection");
  }
  return new Promise((resolve, reject) => {
    const outgoing = request(url, {
      method, headers, agent: false, signal: AbortSignal.timeout(timeout),
    }, async (incoming) => {
      try {
        const chunks = [];
        let size = 0;
        for await (const chunk of incoming) {
          size += chunk.length;
          if (size > limit) throw new Error("Loopback response exceeds its size limit");
          chunks.push(chunk);
        }
        resolve({ status: incoming.statusCode, data: Buffer.concat(chunks) });
      } catch (error) {
        incoming.destroy();
        reject(error);
      }
    });
    outgoing.on("error", reject);
    outgoing.end(body);
  });
}
