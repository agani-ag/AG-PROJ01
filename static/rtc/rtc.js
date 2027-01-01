/* What Talk calls (static/talk/calls.js) and the /share page (static/share/share.js) have in common: how two devices
 * find each other (user, 1 Jan 2027). The SyncUp app does the same in Kotlin (rtc/Rtc.kt) — change both together.
 *
 * - The relay's /ice gives STUN and, when it's set up, a login for the call relay (TURN).
 * - The two devices agree on the connection in a relay room. The relay takes 8 KB a message, so everything goes in
 *   pieces: {c: who sent it, i: message id, n: how many pieces, k: which one, s: the piece of JSON}.
 */
window.SyncRtc = (function () {
  "use strict";
  const PIECE = 5000;
  const STUN = { iceServers: [{ urls: ["stun:stun.cloudflare.com:3478"] }], relay: false };

  function id(n) {
    const a = crypto.getRandomValues(new Uint8Array(n || 12));
    return Array.from(a, (b) => (b % 36).toString(36)).join("");
  }

  /** [live]: the ticket answer {url, ticket}. Always resolves: without the relay (asked twice), STUN alone. */
  const ice = async (live) => (await ask(live)) || (await ask(live)) || STUN;
  function ask(live) {
    const base = live.url.replace(/^ws/, "http").replace(/\/live$/, "");
    const stop = new AbortController(), t = setTimeout(() => stop.abort(), 6000);
    return fetch(base + "/ice?ticket=" + encodeURIComponent(live.ticket), { signal: stop.signal })
      .then((r) => (r.ok ? r.json() : null)).then((d) => (d && d.iceServers ? d : null), () => null)
      .finally(() => clearTimeout(t));
  }

  /** Long messages over the relay. [raw](data) sends one relay message; [me] is this device's own name. */
  function pieces(raw, me) {
    const half = new Map();
    return {
      send(o) {
        const s = JSON.stringify(o), i = id(6), n = Math.max(1, Math.ceil(s.length / PIECE));
        for (let k = 0; k < n; k++) raw({ c: me, i, n, k, s: s.slice(k * PIECE, (k + 1) * PIECE) });
      },
      /** A relay message → {from, o} once it's whole, else null. */
      take(d) {
        if (!d || typeof d.s !== "string" || !d.c || d.c === me) return null;
        const n = Math.min(40, d.n | 0), key = d.c + ":" + d.i;
        if (!half.has(key)) { if (half.size > 50) half.clear(); half.set(key, new Array(n).fill(null)); }
        const all = half.get(key);
        if (d.k >= 0 && d.k < n) all[d.k] = d.s;
        if (all.some((x) => x === null)) return null;
        half.delete(key);
        try { return { from: d.c, o: JSON.parse(all.join("")) }; } catch (e) { return null; }
      },
    };
  }

  /** How a connection goes: {relay, rtt (ms), local, remote}, or null when nothing is chosen yet. */
  async function way(pc) {
    const all = new Map();
    (await pc.getStats()).forEach((s) => all.set(s.id, s));
    let pair = null;
    all.forEach((s) => { if (s.type === "transport" && s.selectedCandidatePairId) pair = all.get(s.selectedCandidatePairId) || pair; });
    if (!pair) all.forEach((s) => { if (s.type === "candidate-pair" && s.nominated && s.state === "succeeded") pair = s; });
    if (!pair) return null;
    const a = all.get(pair.localCandidateId) || {}, b = all.get(pair.remoteCandidateId) || {};
    return { relay: a.candidateType === "relay" || b.candidateType === "relay", rtt: Math.round((pair.currentRoundTripTime || 0) * 1000),
      local: a.candidateType, remote: b.candidateType, all };
  }

  /** ICE candidates gathered together, a few at a time, so the relay isn't flooded. */
  function batch(send) {
    let list = [], t = null;
    return (c) => {
      if (!c || !c.candidate) return;
      list.push({ m: c.sdpMid, l: c.sdpMLineIndex, c: c.candidate });
      if (!t) t = setTimeout(() => { t = null; const l = list; list = []; send(l); }, 60);
    };
  }

  return { ice, pieces, way, batch, id };
})();
