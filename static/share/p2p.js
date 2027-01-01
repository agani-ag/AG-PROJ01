/* Files straight between two devices, of any size (user, 1 Jan 2027): this page and another browser, or the SyncUp app
 * (its side is p2p/P2p.kt — the messages are the same, change both together). Nothing is uploaded or kept anywhere.
 *
 * Meeting, in the relay room "room:p2p-<CODE>" (pieces, rtc/rtc.js). One side made the code (the host) and allows the
 * other; the other connects:
 *   hi   {name, dev, gen, sdp}      who I am and my offer, again and again until answered; a higher gen = connect anew
 *   ans  {to, name, dev, gen, sdp}  the host's answer. Both screens now show the same 4-digit number
 *   yes | no | busy {to}            the host allowed it, didn't, or already has somebody
 *   ice  {to, gen, list}            ways to reach me; the host's only after "yes"
 *   again {to}                      the host lost the connection: connect anew
 *   bye  {to}
 * A connection that breaks is always made anew, with the same certificate (so the host knows it's the same device);
 * the files carry on from the parts that are missing.
 *
 * Then, over the connection: "ctl" (JSON, in order) and LANES more connections, one channel each, for the files:
 *   files {add: [{id, name, size, type}]} · gone {id}      what I offer
 *   want {id, from, len} · stop {id}                       the other side asks for it piece by piece, in its own order
 *   got {id, n} · done {id} · err {id, why}                how far it is
 *   lane {k, g, offer | answer | ice}                      making the extra connections
 * A file frame: 4 bytes file id, 8 bytes where it goes (big endian), then up to CHUNK bytes.
 */
window.SyncP2P = (function () {
  "use strict";
  const CHUNK = 60 * 1024, HEAD = 12, WANT = 2 * 1024 * 1024, WINDOW = 16 * 1024 * 1024, READ = CHUNK * 64;
  const LANES = 3, HIGH = 1024 * 1024, LOW = 256 * 1024, AT_ONCE = 3, UNWRITTEN = 48 * 1024 * 1024, AHEAD = 64 * 1024 * 1024;
  const RELAY_MAX = 50 * 1024 * 1024;         // through the relay only this much in one connection (or what /ice says)
  const TRY_MS = 15 * 60 * 1000;              // a lost connection is looked for this long
  const FIRST_MS = 60 * 1000;                 // the first one
  const ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

  function newCode() {
    const a = crypto.getRandomValues(new Uint32Array(6));
    return Array.from(a, (x) => ALPHABET[x % ALPHABET.length]).join("");
  }
  const clean = (t) => String(t || "").toUpperCase().replace(/[^A-Z0-9]/g, "");

  // A certificate of its own for every meeting. The first one takes the browser most of a second: made ahead.
  const newCert = () => RTCPeerConnection.generateCertificate({ name: "ECDSA", namedCurve: "P-256" });
  let ahead = null;
  function prepare() { if (!ahead && window.RTCPeerConnection) { ahead = newCert(); ahead.catch(() => { ahead = null; }); } }
  function takeCert() { const c = ahead || newCert(); ahead = null; setTimeout(prepare, 3000); return c; }

  /** Both certificates' fingerprints → the number both screens show. */
  async function number(a, b) {
    const f = (s) => ((/a=fingerprint:(\S+ \S+)/.exec(s) || [])[1] || "").toUpperCase();
    const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode([f(a), f(b)].sort().join("|"))));
    return String((d[0] * 16777216 + d[1] * 65536 + d[2] * 256 + d[3]) % 10000).padStart(4, "0");
  }
  const print = (sdp) => ((/a=fingerprint:(\S+ \S+)/.exec(sdp) || [])[1] || "").toUpperCase();

  // ------------------------------------------------------------------------------------------------ the relay
  /** One line to the relay, kept up by itself. [fetchTicket]() → {url, ticket}. */
  function line(fetchTicket) {
    let ws = null, last = null, wait = 1000, stopped = false, timer = 0;
    const rooms = new Map(), asking = new Map(), ups = [];
    function connect() {
      timer = 0;
      if (stopped) return;
      fetchTicket().then((t) => {
        if (stopped) return;
        last = t;
        ws = new WebSocket(t.url + "?ticket=" + encodeURIComponent(t.ticket));
        ws.onopen = () => { wait = 1000; rooms.forEach((f, r) => say({ t: "join", room: r })); ups.splice(0).forEach((f) => f()); rooms.forEach((f) => f.back && f.back()); };
        ws.onmessage = (e) => {
          let m; try { m = JSON.parse(e.data); } catch (x) { return; }
          if (m.t === "who" && asking.has(m.room)) { asking.get(m.room)(m.subs || []); asking.delete(m.room); }
          else if (m.t === "msg" && rooms.has(m.room)) rooms.get(m.room).on(m.data);
        };
        ws.onclose = () => { ws = null; again(); };
      }, () => again());
    }
    function again() { if (!stopped) { clearTimeout(timer); timer = setTimeout(connect, wait); wait = Math.min(wait * 2, 15000); } }
    const back = () => { if (timer && !stopped) { clearTimeout(timer); wait = 1000; connect(); } };   // the internet is back: now
    window.addEventListener("online", back);
    function say(o) { if (up()) { ws.send(JSON.stringify(o)); return true; } return false; }
    const up = () => !!(ws && ws.readyState === 1);
    setInterval(() => say({ t: "ping" }), 60000);
    connect();
    setTimeout(prepare, 300);
    return {
      up, ticket: () => last,
      ready: (ms) => new Promise((yes, no) => { if (up()) return yes(); ups.push(yes); setTimeout(() => no(new Error("No connection. Check the internet and try again.")), ms || 15000); }),
      fresh: () => fetchTicket().then((t) => (last = t)),
      join: (room, on, back) => { rooms.set(room, { on, back }); say({ t: "join", room }); },
      leave: (room) => { rooms.delete(room); say({ t: "leave", room }); },
      send: (room, data) => say({ t: "pub", room, data }),
      who: (room) => new Promise((yes, no) => { if (!say({ t: "who", room })) return no(new Error("off")); asking.set(room, yes); setTimeout(() => { if (asking.delete(room)) no(new Error("no answer")); }, 5000); }),
      stop: () => { stopped = true; clearTimeout(timer); window.removeEventListener("online", back); if (ws) ws.close(); },
    };
  }

  // ------------------------------------------------------------------------------------------------ one meeting
  /** [live]: line(); [host]: this side made [code]; [name]; [on]() after anything changed. */
  function session({ live, code, host, name, on, direct }) {
    const me = SyncRtc.id(12), room = "room:p2p-" + code, dev = "computer";
    const S = {
      relayMax: RELAY_MAX, paused: false,   // paused: the relay's part is used up, the rest waits for a direct way
      code, host, me,
      /** host: waiting → approve → connecting → on ⇄ lost · joining → asking → connecting → on ⇄ lost · then over */
      state: host ? "waiting" : "joining", why: "", peer: null, check: "", way: null,
      out: [], in: [], sendRate: 0, getRate: 0,
    };
    const sig = SyncRtc.pieces((d) => live.send(room, d), me);
    let them = null, theirPrint = "", allowed = false, cert = null, ice = null, iceAt = 0;
    let gen = 0, pc = null, ctl = null, ctlUp = false, mySdp = null, heldIce = [], myIce = [], said = 0, lostAt = 0, builtAt = 0, building = false;
    const lanes = new Map();   // k → {k, g, pc, ch, held, set}
    let laneGen = 0, over = false;
    const timers = [];
    const changed = () => { if (!S.quiet) on(S); };
    const every = (ms, f) => timers.push(setInterval(f, ms));

    function end(why, tell) {
      if (over) return;
      if (tell && them) sig.send({ t: "bye", to: them });
      over = true;
      S.state = "over"; S.why = why;
      timers.forEach(clearInterval);
      closeAll();
      S.in.forEach((f) => { if (f.state === "saving" || f.state === "waiting") { f.state = "stopped"; f.save && f.save.abort(); } });
      S.out.forEach((f) => { if (f.state === "sending") f.state = "stopped"; });
      setTimeout(() => live.leave(room), 300);
      awake(false);
      changed();
    }
    function closeAll() {
      ctlUp = false;
      lanes.forEach(closeLane); lanes.clear();
      if (ctl) { ctl.onclose = ctl.onopen = ctl.onmessage = null; ctl = null; }
      if (pc) { pc.onicecandidate = pc.onconnectionstatechange = null; pc.close(); pc = null; }
      wake();
    }

    async function servers() {
      if (ice && Date.now() - iceAt < 80 * 60000) return ice;
      if (ice) await live.fresh().catch(() => { });   // the relay login lasts two hours: a new one
      ice = await SyncRtc.ice(live.ticket()); iceAt = Date.now();
      if (ice.fileMax) S.relayMax = ice.fileMax;
      return ice;
    }
    async function make() {
      if (!cert) cert = await takeCert();
      const s = await servers();
      const p = new RTCPeerConnection({ iceServers: s.iceServers, certificates: [cert], bundlePolicy: "max-bundle", iceTransportPolicy: direct === false ? "relay" : "all" });
      return p;
    }

    /** A new main connection (the first one, or after a break). */
    async function build() {
      closeAll();
      heldIce = []; myIce = []; builtAt = Date.now();
      const p = pc = await make();
      const c = ctl = p.createDataChannel("ctl", { negotiated: true, id: 0 });
      c.onopen = () => { if (ctl === c) opened(); };
      c.onclose = () => { if (ctl === c) broken(); };
      c.onmessage = (e) => { if (ctl === c) heardCtl(JSON.parse(e.data)); };
      const out = SyncRtc.batch((list) => { if (pc === p && allowed) sig.send({ t: "ice", to: them, gen, list }); });
      p.onicecandidate = (e) => { if (!e.candidate || !e.candidate.candidate) return; myIce.push({ m: e.candidate.sdpMid, l: e.candidate.sdpMLineIndex, c: e.candidate.candidate }); if (allowed) out(e.candidate); };
      p.onconnectionstatechange = () => {
        if (pc !== p || over) return;
        if (p.connectionState === "failed") broken();
        else if (p.connectionState === "disconnected") setTimeout(() => { if (pc === p && p.connectionState === "disconnected") broken(); }, 4000);
      };
      return p;
    }
    /** The other side: connect anew. */
    async function connect() {
      if (over || building) return;
      building = true;
      try {
        gen += 1; mySdp = null;
        const p = await build();
        await p.setLocalDescription(await p.createOffer());
        mySdp = p.localDescription.sdp;
        hi();
      } finally { building = false; }
    }
    function hi() { said = Date.now(); sig.send({ t: "hi", name, dev, gen, sdp: mySdp }); }

    function broken() {
      if (over || S.state === "over") return;
      closeAll();
      if (!lostAt) lostAt = Date.now();
      if (S.state === "on") S.state = "lost";
      changed();
      if (host) sig.send({ t: "again", to: them }); else if (Date.now() - builtAt > 1500) connect(); // else the timer
    }
    every(1000, () => {
      if (S.state === "joining" && Date.now() - said > 2500 && mySdp) hi();
      if ((S.state === "lost" || S.state === "connecting") && lostAt) {
        if (Date.now() - lostAt > (S.ever ? TRY_MS : FIRST_MS)) return end(S.ever ? "The connection was lost." : "These two devices can't reach each other. Put both on the same Wi-Fi and try again.", true);
        if (host && S.state === "connecting" && Date.now() - said > 3000) { said = Date.now(); answerAgain(); }  // in case it got lost
        if (!ctlUp && Date.now() - builtAt > 8000) { if (host) { builtAt = Date.now(); sig.send({ t: "again", to: them }); } else connect(); }
      }
    });

    function opened() {
      ctlUp = true; lostAt = 0; S.state = "on"; S.ever = true;
      tell({ t: "hello", v: 1 });
      // What was offered before the connection (or the break): said again, the other side knows the ids.
      if (S.out.length) tell({ t: "files", add: S.out.filter((f) => f.state !== "gone").map(card) });
      if (!host) for (let k = 0; k < LANES; k++) addLane(k);
      look();
      changed();
    }
    function tell(o) { if (ctlUp && ctl && ctl.readyState === "open") { ctl.send(JSON.stringify(o)); return true; } return false; }

    async function heard(d) {
      const got = sig.take(d);
      if (!got || over) return;
      const o = got.o, from = got.from;
      if (o.to && o.to !== me) return;
      if (host && o.t === "hi") {
        if (them && from !== them) { sig.send({ t: "busy", to: from }); return; }
        if (o.gen === gen && them) { if (mySdp) { answerAgain(); } return; }
        if (o.gen < gen && them) return;
        if (them && theirPrint !== print(o.sdp)) return;   // not the device that was allowed
        them = from; gen = o.gen; mySdp = null;
        S.peer = { name: String(o.name || "Somebody").slice(0, 40), dev: o.dev === "phone" ? "phone" : "computer" };
        theirPrint = print(o.sdp);
        const p = await build();
        await p.setRemoteDescription({ type: "offer", sdp: o.sdp });
        await p.setLocalDescription(await p.createAnswer());
        if (pc !== p) return;
        mySdp = p.localDescription.sdp;
        S.check = await number(o.sdp, mySdp);
        if (!allowed && S.state === "waiting") S.state = "approve";
        answerAgain();
        changed();
      } else if (!host && o.t === "ans" && (!them || them === from) && o.gen === gen && pc && !pc.remoteDescription) {
        if (them && theirPrint !== print(o.sdp)) return;
        them = from; theirPrint = print(o.sdp);
        S.peer = { name: String(o.name || "Somebody").slice(0, 40), dev: o.dev === "phone" ? "phone" : "computer" };
        const p = pc;
        await p.setRemoteDescription({ type: "answer", sdp: o.sdp });
        S.check = await number(mySdp, o.sdp);
        if (S.state === "joining") S.state = "asking";
        allowed = true;                                     // my side: I chose to connect
        if (myIce.length) sig.send({ t: "ice", to: them, gen, list: myIce });
        flush();
        changed();
      } else if (from !== them) {
        if (!host && !them && o.to === me && o.t === "busy") end("Somebody else is already connected with that code.");
        return;
      } else if (o.t === "yes" && !host) { if (S.state === "asking") { S.state = "connecting"; lostAt = Date.now(); changed(); } }
      else if (o.t === "no") end("They didn't allow it.");
      else if (o.t === "bye") end(S.peer ? S.peer.name + " disconnected." : "Disconnected.");
      else if (o.t === "again" && !host) { if (Date.now() - builtAt > 3000) { ctlUp = false; if (S.state === "on") { S.state = "lost"; lostAt = Date.now(); changed(); } connect(); } }
      else if (o.t === "ice" && o.gen === gen) { heldIce.push(...(o.list || [])); flush(); }
    }
    function answerAgain() {
      sig.send({ t: "ans", to: them, name, dev, gen, sdp: mySdp });
      if (allowed) { sig.send({ t: "yes", to: them }); if (myIce.length) sig.send({ t: "ice", to: them, gen, list: myIce }); flush(); }
    }
    async function flush() {
      if (!pc || !pc.remoteDescription || !allowed) return;
      const l = heldIce; heldIce = [];
      for (const x of l) { try { await pc.addIceCandidate({ sdpMid: x.m, sdpMLineIndex: x.l, candidate: x.c }); } catch (e) { /* an older one */ } }
    }
    function allow(yes) {
      if (S.state !== "approve") return;
      if (!yes) {
        sig.send({ t: "no", to: them });
        closeAll(); them = null; theirPrint = ""; gen = 0; mySdp = null; S.peer = null; S.check = ""; S.state = "waiting";
        return changed();
      }
      allowed = true; S.state = "connecting"; lostAt = Date.now();
      answerAgain();
      changed();
    }

    // ---------------------------------------------------------------------------------------------- the lanes
    function closeLane(l) { l.dead = true; if (l.ch) l.ch.onopen = l.ch.onclose = l.ch.onmessage = null; l.pc.onicecandidate = l.pc.onconnectionstatechange = null; l.pc.close(); }
    async function lane(k, g) {
      const old = lanes.get(k);
      if (old) closeLane(old);
      const p = await make(), l = { k, g, pc: p, held: [], set: false, dead: false };
      if (!ctlUp) { p.close(); return null; }
      lanes.set(k, l);
      const ch = l.ch = p.createDataChannel("files", { negotiated: true, id: 0, ordered: false });
      ch.binaryType = "arraybuffer"; ch.bufferedAmountLowThreshold = LOW;
      ch.onopen = () => { if (!l.dead) { look(); wake(); reask(); } };
      ch.onmessage = (e) => frame(e.data);
      ch.onbufferedamountlow = wake;
      const gone = () => {
        if (l.dead) return;
        closeLane(l); if (lanes.get(k) === l) lanes.delete(k);
        if (host) tell({ t: "lane", k, g, gone: true });
        wake();
        setTimeout(reask, 1000);
        if (!host) setTimeout(() => { if (ctlUp && !lanes.has(k)) addLane(k); }, 1500);
      };
      ch.onclose = l.gone = gone;
      p.onconnectionstatechange = () => { if (p.connectionState === "failed") gone(); };
      const out = SyncRtc.batch((list) => tell({ t: "lane", k, g, ice: list }));
      p.onicecandidate = (e) => out(e.candidate);
      return l;
    }
    async function addLane(k) {
      const g = ++laneGen, l = await lane(k, g);
      if (!l) return;
      await l.pc.setLocalDescription(await l.pc.createOffer());
      tell({ t: "lane", k, g, offer: l.pc.localDescription.sdp });
    }
    async function heardLane(o) {
      if (o.offer && host) {
        const l = await lane(o.k, o.g);
        if (!l) return;
        await l.pc.setRemoteDescription({ type: "offer", sdp: o.offer });
        l.set = true;
        await l.pc.setLocalDescription(await l.pc.createAnswer());
        tell({ t: "lane", k: o.k, g: o.g, answer: l.pc.localDescription.sdp });
        return laneIce(l);
      }
      const l = lanes.get(o.k);
      if (!l || l.g !== o.g) { if (o.ice && host) early.push(o); return; }
      if (o.gone) return l.gone();
      if (o.answer && !l.set) { await l.pc.setRemoteDescription({ type: "answer", sdp: o.answer }); l.set = true; }
      if (o.ice) l.held.push(...o.ice);
      laneIce(l);
    }
    const early = [];   // ways that came while the lane was still being made
    async function laneIce(l) {
      if (!l.set || l.dead) return;
      for (let i = early.length - 1; i >= 0; i--) if (early[i].k === l.k && early[i].g === l.g) l.held.push(...early.splice(i, 1)[0].ice);
      const x = l.held; l.held = [];
      for (const c of x) { try { await l.pc.addIceCandidate({ sdpMid: c.m, sdpMLineIndex: c.l, candidate: c.c }); } catch (e) { /* */ } }
    }
    const openLanes = () => Array.from(lanes.values()).filter((l) => !l.dead && l.ch.readyState === "open");

    // ---------------------------------------------------------------------------------------------- what I send
    const card = (f) => ({ id: f.id, name: f.name, size: f.size, type: f.type });
    let nextId = 1, jobs = [], pumping = false, waiting = [];
    function wake() { const w = waiting; waiting = []; w.forEach((f) => f()); }

    function offer(files) {
      const add = Array.from(files).map((file) => ({ id: nextId++, name: file.name, size: file.size, type: file.type || "", file, state: "offered", got: 0 }));
      S.out.push(...add);
      tell({ t: "files", add: add.map(card) });
      changed();
    }
    function remove(f) { f.state = "gone"; S.out = S.out.filter((x) => x !== f); jobs = jobs.filter((j) => j.f !== f || (j.dead = true, false)); tell({ t: "gone", id: f.id }); changed(); }

    async function pump() {
      if (pumping) return;
      pumping = true;
      try {
        while (jobs.length && !over) {
          const j = jobs[0], n = Math.min(j.end - j.from, READ);
          let data;
          try { data = new Uint8Array(await j.f.file.slice(j.from, j.from + n).arrayBuffer()); if (data.length !== n) throw new Error("short"); }
          catch (e) { jobs = jobs.filter((x) => x.f !== j.f); j.f.state = "failed"; j.f.why = "It can't be read any more."; tell({ t: "err", id: j.f.id, why: "The file can't be read there any more." }); changed(); continue; }
          for (let o = 0; o < n && !j.dead && !over; o += CHUNK) {
            let l;
            while (!(l = openLanes().filter((x) => x.ch.bufferedAmount < HIGH).sort((a, b) => a.ch.bufferedAmount - b.ch.bufferedAmount)[0]) && !j.dead && !over)
              await new Promise((go) => { waiting.push(go); });
            if (!l || j.dead) break;
            const part = data.subarray(o, Math.min(n, o + CHUNK)), at = j.from + o, buf = new Uint8Array(HEAD + part.length), v = new DataView(buf.buffer);
            v.setUint32(0, j.f.id); v.setUint32(4, Math.floor(at / 4294967296)); v.setUint32(8, at % 4294967296);
            buf.set(part, HEAD);
            try { l.ch.send(buf); } catch (e) { o -= CHUNK; await new Promise((go) => setTimeout(go, 20)); }
          }
          if (j.dead) continue;
          j.from += n;
          if (j.from >= j.end) jobs.shift();
        }
      } finally { pumping = false; }
    }

    // ---------------------------------------------------------------------------------------------- what I get
    let asked = 0, unwritten = 0, lastIn = 0, relayed = 0;   // relayed: bytes that came through the relay
    /** How much may still come, the way it's connected now. */
    const mayCome = () => (S.way && S.way.relay ? Math.max(0, S.relayMax - relayed) : Infinity);
    /** [f] goes to [save] ({write(at, bytes), close(), abort()}). */
    function take(f, save) {
      if (f.state === "saving" || f.state === "done") return;
      Object.assign(f, { save, state: "waiting", got: 0, saved: 0, next: 0, wants: new Map(), why: "" });
      ask();
      changed();
    }
    function ask() {
      if (!ctlUp || !openLanes().length || over) return;
      let active = S.in.filter((f) => f.state === "saving").length;
      for (const f of S.in) {
        if (f.state === "waiting" && active < AT_ONCE && asked < WINDOW) { f.state = "saving"; active++; awake(true); if (f.size === 0) finish(f); }
        if (f.state !== "saving") continue;
        if (f.next < f.size && asked >= mayCome()) { S.paused = mayCome() <= 0; continue; }   // (the last pieces asked for still come)
        // A place that takes the file only in turn (an ordinary download): not too far ahead of it.
        const edge = f.save.at ? f.save.at() + AHEAD : Infinity;
        while (f.next < f.size && f.next < edge && asked < Math.min(WINDOW, mayCome()) && unwritten < UNWRITTEN) {
          const len = Math.min(WANT, f.size - f.next);
          f.wants.set(f.next, { from: f.next, len, buf: null, seen: new Uint8Array(Math.ceil(len / CHUNK)), n: 0 });
          tell({ t: "want", id: f.id, from: f.next, len });
          asked += len; f.next += len;
        }
      }
      if (!lastIn) lastIn = Date.now();
    }
    /** The connection (or a lane) was lost, or nothing comes: ask again for just the missing parts. */
    function reask() {
      if (!ctlUp || !openLanes().length || over) return;
      lastIn = Date.now();
      for (const f of S.in) {
        if (f.state !== "saving" || !f.wants.size) continue;
        tell({ t: "stop", id: f.id });
        f.wants.forEach((w) => {
          for (let k = 0; k < w.seen.length; k++) {
            if (w.seen[k]) continue;
            let e = k; while (e + 1 < w.seen.length && !w.seen[e + 1]) e++;
            tell({ t: "want", id: f.id, from: w.from + k * CHUNK, len: Math.min(w.len, (e + 1) * CHUNK) - k * CHUNK });
            k = e;
          }
        });
      }
      ask();
    }
    function frame(data) {
      const v = new DataView(data), f = S.in.find((x) => x.id === v.getUint32(0));
      lastIn = Date.now();
      if (!f || f.state !== "saving") return;
      const at = v.getUint32(4) * 4294967296 + v.getUint32(8), base = Math.floor(at / WANT) * WANT, w = f.wants.get(base), n = data.byteLength - HEAD;
      if (!w) return;
      const k = (at - base) / CHUNK;
      if (k % 1 || n !== Math.min(CHUNK, w.len - (at - base)) || w.seen[k]) return;   // not one of the pieces I asked for
      w.seen[k] = 1;
      if (!w.buf) w.buf = new Uint8Array(w.len);
      w.buf.set(new Uint8Array(data, HEAD), at - base);
      w.n += n; f.got += n; bytesIn += n;
      if (S.way && S.way.relay) relayed += n;
      if (w.n < w.len) return;
      f.wants.delete(base); asked -= w.len; unwritten += w.len;
      f.chain = (f.chain || Promise.resolve()).then(() => (f.state === "saving" ? f.save.write(w.from, w.buf) : null)).then(() => {
        unwritten -= w.len; f.saved += w.len;
        if (f.state === "saving" && f.saved >= f.size) finish(f);
        ask();
      }, (e) => { unwritten -= w.len; fail(f, /quota|space/i.test((e && (e.name + e.message)) || "") ? "There isn't enough space on this computer." : "It couldn't be saved here."); });
      ask();
    }
    async function finish(f) {
      try { await f.save.close(); } catch (e) { return fail(f, "It couldn't be saved here."); }
      if (f.state !== "saving") return;
      f.state = "done"; f.got = f.size;
      tell({ t: "done", id: f.id });
      ask(); idle(); changed();
    }
    function drop(f) { if (f.wants) f.wants.forEach((w) => { asked -= w.len; }); if (f.wants) f.wants.clear(); if (f.save) Promise.resolve(f.chain).then(() => f.save.abort(), () => f.save.abort()); }
    function fail(f, why) {
      if (f.state !== "saving" && f.state !== "waiting") return;
      tell({ t: "stop", id: f.id }); tell({ t: "err", id: f.id, why: "It couldn't be saved there." });
      f.state = "failed"; f.why = why; drop(f); ask(); idle(); changed();
    }
    function stop(f) { if (f.state !== "saving" && f.state !== "waiting") return; tell({ t: "stop", id: f.id, off: true }); f.state = "stopped"; drop(f); ask(); idle(); changed(); }

    function heardCtl(o) {
      if (o.t === "lane") return heardLane(o).catch((e) => console.warn("lane", e));
      if (o.t === "files") {
        for (const a of o.add || []) {
          if (S.in.some((f) => f.id === a.id) || !(a.size >= 0)) continue;
          S.in.push({ id: a.id, name: String(a.name || "file").slice(0, 200), size: a.size, type: String(a.type || ""), state: "offered", got: 0 });
        }
      } else if (o.t === "gone") { const f = S.in.find((x) => x.id === o.id); if (f && f.state !== "done") { const was = f.state === "saving" || f.state === "waiting"; if (was) drop(f); S.in = S.in.filter((x) => x !== f); ask(); idle(); } }
      else if (o.t === "want") {
        const f = S.out.find((x) => x.id === o.id);
        if (!f || f.state === "gone" || !(o.from >= 0) || !(o.len > 0) || o.from + o.len > f.size) return;
        f.state = "sending"; awake(true);
        jobs.push({ f, from: o.from, end: o.from + o.len });
        pump();
      } else if (o.t === "stop") {
        jobs = jobs.filter((j) => j.f.id !== o.id || (j.dead = true, false)); wake();
        const f = S.out.find((x) => x.id === o.id);
        if (f && o.off) { f.state = "stopped"; idle(); }
      } else if (o.t === "got") { const f = S.out.find((x) => x.id === o.id); if (f) { bytesOut += Math.max(0, o.n - f.got); f.got = o.n; } }
      else if (o.t === "done") { const f = S.out.find((x) => x.id === o.id); if (f) { bytesOut += Math.max(0, f.size - f.got); f.got = f.size; f.state = "done"; idle(); } }
      else if (o.t === "err") {
        const mine = S.out.find((x) => x.id === o.id && x.state === "sending"), theirs = S.in.find((x) => x.id === o.id && (x.state === "saving" || x.state === "waiting"));
        if (theirs) { theirs.state = "failed"; theirs.why = String(o.why || "").slice(0, 120); drop(theirs); } else if (mine) { mine.state = "failed"; mine.why = String(o.why || "").slice(0, 120); }
        idle();
      }
      changed();
    }

    // ---------------------------------------------------------------------------------------------- how it goes
    let bytesIn = 0, bytesOut = 0;
    const marks = [];
    every(500, () => {
      const now = Date.now();
      S.in.forEach((f) => { if (f.state === "saving" && f.told !== f.got) { f.told = f.got; tell({ t: "got", id: f.id, n: f.got }); } });
      marks.push([now, bytesIn, bytesOut]); while (marks.length > 7) marks.shift();
      const a = marks[0], s = Math.max(0.5, (now - a[0]) / 1000), g = (bytesIn - a[1]) / s, o = (bytesOut - a[2]) / s;
      if (S.in.some((f) => f.state === "saving") && asked > 0 && lastIn && now - lastIn > 8000) reask();
      if (g || o || S.getRate || S.sendRate) { S.getRate = g; S.sendRate = o; changed(); }
    });
    async function look() {
      const p = pc;
      if (!p || !ctlUp) return;
      const w = await SyncRtc.way(p).catch(() => null);
      if (!w || pc !== p) return;
      const near = w.local === "host" && (w.remote === "host" || w.remote === "prflx") || w.local === "prflx" && w.remote === "host";
      const way = { relay: w.relay, near, rtt: w.rtt };
      if (!S.way || S.way.relay !== way.relay || S.way.near !== way.near) { S.way = way; if (!way.relay && S.paused) { S.paused = false; ask(); } changed(); }
    }
    every(3000, look);

    // The computer shouldn't go to sleep in the middle.
    let lock = null, want = false;
    function awake(yes) {
      want = yes;
      if (yes && !lock && navigator.wakeLock && !document.hidden) navigator.wakeLock.request("screen").then((l) => { lock = l; l.onrelease = () => { lock = null; }; if (!want) l.release(); }, () => { });
      if (!yes && lock) lock.release();
    }
    const busy = () => S.in.some((f) => f.state === "saving" || f.state === "waiting") || S.out.some((f) => f.state === "sending");
    function idle() { if (!busy()) awake(false); }
    const seen = () => { if (!document.hidden && want) awake(true); };
    document.addEventListener("visibilitychange", seen);

    let turn = Promise.resolve();
    live.join(room, (d) => { turn = turn.then(() => heard(d)).catch((e) => console.warn("p2p", e)); }, () => { if (!host && S.state === "joining" && mySdp) hi(); });
    if (!host) connect().catch(() => end("This browser can't do this. Try Chrome or Edge."));

    return Object.assign(S, {
      offer, remove, take, stop, allow, busy, mayCome,
      leave: () => end("Disconnected.", true),
      /** Before the page goes: the last word. */
      bye: () => { if (them && !over) sig.send({ t: "bye", to: them }); },
      _: { lanes, drop: () => { lanes.forEach((l) => l.pc.close()); if (pc) { pc.close(); broken(); } } },   // (for tests)
    });
  }

  return { line, session, newCode, clean, CHUNK };
})();
