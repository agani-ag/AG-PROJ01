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
//
// SyncUp Group over the internet (user, 1 Jan 2027): wss://…/group/<6-letter code>?ticket=…&role=host|guest&key=…
// Each group is a Durable Object of its own ([GroupRoom]), so songs, voice and videos never slow the chat signals.
// It passes BINARY frames between the host's phone and its guests and can't read them: the phones agree on their
// own keys (the 4 digits both show), and everything after that is sealed. See [GroupRoom] for the frames.
//
// Talk calls and big files between two devices (user, 1 Jan 2027): GET /ice?ticket=… → {iceServers, relay}. The two
// devices find each other with Cloudflare's STUN, and when they may not (or can't) connect directly, sound, picture
// or files pass through a TURN relay, encrypted end to end. Only free services (user, 1 Jan 2027): Metered's free plan,
// METERED_DOMAIN (wrangler.toml) and METERED_API_KEY (secret). Its login is the same one every time and its free traffic
// is small, so the public /share page never gets it (the phone's side is enough) and the answer says how much may go
// through: fileMax bytes of files in one connection, videoKbps for a video call. Cloudflare's own relay (TURN_KEY_ID and
// TURN_KEY_API_TOKEN) needs a card; it's used instead when those are set. Without any, relay is false and only direct
// connections work.

const MAX_MESSAGE = 8 * 1024;     // bytes: signals only
const MAX_PUBLISH = 64 * 1024;    // the server's own signed signals (a chat message itself, to a few rooms)
const MAX_ITEMS = 10;             // rooms in one server publish
const MAX_ROOMS = 50;             // rooms one socket listens to
const BURST = 80;                 // messages a socket may send at once…
const REFILL_PER_SEC = 30;        // …and per second after that (the remote's pointer sends 25 a second)

const TURN_API = "https://rtc.live.cloudflare.com/v1/turn/keys";
const STUN = { urls: ["stun:stun.cloudflare.com:3478"] };
const ICE_TTL = 6 * 3600;         // seconds a call's relay login lasts
const ICE_TTL_SHARE = 2 * 3600;   // …and one for files on the public /share page
const METERED_KEEP = 10 * 60_000; // ms Metered's answer is kept (it's the same login each time)
const FILE_MB = 50;               // MB of files through the relay in one connection (RELAY_FILE_MB in wrangler.toml)
const VIDEO_KBPS = 500;           // a video call's picture through the relay (RELAY_VIDEO_KBPS)
const ICE_PER_HOUR = 60;          // relay logins one person (or browser) may get in an hour
const ICE_PER_HOUR_SHARE = 20;    // …and everybody behind one internet address on the public /share page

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

let metered = null;               // {key, at, servers}

/** Metered's relay servers with the account's login, or null. */
async function meteredServers(env) {
  const key = env.METERED_DOMAIN + "|" + env.METERED_API_KEY;
  if (metered && metered.key === key && Date.now() - metered.at < METERED_KEEP) return metered.servers;
  const base = env.METERED_DOMAIN.includes("://") ? env.METERED_DOMAIN : "https://" + env.METERED_DOMAIN;
  const r = await fetch(`${base}/api/v1/turn/credentials?apiKey=${encodeURIComponent(env.METERED_API_KEY)}`);
  if (!r.ok) {
    console.log("Metered login refused:", r.status);
    return null;
  }
  const list = await r.json();
  const servers = (Array.isArray(list) ? list : []).filter((s) => s && s.username && s.credential && s.urls)
    .map((s) => ({ urls: [].concat(s.urls), username: s.username, credential: s.credential }));
  if (!servers.length) return null;
  metered = { key, at: Date.now(), servers };
  return servers;
}

/** STUN, and a TURN login when this Worker has a relay. */
async function iceServers(claims, env, ip) {
  const cors = { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" };
  const calls = allowed(claims.join, "room:call-x"), files = allowed(claims.join, "room:p2p-x");
  if (!calls && !files) return Response.json({ error: "Not with this ticket" }, { status: 403, headers: cors });
  const most = { fileMax: (Number(env.RELAY_FILE_MB) || FILE_MB) * 1024 * 1024, videoKbps: Number(env.RELAY_VIDEO_KBPS) || VIDEO_KBPS };
  const none = (why) => Response.json({ iceServers: [STUN], relay: false, why, ...most }, { headers: cors });
  const own = env.TURN_KEY_ID && env.TURN_KEY_API_TOKEN, free = env.METERED_DOMAIN && env.METERED_API_KEY;
  if (!own && !free) return none("not set up");
  // Metered's login doesn't run out, so a page anybody can open doesn't get it: the phone brings the relay.
  if (!own && String(claims.sub).startsWith("web:")) return none("share page");
  const hub = env.HUB.get(env.HUB.idFromName("hub"));
  // The share page's tickets are for anyone ("web:<random>"): those are counted by internet address instead.
  const who = String(claims.sub).startsWith("web:") ? "ip:" + ip : String(claims.sub);
  const ok = await hub.fetch(new Request("https://hub/ice", { method: "POST", body: who }));
  if (ok.status !== 200) return Response.json({ error: "Too many calls. Try again later." }, { status: 429, headers: cors });
  const ttl = calls ? ICE_TTL : ICE_TTL_SHARE;
  try {
    if (!own) {
      const list = await meteredServers(env);
      return list ? Response.json({ iceServers: [STUN, ...list], relay: true, ttl, ...most }, { headers: cors }) : none("refused");
    }
    const r = await fetch(`${env.TURN_API || TURN_API}/${env.TURN_KEY_ID}/credentials/generate-ice-servers`, {
      method: "POST", body: JSON.stringify({ ttl }),
      headers: { Authorization: `Bearer ${env.TURN_KEY_API_TOKEN}`, "Content-Type": "application/json" },
    });
    if (!r.ok) {
      console.log("TURN login refused:", r.status);
      return none("refused");
    }
    const servers = [].concat((await r.json()).iceServers || []);
    // Port 53 is blocked by browsers and only slows the start down.
    const clean = servers.map((s) => ({ ...s, urls: [].concat(s.urls || []).filter((u) => !/:53(\?|$)/.test(u)) }))
      .filter((s) => s.urls.length);
    if (!clean.some((s) => s.username)) return none("empty");
    return Response.json({ iceServers: clean, relay: true, ttl, ...most }, { headers: cors });
  } catch (e) {
    console.log("TURN login failed:", e && e.message);
    return none("unreachable");
  }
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
    if (url.pathname === "/ice" && request.method === "GET") {
      const claims = await verifyTicket(url.searchParams.get("ticket"), env.LIVE_SECRET);
      if (!claims) return new Response("Bad or old ticket", { status: 401, headers: { "Access-Control-Allow-Origin": "*" } });
      return iceServers(claims, env, request.headers.get("CF-Connecting-IP") || "");
    }
    const group = url.pathname.match(/^\/group\/([A-Z0-9]{6})$/);
    if (group) {
      // Any SyncUp install's ticket (they may all join "room:*"): who gets in is the host's Accept.
      const claims = await verifyTicket(url.searchParams.get("ticket"), env.LIVE_SECRET);
      if (!claims || !allowed(claims.join, "room:group-" + group[1])) return new Response("Bad or old ticket", { status: 401 });
      const room = env.GROUPS.get(env.GROUPS.idFromName(group[1]));
      return room.fetch(request);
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
    this.ice = new Map();   // who got relay logins this hour: sub → [since, how many]
    this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('{"t":"ping"}', '{"t":"pong"}'));
  }

  /** May [sub] have another relay login? Kept in memory only: a little brake, not an account. */
  iceAllowed(sub) {
    const now = Date.now();
    if (this.ice.size > 5000) this.ice.clear();
    const had = this.ice.get(sub);
    if (!had || now - had[0] > 3600_000) { this.ice.set(sub, [now, 1]); return true; }
    had[1] += 1;
    return had[1] <= (sub.startsWith("ip:") ? ICE_PER_HOUR_SHARE : ICE_PER_HOUR);
  }

  async fetch(request) {
    const path = new URL(request.url).pathname;
    if (path === "/ice") return new Response(null, { status: this.iceAllowed(await request.text()) ? 200 : 429 });
    if (path === "/publish") {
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

// ------------------------------------------------------------------------------------------ SyncUp Group, far away
const GROUP_PHONES = 8;                       // the host's included (the app's limit)
const GROUP_FRAME = 200 * 1024;               // bytes in one frame (the app sends 64 KB pieces)
const GROUP_BURST = 32 * 1024 * 1024;         // bytes one phone may send at once…
const GROUP_REFILL = 8 * 1024 * 1024;         // …and per second after that (the app keeps itself to 3 MB a second)
const GROUP_HOST_AWAY_MS = 10 * 60 * 1000;    // the host's phone gone this long: the group is over

/**
 * One group: the host's phone (id 0) and its guests (1, 2, 3…), star-shaped like the nearby groups.
 *   phone → relay, binary:  [how many][their ids…][body]     (a guest may only send to the host, id 0)
 *   relay → phone, binary:  [who it's from][body]
 *   relay → phone, text:    {t:"hello", id, guests?|host?}  {t:"in"|"out", id} (host)  {t:"host", on} (guests)  {t:"end"}
 *   host → relay, text:     {t:"kick", id}  {t:"end"}
 * Only the phone that opened the group can be its host again (its key): a guessed code can't take a group over.
 * Nothing that goes through is kept.
 */
export class GroupRoom {
  constructor(ctx) {
    this.ctx = ctx;
    this.buckets = new Map();
    this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('{"t":"ping"}', '{"t":"pong"}'));
  }

  /** Every open phone as [socket, who]. */
  phones() {
    const out = [];
    for (const ws of this.ctx.getWebSockets()) {
      const who = ws.deserializeAttachment();
      if (who && !who.gone) out.push([ws, who]);
    }
    return out;
  }

  text(ws, message) {
    try { ws.send(JSON.stringify(message)); } catch { /* it's going away */ }
  }

  async fetch(request) {
    const url = new URL(request.url);
    const key = await this.ctx.storage.get("key");
    const phones = this.phones();
    const hostOn = phones.some(([, who]) => who.id === 0);
    if (request.headers.get("Upgrade") !== "websocket") {
      // "Is there a group with this code?" (the code typed in SyncUp's search).
      return Response.json({ open: !!key, people: phones.length }, { headers: { "Cache-Control": "no-store" } });
    }
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    if (url.searchParams.get("role") === "host") {
      const mine = url.searchParams.get("key") || "";
      if (!/^[0-9a-f]{32}$/.test(mine)) return new Response("No key", { status: 400 });
      if (key && key !== mine) return new Response("Taken", { status: 409 });
      if (!key) await this.ctx.storage.put("key", mine);
      await this.ctx.storage.deleteAlarm();
      // Back after a drop: its old socket (if it still looks open) is replaced.
      for (const [ws, who] of phones) if (who.id === 0) this.leave(ws, who, 4000, "replaced");
      this.ctx.acceptWebSocket(server);
      server.serializeAttachment({ id: 0 });
      const guests = phones.filter(([, who]) => who.id !== 0);
      this.text(server, { t: "hello", id: 0, guests: guests.map(([, who]) => who.id) });
      for (const [ws] of guests) this.text(ws, { t: "host", on: true });
    } else {
      if (!key) return new Response("No such group", { status: 404 });
      const guests = phones.filter(([, who]) => who.id !== 0);
      // A little room over the limit: a phone coming back after a drop may still have its old place here.
      if (guests.length >= GROUP_PHONES + 2) return new Response("Full", { status: 403 });
      const used = new Set(guests.map(([, who]) => who.id));
      let id = ((await this.ctx.storage.get("last")) || 0) % 250 + 1;
      while (used.has(id)) id = id % 250 + 1;
      await this.ctx.storage.put("last", id);
      this.ctx.acceptWebSocket(server);
      server.serializeAttachment({ id });
      this.text(server, { t: "hello", id, host: hostOn });
      for (const [ws, who] of phones) if (who.id === 0) this.text(ws, { t: "in", id });
    }
    return new Response(null, { status: 101, webSocket: client });
  }

  async webSocketMessage(ws, raw) {
    const me = ws.deserializeAttachment();
    if (!me || me.gone) return;
    if (typeof raw === "string") return this.control(ws, me, raw);
    const size = raw.byteLength;
    const now = Date.now();
    const b = this.buckets.get(ws) || { left: GROUP_BURST, at: now };
    b.left = Math.min(GROUP_BURST, b.left + ((now - b.at) / 1000) * GROUP_REFILL) - size;
    b.at = now;
    this.buckets.set(ws, b);
    if (size > GROUP_FRAME || b.left < 0) return this.close(ws, 4008, "too much");
    const frame = new Uint8Array(raw);
    const n = frame[0];
    if (!n || size < 2 + n) return;
    const to = new Set(frame.subarray(1, 1 + n));
    // [n][ids][body] → [from][body]: the last id's place becomes "from", so nothing is copied for a single target.
    const start = n;
    frame[start] = me.id;
    const out = frame.subarray(start);
    for (const [other, who] of this.phones()) {
      if (other === ws || !to.has(who.id) || (me.id !== 0 && who.id !== 0)) continue;
      try { other.send(out); } catch { /* it's going away */ }
    }
  }

  async control(ws, me, raw) {
    if (me.id !== 0 || raw.length > 1000) return;
    let m;
    try { m = JSON.parse(raw); } catch { return; }
    if (m.t === "kick") {
      for (const [other, who] of this.phones()) if (who.id !== 0 && who.id === m.id) this.leave(other, who, 4003, "removed");
    } else if (m.t === "end") {
      await this.end();
    }
  }

  async end() {
    for (const [ws, who] of this.phones()) {
      if (who.id !== 0) this.text(ws, { t: "end" });
      this.leave(ws, who, 4010, "over");
    }
    await this.ctx.storage.deleteAlarm();
    await this.ctx.storage.deleteAll();
  }

  /** The host's phone has been gone too long. */
  async alarm() {
    if (!this.phones().some(([, who]) => who.id === 0)) await this.end();
  }

  /** Close a phone's socket without telling the others (they already know, or it's being replaced). */
  leave(ws, who, code, reason) {
    try { ws.serializeAttachment({ ...who, gone: true }); } catch { /* closed already */ }
    this.close(ws, code, reason);
  }

  close(ws, code, reason) {
    try { ws.close(code, reason); } catch { /* closed already */ }
  }

  async webSocketClose(ws, code, reason) {
    const me = ws.deserializeAttachment();
    this.buckets.delete(ws);
    this.close(ws, code === 1005 || code === 1006 ? 1000 : code, reason);
    if (!me || me.gone) return;
    ws.serializeAttachment({ ...me, gone: true });
    if (me.id === 0) {
      for (const [other] of this.phones()) this.text(other, { t: "host", on: false });
      if (await this.ctx.storage.get("key")) await this.ctx.storage.setAlarm(Date.now() + GROUP_HOST_AWAY_MS);
    } else {
      for (const [other, who] of this.phones()) if (who.id === 0) this.text(other, { t: "out", id: me.id });
    }
  }

  async webSocketError(ws) {
    await this.webSocketClose(ws, 1011, "error");
  }
}
