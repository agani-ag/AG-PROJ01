/* Talk calls in the browser (mobileapi/talk_calls.py; user, 1 Jan 2027): voice and video with one person, ringing in
 * any open Talk page. The server rings and keeps the log; sound and picture go between the two devices (WebRTC),
 * through the call relay unless the two are connected in People. The app's side is calls/CallManager.kt: the messages
 * in the room are the same.
 *
 *   ready            the person who answered is in the room (again and again until an offer comes)
 *   offer / answer   {sdp, gen}: gen goes up with each new offer, an answer to an older one is ignored
 *   ice              {gen, list: [{m, l, c}]}
 *   state            {cam, mic}: what this side sends, for the other side's screen
 *   again            the person who answered lost the connection: the caller makes a new offer
 *   bye              hung up (the server says so too)
 */
window.TalkCalls = function (host) {
  "use strict";
  const h = host.h, svg = host.svg;
  const ICON = {
    call: "M6.62 10.79a15.05 15.05 0 0 0 6.59 6.59l2.2-2.2a1 1 0 0 1 1.02-.24c1.12.37 2.33.57 3.57.57a1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1.02z",
    hangup: "M12 9c-1.6 0-3.15.25-4.6.72v3.1c0 .39-.23.74-.56.9-.98.49-1.87 1.12-2.66 1.85-.18.18-.43.28-.7.28-.28 0-.53-.11-.71-.29L.29 13.08a.96.96 0 0 1-.29-.7c0-.28.11-.53.29-.71C3.34 8.78 7.46 7 12 7s8.66 1.78 11.71 4.67c.18.18.29.43.29.71 0 .28-.11.53-.29.71l-2.48 2.48c-.18.18-.43.29-.71.29-.27 0-.52-.11-.7-.28a11.3 11.3 0 0 0-2.67-1.85.99.99 0 0 1-.56-.9v-3.1C15.15 9.25 13.6 9 12 9z",
    video: "M17 10.5V7a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3.5l4 4v-11z",
    videoOff: "M21 6.5l-4 4V7a1 1 0 0 0-1-1H9.82L21 17.18zM3.27 2 2 3.27 4.73 6H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h12c.21 0 .39-.08.54-.18L19.73 21 21 19.73z",
    mic: "M12 14a3 3 0 0 0 2.99-3L15 5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5.3-3c0 3-2.54 5.1-5.3 5.1S6.7 14 6.7 11H5c0 3.41 2.72 6.23 6 6.72V21h2v-3.28c3.28-.48 6-3.3 6-6.72z",
    micOff: "M19 11h-1.7c0 .74-.16 1.43-.43 2.05l1.23 1.23c.56-.98.9-2.09.9-3.28zm-4.02.17c0-.06.02-.11.02-.17V5a3 3 0 0 0-6 0v.18l5.98 5.99zM4.27 3 3 4.27l6.01 6.01V11a3 3 0 0 0 3.66 2.92l1.66 1.66c-.71.33-1.5.52-2.33.52-2.76 0-5.3-2.1-5.3-5.1H5c0 3.41 2.72 6.23 6 6.72V21h2v-3.28c.91-.13 1.77-.45 2.54-.9L19.73 21 21 19.73z",
    small: "M7.41 8.59 12 13.17l4.59-4.58L18 10l-6 6-6-6z",
  };
  const OVER = ["declined", "missed", "cancelled", "ended", "busy"];
  const LOST_MS = 40000;
  let cur = null;     // the call on screen
  let ringer = null;

  // ------------------------------------------------------------------------------------------------ one call
  function open(call, video) {
    const c = {
      id: call.id, call, video, me: SyncRtc.id(12), pc: null, gen: 0, answered: call.state === "answered", up: false,
      local: null, cam: null, mic: null, camOn: false, micOn: true, far: new MediaStream(), farCam: false, farMic: true,
      held: [], offer: null, answer: null, heldGen: 0, timers: [], over: false, small: false, startedAt: 0, lostAt: 0, relayed: null, weak: false,
    };
    cur = c;
    return c;
  }
  const every = (c, ms, f) => c.timers.push(setInterval(f, ms));

  async function media(c, video) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("This browser can't make calls.");
    const audio = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
    const cam = { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 }, facingMode: "user" };
    let s;
    try {
      s = await navigator.mediaDevices.getUserMedia({ audio, video: video ? cam : false });
    } catch (e) {
      if (!video) throw micWords(e);
      try { s = await navigator.mediaDevices.getUserMedia({ audio }); } catch (e2) { throw micWords(e2); }
      host.toast("No camera: the call is voice only for now.");
    }
    if (c.over) { s.getTracks().forEach((t) => t.stop()); return; }
    c.mic = s.getAudioTracks()[0] || null;
    c.cam = s.getVideoTracks()[0] || null;
    c.camOn = !!c.cam;
  }
  function micWords(e) {
    if (e && (e.name === "NotAllowedError" || e.name === "SecurityError")) return new Error("Allow the microphone for this page (the icon in the address bar), then try again.");
    if (e && e.name === "NotFoundError") return new Error("No microphone was found on this computer.");
    return new Error("The microphone is being used by another app, or can't be opened.");
  }

  function join(c) {
    c.sig = SyncRtc.pieces((d) => host.relay().send(c.call.room, d), c.me);
    host.relay().join(c.call.room, (m) => {
      const got = c.sig.take(m.data);
      if (got && cur === c && !c.over) heard(c, got.o).catch((e) => console.warn("call", e));
    }, () => { if (c.answered && !c.over && !c.up) c.call.mine ? offer(c, true) : c.sig.send({ t: "again" }); });
  }

  async function connect(c) {
    const ice = await c.ice;
    if (c.over || c.pc) return;
    c.kbps = ice.videoKbps || 500;
    const pc = c.pc = new RTCPeerConnection({ iceServers: ice.iceServers, iceTransportPolicy: c.call.direct ? "all" : "relay", bundlePolicy: "max-bundle" });
    const out = SyncRtc.batch((list) => c.sig.send({ t: "ice", gen: c.gen, list }));
    c.mineIce = [];
    pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) { c.mineIce.push({ m: e.candidate.sdpMid, l: e.candidate.sdpMLineIndex, c: e.candidate.candidate }); out(e.candidate); } };
    pc.ontrack = (e) => { c.far.addTrack(e.track); draw(c); };
    pc.onconnectionstatechange = () => {
      if (c.over) return;
      const s = pc.connectionState;
      if (s === "connected") { c.up = true; c.lostAt = 0; if (!c.startedAt) c.startedAt = Date.now(); tellState(c); draw(c); check(c); }
      else if (s === "disconnected" || s === "failed") {
        c.up = false;
        if (!c.lostAt) c.lostAt = Date.now();
        draw(c);
        if (s === "failed") again(c); else setTimeout(() => { if (!c.up && cur === c) again(c); }, 3000);
      }
    };
    if (c.call.mine) {
      pc.addTransceiver(c.mic || "audio", { direction: "sendrecv" });
      pc.addTransceiver(c.cam || "video", { direction: "sendrecv" });
      limit(c);
    }
  }
  function sender(c, kind) {
    const t = c.pc && c.pc.getTransceivers().find((x) => x.receiver.track && x.receiver.track.kind === kind);
    return t ? t.sender : null;
  }
  function limit(c) {
    const s = sender(c, "video");
    if (!s || !s.getParameters) return;
    const p = s.getParameters();
    if (!p.encodings || !p.encodings.length) return;
    // Through the relay the picture is lighter: its free traffic is small (the relay says how much).
    p.encodings[0].maxBitrate = c.relayed || (c.relayed === null && !c.call.direct) ? c.kbps * 1000 : 1500000;
    s.setParameters(p).catch(() => { });
  }

  async function offer(c, restart) {
    if (!c.pc || c.making) return;
    c.making = true;
    try {
      c.gen += 1; c.mineIce = []; c.gotAnswer = false; c.held = [];
      const o = await c.pc.createOffer(restart ? { iceRestart: true } : {});
      await c.pc.setLocalDescription(o);
      c.offer = { t: "offer", gen: c.gen, sdp: c.pc.localDescription.sdp };
      c.offerAt = Date.now();
      c.sig.send(c.offer);
    } finally { c.making = false; }
  }
  function again(c) {
    if (c.over || c.up) return;
    if (c.call.mine) offer(c, true); else c.sig.send({ t: "again" });
  }

  async function heard(c, o) {
    if (o.t === "bye") return finish(c, "ended");
    if (o.t === "state") { c.farCam = !!o.cam; c.farMic = o.mic !== false; draw(c); return; }
    if (c.call.mine) {
      if (o.t === "ready" || o.t === "again") {
        if (!c.answered) return;
        await connect(c);
        // Lost on the way, or they came back: the same offer again, or a fresh one.
        if (!c.offer) await offer(c, false);
        else if (o.t === "again" || c.gotAnswer) { if (!c.up && Date.now() - c.offerAt > 2000) await offer(c, true); }
        else { c.sig.send(c.offer); if (c.mineIce.length) c.sig.send({ t: "ice", gen: c.gen, list: c.mineIce }); }
      } else if (o.t === "answer" && o.gen === c.gen && !c.gotAnswer && c.pc) {
        c.gotAnswer = true;
        await c.pc.setRemoteDescription({ type: "answer", sdp: o.sdp });
        await flush(c);
      }
    } else if (o.t === "offer" && c.answered) {
      if (o.gen === c.gen && c.answer) { c.sig.send(c.answer); if (c.mineIce.length) c.sig.send({ t: "ice", gen: c.gen, list: c.mineIce }); return; }
      if (o.gen <= c.gen) return;
      c.gen = o.gen; c.answer = null;
      await connect(c);
      c.mineIce = [];
      await c.pc.setRemoteDescription({ type: "offer", sdp: o.sdp });
      c.pc.getTransceivers().forEach((t) => {
        t.direction = "sendrecv";
        const k = t.receiver.track.kind;
        if (!t.sender.track) t.sender.replaceTrack(k === "audio" ? c.mic : c.cam);
      });
      await c.pc.setLocalDescription(await c.pc.createAnswer());
      limit(c);
      c.answer = { t: "answer", gen: c.gen, sdp: c.pc.localDescription.sdp };
      c.sig.send(c.answer);
      await flush(c);
    }
    if (o.t === "ice") {
      if (o.gen < c.gen) return;
      (o.list || []).forEach((x) => c.held.push(x));
      c.heldGen = o.gen;
      await flush(c);
    }
  }
  async function flush(c) {
    if (!c.pc || !c.pc.remoteDescription || (c.call.mine && !c.gotAnswer) || c.heldGen > c.gen) return;
    const l = c.held; c.held = [];
    for (const x of l) { try { await c.pc.addIceCandidate({ sdpMid: x.m, sdpMLineIndex: x.l, candidate: x.c }); } catch (e) { /* from an older try */ } }
  }
  function tellState(c) { if (c.sig) c.sig.send({ t: "state", cam: c.camOn, mic: c.micOn }); }

  async function check(c) {
    if (c.over || !c.up || !c.pc) return;
    const w = await SyncRtc.way(c.pc).catch(() => null);
    if (!w || c.over) return;
    let lost = 0, got = 0;
    w.all.forEach((s) => { if (s.type === "inbound-rtp" && s.kind === "audio") { lost = s.packetsLost || 0; got = s.packetsReceived || 0; } });
    const dl = lost - (c.lost0 || 0), dg = got - (c.got0 || 0);
    c.lost0 = lost; c.got0 = got;
    const weak = w.rtt > 700 || (dl + dg > 30 && dl / (dl + dg) > 0.1);
    if (w.relay !== c.relayed || weak !== c.weak) { const way = w.relay !== c.relayed; c.relayed = w.relay; c.weak = weak; if (way) limit(c); draw(c); }
  }

  // ------------------------------------------------------------------------------------------------ making one
  async function start(chat, peer, video) {
    if (cur) { if (!cur.over) { cur.small = false; draw(cur); } return; }
    if (!host.relay().up()) return host.toast("Not connected yet. Try again in a moment.");
    const c = open({ id: "", chat, peer, mine: true, state: "ringing", video, direct: false, room: "" }, video);
    c.note = "Starting…";
    draw(c);
    try {
      c.ice = SyncRtc.ice(host.relay().ticket());
      await media(c, video);
      const relay = !!(await c.ice).relay;
      if (c.over) return;
      const d = await host.call("POST", "pesu/chats/" + chat + "/call", { video, client: c.me, relay });
      if (c.over) { act(d.call.id, "cancel", c.me); return; }
      c.call = d.call; c.id = d.call.id; c.note = "";
      if (!d.call.mine) { c.answered = true; answering(c); return; }   // they were ringing me at that moment
      if (OVER.includes(d.call.state)) return finish(c, d.call.state);
      join(c);
      tone(c, "back");
      c.timers.push(setTimeout(() => { if (!c.answered && !c.over) { act(c.id, "missed", c.me); finish(c, "missed"); } }, d.call.ring_ms));
      watch(c);
      draw(c);
    } catch (e) { finish(c, null, e.message); }
  }
  function act(id, what, client) { return host.call("POST", "pesu/calls/" + id + "/" + what, { client }); }

  /** Both sides, once the call is on: still there? connected? */
  function watch(c) {
    every(c, 1000, () => {
      tick(c);
      if (c.answered && !c.up) {
        if (!c.lostAt) c.lostAt = Date.now();
        const lost = Date.now() - c.lostAt;
        if (lost > LOST_MS) { hangUp(c, "lost"); return; }
        if (c.call.mine && c.offer && !c.gotAnswer && Date.now() - c.offerAt > 4000) { c.offerAt = Date.now(); c.sig.send(c.offer); if (c.mineIce.length) c.sig.send({ t: "ice", gen: c.gen, list: c.mineIce }); }
        else if (c.offer && Date.now() - c.offerAt > 8000) again(c);
      }
    });
    every(c, 3000, () => check(c));
    // The news comes live; asked as well while it rings, in case one got lost.
    every(c, 5000, () => { if (!c.answered && !c.taking) host.call("GET", "pesu/calls/" + c.id).then((d) => { if (cur === c && !c.answered) onCall(d.call); }, () => { }); });
    every(c, 60000, () => { if (c.answered) act(c.id, "beat", c.me).then((d) => { if (OVER.includes(d.call.state)) finish(c, d.call.state); }, () => { }); });
  }

  // ------------------------------------------------------------------------------------------------ taking one
  function incoming(call) {
    if (cur && !cur.over) return;
    const c = open(call, call.video);
    tone(c, "ring");
    c.timers.push(setTimeout(() => { if (!c.answered && !c.taking) finish(c, "missed"); }, Math.max(1000, call.ring_ms - call.age_ms)));
    every(c, 5000, () => { if (!c.answered && !c.taking) host.call("GET", "pesu/calls/" + c.id).then((d) => { if (cur === c && !c.answered && !c.taking) onCall(d.call); }, () => { }); });
    try {
      if (document.hidden && window.Notification && Notification.permission === "granted") {
        c.notice = new Notification(call.locked ? "Talk" : host.label(call.peer), { body: call.video ? "Incoming video call" : "Incoming voice call", tag: "talk-call", requireInteraction: true, icon: host.icon() });
        c.notice.onclick = () => { window.focus(); c.notice.close(); };
      }
    } catch (e) { /* service-worker-only browsers */ }
    draw(c);
  }
  async function answer(c, video) {
    if (c.answered || c.taking) return;
    c.taking = true; c.video = video; c.note = "Connecting…";
    tone(c, null);
    draw(c);
    try {
      c.ice = SyncRtc.ice(host.relay().ticket());
      await media(c, video);
      if (c.over) return;
      const d = await act(c.id, "answer", c.me);
      c.call = d.call; c.answered = true; c.note = "";
      answering(c);
    } catch (e) { finish(c, null, e.message); act(c.id, "decline", c.me).catch(() => { }); }
  }
  function answering(c) {
    join(c);
    watch(c);
    const ready = () => { if (!c.over && !c.gen) c.sig.send({ t: "ready" }); };
    ready();
    every(c, 1500, ready);
    draw(c);
  }

  // ------------------------------------------------------------------------------------------------ the server's news
  function onCall(call) {
    const c = cur;
    if (!c || c.over || c.id !== call.id) {
      if (call.state === "ringing" && !call.mine && !(c && !c.over)) incoming(call);
      return;
    }
    const mineNow = call.mine ? call.caller_client === c.me : call.callee_client === c.me;
    if (call.state === "answered") {
      if (call.mine && mineNow) {
        if (!c.answered) { c.answered = true; c.lostAt = Date.now(); tone(c, null); c.call = call; connect(c).then(() => draw(c)); }
      } else if (!call.mine && !mineNow && !c.taking) finish(c, null, "Answered on another device.");
      return;
    }
    if (OVER.includes(call.state)) finish(c, call.state);
  }
  /** Talk just opened, or its live connection came back: is somebody ringing? */
  function checkNow() {
    if (cur && !cur.over) return;
    host.call("GET", "pesu/calls/now").then((d) => { if (d.call) onCall(d.call); }).catch(() => { });
  }

  // ------------------------------------------------------------------------------------------------ the end
  function hangUp(c, why) {
    if (c.over) return;
    if (c.sig && c.answered) c.sig.send({ t: "bye" });
    if (c.id) act(c.id, !c.answered ? (c.call.mine ? "cancel" : "decline") : "end", c.me).catch(() => { });
    finish(c, why || (c.answered ? "ended" : c.call.mine ? "cancelled" : "declined"));
  }
  function finish(c, state, words) {
    if (c.over) return;
    c.over = true;
    tone(c, null);
    if (c.notice) c.notice.close();
    c.timers.forEach((t) => { clearInterval(t); clearTimeout(t); });
    if (c.call.room) host.relay().leave(c.call.room);
    if (c.pc) c.pc.close();
    [c.mic, c.cam].forEach((t) => t && t.stop());
    c.end = words || { declined: c.call.mine ? "Declined" : "Call declined", missed: c.call.mine ? "No answer" : "Missed call", busy: "On another call", lost: "The connection was lost" }[state]
      || (c.startedAt ? "Call ended · " + host.clock((Date.now() - c.startedAt) / 1000) : "Call ended");
    c.small = false;
    draw(c);
    const quick = !c.call.mine && !c.startedAt && !words;
    setTimeout(() => { if (cur === c) { cur = null; if (box) { box.remove(); box = null; } } }, quick ? 400 : words ? 3500 : 1600);
  }
  window.addEventListener("pagehide", () => { if (cur && !cur.over && cur.id) { const c = cur; host.last("pesu/calls/" + c.id + "/" + (!c.answered ? (c.call.mine ? "cancel" : "") : "end"), { client: c.me }, !c.answered && !c.call.mine); } });

  // ------------------------------------------------------------------------------------------------ buttons
  function setMic(c, on) { c.micOn = on; if (c.mic) c.mic.enabled = on; tellState(c); draw(c); }
  async function setCam(c, on) {
    if (on) {
      try {
        const s = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" } });
        if (c.over) { s.getTracks().forEach((t) => t.stop()); return; }
        c.cam = s.getVideoTracks()[0];
      } catch (e) { return host.toast(e && e.name === "NotAllowedError" ? "Allow the camera for this page (the icon in the address bar), then try again." : "The camera can't be opened."); }
      const s = sender(c, "video");
      if (s) { await s.replaceTrack(c.cam); limit(c); }
      c.camOn = true;
    } else {
      const s = sender(c, "video");
      if (s) await s.replaceTrack(null);
      if (c.cam) c.cam.stop();
      c.cam = null; c.camOn = false;
    }
    tellState(c); draw(c);
  }

  // ------------------------------------------------------------------------------------------------ sounds
  // Made here (no file): a soft two-note ring, or the "it's ringing there" tone. Browsers allow sound only once the
  // page has been clicked; until then the notification and the picture have to do.
  function tone(c, kind) {
    if (ringer) { clearInterval(ringer.t); ringer.ctx.close().catch(() => { }); ringer = null; }
    if (!kind) return;
    let ctx;
    try { ctx = new AudioContext(); } catch (e) { return; }
    const note = (f, at, len, loud) => {
      const o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime + at;
      o.frequency.value = f; o.type = "sine"; o.connect(g); g.connect(ctx.destination);
      g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(loud, t + 0.03); g.gain.setValueAtTime(loud, t + len - 0.08); g.gain.linearRampToValueAtTime(0, t + len);
      o.start(t); o.stop(t + len);
    };
    const play = kind === "ring"
      ? () => { [0, 0.5].forEach((d) => { note(660, d, 0.2, 0.16); note(880, d + 0.2, 0.22, 0.16); }); }
      : () => note(425, 0, 1, 0.05);
    play();
    ringer = { ctx, t: setInterval(play, kind === "ring" ? 2000 : 4000) };
  }

  // ------------------------------------------------------------------------------------------------ the screen
  let box = null;
  function btn(name, title, on, f, cls) {
    return h("button", { class: "call-btn " + (cls || (on ? "" : "off")), title, "aria-label": title, onclick: f }, svg(ICON[name]));
  }
  function words(c) {
    if (c.end) return c.end;
    if (c.note) return c.note;
    if (!c.answered) return c.call.mine ? "Ringing…" : c.call.video ? "Incoming video call" : "Incoming voice call";
    if (!c.up) return c.startedAt ? "Reconnecting…" : "Connecting…";
    return host.clock((Date.now() - c.startedAt) / 1000);
  }
  function tag(c) {
    if (!c.up || c.over) return "";
    return (c.weak ? "Weak connection · " : "") + (c.relayed === null ? "" : c.relayed ? "Through the call relay" : "Direct");
  }
  function tick(c) {
    if (!box || cur !== c) return;
    box.querySelectorAll("[data-say]").forEach((e) => { e.textContent = words(c); });
  }
  function draw(c) {
    if (cur !== c) return;
    if (!box) { box = h("div"); document.body.appendChild(box); box.far = h("video", { class: "far", autoplay: true, playsinline: true }); box.near = h("video", { class: "near", autoplay: true, playsinline: true }); box.near.muted = true; box.sound = h("audio", { autoplay: true }); }
    const locked = c.call.locked && !c.answered && !c.call.mine;
    const name = locked ? "Talk" : host.label(c.call.peer), in_ = !c.call.mine && !c.answered && !c.over && !c.taking;
    if (box.sound.srcObject !== c.far) { box.sound.srcObject = c.far; box.far.srcObject = c.far; box.far.muted = true; }
    const near = c.camOn && c.cam;
    if (near) { if (!box.near.srcObject || box.near.srcObject.getTracks()[0] !== c.cam) box.near.srcObject = new MediaStream([c.cam]); } else box.near.srcObject = null;
    const showFar = c.farCam && c.up;
    if (c.small && !c.over) {
      box.className = "call-pill";
      box.replaceChildren(h("button", { class: "call-back", onclick: () => { c.small = false; draw(c); } }, svg(ICON[c.camOn || c.farCam ? "video" : "call"]), h("b", { text: name }), h("span", { "data-say": "1", text: words(c) })),
        h("button", { class: "call-btn end", title: "Hang up", "aria-label": "Hang up", onclick: () => hangUp(c) }, svg(ICON.hangup)), box.sound);
      box.sound.play().catch(() => { });
      return;
    }
    box.className = "call-screen" + (showFar ? " live" : "") + (in_ ? " in" : "");
    const t = tag(c);
    box.replaceChildren(...[
      h("div", { class: "call-stage" },
        showFar ? box.far : null,
        h("div", { class: "call-who" }, showFar ? null : host.avatar(locked ? "Talk" : name, c.call.peer.code),
          h("h2", { text: name }), h("p", { "data-say": "1", text: words(c) }),
          t ? h("span", { class: "call-tag" + (c.weak ? " weak" : ""), text: t }) : null,
          c.up && !c.farMic ? h("span", { class: "call-tag" }, svg(ICON.micOff), name + " is muted") : null),
        near ? box.near : null),
      c.over ? null : in_
        ? h("div", { class: "call-acts" },
          h("div", null, btn("hangup", "Decline", true, () => hangUp(c), "end"), h("span", { text: "Decline" })),
          c.call.video ? h("div", null, btn("call", "Answer without the camera", true, () => answer(c, false), "dim"), h("span", { text: "Voice only" })) : null,
          h("div", null, btn(c.call.video ? "video" : "call", "Answer", true, () => answer(c, c.call.video), "go"), h("span", { text: "Answer" })))
        : h("div", { class: "call-acts" },
          btn(c.micOn ? "mic" : "micOff", c.micOn ? "Mute" : "Unmute", c.micOn, () => setMic(c, !c.micOn)),
          btn(c.camOn || !c.call.video ? "video" : "videoOff", c.camOn ? "Turn the camera off" : "Turn the camera on", c.camOn || !c.call.video, () => setCam(c, !c.camOn)),
          c.answered ? btn("small", "Back to the chats", true, () => { c.small = true; draw(c); }, "dim") : null,
          btn("hangup", "Hang up", true, () => hangUp(c), "end")),
      box.sound].filter(Boolean));
    if (showFar) box.far.play().catch(() => { });
    if (near) box.near.play().catch(() => { });
    box.sound.play().catch(() => { });
  }

  return { start, onCall, checkNow, ICON, busy: () => !!(cur && !cur.over), stop: () => { if (cur && !cur.over) hangUp(cur); }, _now: () => cur };
};
