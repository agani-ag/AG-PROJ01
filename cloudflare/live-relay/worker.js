// SyncUp Live — the relay for live signals (user, 2 Dec 2026).
//
// Phones and the admin portal open a WebSocket OUT to this Worker; one Durable Object ("hub") keeps every socket and
// passes small messages between them by ROOM. Only signals travel here — "chat 12 changed", "typing", who's online,
// a Together activity's state; messages, files and photos still go through the SyncUp API and Cloudinary. When the
// relay can't be reached, the app falls back to polling + pushes, exactly as before.
//
// Who may do what comes from a TICKET the SyncUp server signs (HMAC-SHA256 with LIVE_SECRET, shared with this
// Worker), so this Worker never calls the server:
//   ticket = base64url(JSON claims) + "." + base64url(HMAC(claims part))
//   claims = { sub, listen: [rooms], join: [patterns], pub: [patterns], exp }   ("room:*" = any room starting "room:")
//
// Client → relay:  {t:"pub", room, data}  {t:"join", room}  {t:"leave", room}  {t:"who", room}  {t:"ping"}
// Relay → client:  {t:"hello", sub, rooms}  {t:"msg", room, from, data}  {t:"who", room, subs, people}  {t:"pong"}
//                  {t:"error", error}       (closes with 4001 when the ticket runs out: fetch a new one)
//
// The SyncUp server can send too (POST /publish, body {room, data, ts}, header X-Live-Signature = hex HMAC of the
// body with LIVE_SECRET; older than a minute is refused) — e.g. "the settings changed" to everyone.

const MAX_MESSAGE = 8 * 1024;     // bytes: signals only
const MAX_PUBLISH = 64 * 1024;    // the server's own signed signals (a chat message itself, to a few rooms)
const MAX_ITEMS = 10;             // rooms in one server publish
const MAX_ROOMS = 50;             // rooms one socket listens to
const BURST = 80;                 // messages a socket may send at once…
const REFILL_PER_SEC = 30;        // …and per second after that (the remote's pointer sends 25 a second)

const enc = new TextEncoder();
const dec = new TextDecoder();

function b64urlToBytes(s) {
  const b64 = s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function verifyBody(body, signature, secret) {
  if (!secret || !/^[0-9a-f]{64}$/.test(signature || "")) return false;
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  const sig = new Uint8Array(signature.match(/../g).map((h) => parseInt(h, 16)));
  return crypto.subtle.verify("HMAC", key, sig, enc.encode(body));
}

async function verifyTicket(ticket, secret) {
  const [body, sig] = String(ticket || "").split(".");
  if (!body || !sig || !secret) return null;
  try {
    const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
    if (!(await crypto.subtle.verify("HMAC", key, b64urlToBytes(sig), enc.encode(body)))) return null;
    const claims = JSON.parse(dec.decode(b64urlToBytes(body)));
    if (!claims || typeof claims.sub !== "string" || !(claims.exp > Date.now() / 1000)) return null;
    return claims;
  } catch {
    return null;
  }
}

function allowed(patterns, room) {
  if (typeof room !== "string" || !room || room.length > 120) return false;
  return (patterns || []).some((p) => (p.endsWith("*") ? room.startsWith(p.slice(0, -1)) : room === p));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") return new Response("ok", { headers: { "Cache-Control": "no-store" } });
    if (url.pathname === "/publish" && request.method === "POST") {
      const body = await request.text();
      if (body.length > MAX_PUBLISH || !(await verifyBody(body, request.headers.get("X-Live-Signature"), env.LIVE_SECRET))) {
        return new Response("Bad signature", { status: 401 });
      }
      let m;
      try { m = JSON.parse(body); } catch { return new Response("Not JSON", { status: 400 }); }
      // One room ({room, data}) or several at once ({items: [{room, data}…]}): one call from the server.
      const items = Array.isArray(m.items) ? m.items : [{ room: m.room, data: m.data }];
      if (!items.length || items.length > MAX_ITEMS || items.some((i) => !i || typeof i.room !== "string" || !i.room)
          || !(Math.abs(Date.now() / 1000 - (m.ts || 0)) < 60)) {
        return new Response("Bad message", { status: 400 });
      }
      const hub = env.HUB.get(env.HUB.idFromName("hub"));
      return hub.fetch(new Request("https://hub/publish", { method: "POST", body }));
    }
    if (url.pathname !== "/live") return new Response("Not found", { status: 404 });
    if (request.headers.get("Upgrade") !== "websocket") return new Response("Expected a WebSocket", { status: 426 });
    const claims = await verifyTicket(url.searchParams.get("ticket"), env.LIVE_SECRET);
    if (!claims) return new Response("Bad or old ticket", { status: 401 });
    const headers = new Headers(request.headers);
    headers.set("X-Live-Claims", JSON.stringify(claims));
    const hub = env.HUB.get(env.HUB.idFromName("hub"));
    return hub.fetch(new Request(request, { headers }));
  },
};

// One hub for everyone: fine for SyncUp's size (a Durable Object holds thousands of sockets). Sockets hibernate
// between messages, so idle connections cost nothing; protocol pings are answered without waking it.
export class Hub {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('{"t":"ping"}', '{"t":"pong"}'));
  }

  async fetch(request) {
    if (new URL(request.url).pathname === "/publish") {
      const m = JSON.parse(await request.text());
      const items = Array.isArray(m.items) ? m.items : [{ room: m.room, data: m.data }];
      let sent = 0;
      for (const i of items) sent += this.send(null, i.room, JSON.stringify({ t: "msg", room: i.room, from: "server", data: i.data ?? null }));
      return new Response(JSON.stringify({ sent }), { headers: { "Content-Type": "application/json" } });
    }
    const claims = JSON.parse(request.headers.get("X-Live-Claims") || "{}");
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    this.ctx.acceptWebSocket(server);
    const listen = Array.isArray(claims.listen) ? claims.listen.filter((r) => typeof r === "string").slice(0, MAX_ROOMS) : [];
    server.serializeAttachment({
      sub: claims.sub, dev: claims.dev ?? null, exp: claims.exp, listen,
      join: claims.join || [], pub: claims.pub || [],
      tokens: BURST, at: Date.now(),
    });
    server.send(JSON.stringify({ t: "hello", sub: claims.sub, rooms: listen }));
    return new Response(null, { status: 101, webSocket: client });
  }

  async webSocketMessage(ws, raw) {
    const a = ws.deserializeAttachment();
    if (!a) return ws.close(1011, "lost");
    if (!(a.exp > Date.now() / 1000)) return ws.close(4001, "ticket expired");
    // A little token bucket: a phone stuck in a loop can't flood everyone.
    const now = Date.now();
    a.tokens = Math.min(BURST, a.tokens + ((now - a.at) / 1000) * REFILL_PER_SEC);
    a.at = now;
    if (a.tokens < 1) return ws.send(JSON.stringify({ t: "error", error: "slow down" }));
    a.tokens -= 1;
    const size = typeof raw === "string" ? raw.length : raw.byteLength;
    if (size > MAX_MESSAGE) {
      ws.serializeAttachment(a);
      return ws.send(JSON.stringify({ t: "error", error: "too big" }));
    }
    let m;
    try {
      m = JSON.parse(typeof raw === "string" ? raw : dec.decode(raw));
    } catch {
      ws.serializeAttachment(a);
      return ws.send(JSON.stringify({ t: "error", error: "not JSON" }));
    }
    switch (m && m.t) {
      case "join":
        if (allowed(a.join, m.room) && !a.listen.includes(m.room) && a.listen.length < MAX_ROOMS) a.listen.push(m.room);
        else if (!allowed(a.join, m.room)) ws.send(JSON.stringify({ t: "error", error: "can't join " + String(m.room) }));
        break;
      case "leave":
        a.listen = a.listen.filter((r) => r !== m.room);
        break;
      case "pub": {
        if (!allowed(a.pub, m.room)) {
          ws.send(JSON.stringify({ t: "error", error: "can't send to " + String(m.room) }));
          break;
        }
        this.send(ws, m.room, JSON.stringify({ t: "msg", room: m.room, from: a.sub, data: m.data ?? null }));
        break;
      }
      case "who": {
        // Who listens to a room you may send to or listen to (Pesu "online", a Together room's members).
        if (allowed(a.pub, m.room) || a.listen.includes(m.room)) {
          // subs: who (each once); people: every connection, with its install when it has one.
          const subs = new Set();
          const people = [];
          for (const other of this.ctx.getWebSockets()) {
            const b = other.deserializeAttachment();
            if (b && b.listen.includes(m.room)) {
              subs.add(b.sub);
              people.push({ sub: b.sub, dev: b.dev });
            }
          }
          ws.send(JSON.stringify({ t: "who", room: m.room, subs: [...subs], people: people.slice(0, 2000) }));
        }
        break;
      }
      default:
        ws.send(JSON.stringify({ t: "error", error: "unknown" }));
    }
    ws.serializeAttachment(a);
  }

  /** [out] to every socket listening to [room] but [except]; how many it reached. */
  send(except, room, out) {
    let n = 0;
    for (const other of this.ctx.getWebSockets()) {
      if (other === except) continue;
      const b = other.deserializeAttachment();
      if (b && b.listen.includes(room)) {
        try { other.send(out); n++; } catch { /* it's going away */ }
      }
    }
    return n;
  }

  async webSocketClose(ws, code, reason) {
    try { ws.close(code, reason); } catch { /* already closed */ }
  }

  async webSocketError() {}
}
