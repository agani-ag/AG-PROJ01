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
// Relay → client:  {t:"hello", sub, rooms}  {t:"msg", room, from, data}  {t:"who", room, subs}  {t:"pong"}
//                  {t:"error", error}       (closes with 4001 when the ticket runs out: fetch a new one)

const MAX_MESSAGE = 8 * 1024;     // bytes: signals only
const MAX_ROOMS = 50;             // rooms one socket listens to
const BURST = 40;                 // messages a socket may send at once…
const REFILL_PER_SEC = 4;         // …and per second after that

const enc = new TextEncoder();
const dec = new TextDecoder();

function b64urlToBytes(s) {
  const b64 = s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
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
    const claims = JSON.parse(request.headers.get("X-Live-Claims") || "{}");
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    this.ctx.acceptWebSocket(server);
    const listen = Array.isArray(claims.listen) ? claims.listen.filter((r) => typeof r === "string").slice(0, MAX_ROOMS) : [];
    server.serializeAttachment({
      sub: claims.sub, exp: claims.exp, listen,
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
        const out = JSON.stringify({ t: "msg", room: m.room, from: a.sub, data: m.data ?? null });
        for (const other of this.ctx.getWebSockets()) {
          if (other === ws) continue;
          const b = other.deserializeAttachment();
          if (b && b.listen.includes(m.room)) {
            try { other.send(out); } catch { /* it's going away */ }
          }
        }
        break;
      }
      case "who": {
        // Who listens to a room you may send to or listen to (Pesu "online", a Together room's members).
        if (allowed(a.pub, m.room) || a.listen.includes(m.room)) {
          const subs = new Set();
          for (const other of this.ctx.getWebSockets()) {
            const b = other.deserializeAttachment();
            if (b && b.listen.includes(m.room)) subs.add(b.sub);
          }
          ws.send(JSON.stringify({ t: "who", room: m.room, subs: [...subs] }));
        }
        break;
      }
      default:
        ws.send(JSON.stringify({ t: "error", error: "unknown" }));
    }
    ws.serializeAttachment(a);
  }

  async webSocketClose(ws, code, reason) {
    try { ws.close(code, reason); } catch { /* already closed */ }
  }

  async webSocketError() {}
}
