/* SyncUp Share on the web: the page (mobileapi/share_web.py; user, 1 Jan 2027). The connection and the files are
 * p2p.js. Here: this computer's code and QR, somebody else's code, the files both ways, and where they're saved. */
(function () {
  "use strict";
  const root = document.getElementById("share");
  const APP = root.dataset.app, PLAY = root.dataset.play;
  const BIG = 300 * 1024 * 1024;              // smaller files go straight to Downloads; bigger ones ask where
  const MEMORY = 1024 * 1024 * 1024;          // without any place to write, at most this
  const ICON = {
    file: "M6 2a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6H6zm7 7V3.5L18.5 9H13z",
    up: "M5 20h14v-2H5v2zm0-10h4v6h6v-6h4l-7-7-7 7z", down: "M19 9h-4V3H9v6H5l7 7 7-7zM5 18v2h14v-2H5z",
    phone: "M17 1H7a2 2 0 0 0-2 2v18a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3a2 2 0 0 0-2-2zm-5 21a1.3 1.3 0 1 1 0-2.6 1.3 1.3 0 0 1 0 2.6zM17.5 18h-11V4h11v14z",
    computer: "M20 18a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2H0v2h24v-2h-4zM4 6h16v10H4V6z",
    ok: "M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z", close: "M19 6.4 17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12z",
  };

  // ------------------------------------------------------------------------------------------------ small things
  function h(tag, at, ...kids) {
    const e = document.createElement(tag);
    for (const k in at || {}) {
      if (k === "text") e.textContent = at[k]; else if (k.startsWith("on")) e.addEventListener(k.slice(2), at[k]);
      else if (at[k] === true) e.setAttribute(k, ""); else if (at[k] !== false && at[k] != null) e.setAttribute(k, at[k]);
    }
    e.append(...kids.flat().filter((x) => x != null && x !== false));
    return e;
  }
  function svg(d, cls) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); if (cls) s.setAttribute("class", cls);
    p.setAttribute("d", d); s.append(p); return s;
  }
  const btn = (text, f, cls, icon) => h("button", { class: "btn " + (cls || ""), type: "button", onclick: f }, icon ? svg(ICON[icon]) : null, text);
  function size(n) {
    if (n < 1024) return n + " bytes";
    const u = ["KB", "MB", "GB", "TB"]; let k = -1;
    do { n /= 1024; k++; } while (n >= 1023.5 && k < u.length - 1);
    return (n >= 100 || k === 0 ? Math.round(n) : n.toFixed(1).replace(".0", "")) + " " + u[k];
  }
  function span(s) {
    if (!isFinite(s)) return "";
    if (s < 60) return Math.max(1, Math.round(s)) + " s left";
    if (s < 3600) return Math.round(s / 60) + " min left";
    return Math.floor(s / 3600) + " h " + Math.round(s % 3600 / 60) + " min left";
  }
  function toast(text) {
    const t = h("div", { class: "toast", role: "status", text });
    document.body.append(t); setTimeout(() => t.remove(), 4500);
  }
  function api(path, post) {
    return fetch("/share/api/" + path, { method: post ? "POST" : "GET", cache: "no-store" }).then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || "Something went wrong. Please try again.");
      return d;
    }, () => { throw new Error("No connection. Check the internet and try again."); });
  }
  function myName() {
    const u = navigator.userAgent;
    const b = /Edg\//.test(u) ? "Edge" : /OPR\//.test(u) ? "Opera" : /Firefox\//.test(u) ? "Firefox" : /Chrome\//.test(u) ? "Chrome" : /Safari\//.test(u) ? "Safari" : "Browser";
    const o = /Windows/.test(u) ? "Windows" : /Android/.test(u) ? "Android" : /iPhone|iPad/.test(u) ? "iPhone" : /Mac OS/.test(u) ? "Mac" : /CrOS/.test(u) ? "Chromebook" : /Linux/.test(u) ? "Linux" : "this device";
    return b + " on " + o;
  }
  const PHONE = /Android|iPhone|iPad/.test(navigator.userAgent);
  const shown = (c) => "SYNC-" + c.slice(0, 3) + "-" + c.slice(3);

  // ------------------------------------------------------------------------------------------------ where files go
  // 1. Files that aren't huge: kept aside by the browser, then saved to Downloads like any download, nothing to choose.
  // 2. Big ones: straight into the place the person picks (Chrome, Edge). 3. No such thing (Firefox, Safari): like 1.
  async function aside() {
    try { const d = await navigator.storage.getDirectory(); return await d.getDirectoryHandle("syncup-share", { create: true }); } catch (e) { return null; }
  }
  // Left over from a page that was closed in the middle.
  aside().then(async (d) => { if (!d) return; for await (const [n, x] of d.entries()) { const f = await x.getFile().catch(() => null); if (f && Date.now() - f.lastModified > 6 * 3600e3) d.removeEntry(n).catch(() => { }); } }).catch(() => { });

  function download(blob, name) {
    const url = URL.createObjectURL(blob), a = h("a", { href: url, download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10 * 60000);
  }
  async function toDownloads(f) {
    const dir = await aside();
    if (dir) {
      try {
        const room = await navigator.storage.estimate();
        if (room.quota - room.usage < f.size + 20e6) throw new Error("space");
        const n = SyncRtc.id(16), x = await dir.getFileHandle(n, { create: true });
        if (x.createWritable) {
          const w = await x.createWritable();
          return {
            write: (at, data) => w.write({ type: "write", position: at, data }),
            close: async () => { await w.close(); download(await x.getFile(), f.name); setTimeout(() => dir.removeEntry(n).catch(() => { }), 10 * 60000); },
            abort: async () => { await w.abort().catch(() => { }); dir.removeEntry(n).catch(() => { }); },
          };
        }
      } catch (e) { if (e.message === "space" && f.size > MEMORY) throw new Error("There isn't enough space for " + f.name + " in this browser. Chrome or Edge can save it straight to the disk."); }
    }
    if (f.size > MEMORY) throw new Error("This browser can't keep a file this big. Open this page in Chrome or Edge.");
    const parts = new Map();
    return {
      write: async (at, data) => { parts.set(at, data); },
      close: async () => { download(new Blob(Array.from(parts.keys()).sort((a, b) => a - b).map((k) => parts.get(k)), { type: f.type }), f.name); parts.clear(); },
      abort: () => parts.clear(),
    };
  }
  async function into(handle, dir) {
    const w = await handle.createWritable();
    return { write: (at, data) => w.write({ type: "write", position: at, data }), close: () => w.close(), abort: async () => { await w.abort().catch(() => { }); if (dir) dir.removeEntry(handle.name).catch(() => { }); } };
  }
  const safe = (n) => n.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").replace(/^\.+|[. ]+$/g, "") || "file";
  async function free(dir, name) {
    const dot = name.lastIndexOf("."), a = dot > 0 ? name.slice(0, dot) : name, b = dot > 0 ? name.slice(dot) : "";
    for (let k = 0; ; k++) {
      const n = k ? a + " (" + k + ")" + b : name;
      try { await dir.getFileHandle(n); } catch (e) { if (e.name === "NotFoundError") return dir.getFileHandle(n, { create: true }); throw e; }
    }
  }
  async function save(list) {
    const ok = list.filter((f) => {
      if (f.size <= S.mayCome()) return true;
      toast(f.name + " is too big for this connection. It goes through SyncUp's relay, which takes up to " + size(S.relayMax) + ". Put both devices on the same Wi-Fi: then any size works.");
      return false;
    });
    if (!ok.length) return;
    const big = ok.some((f) => f.size > BIG);
    try {
      if (big && ok.length > 1 && window.showDirectoryPicker) {
        const dir = await showDirectoryPicker({ id: "syncup-share", mode: "readwrite", startIn: "downloads" });
        for (const f of ok) S.take(f, await into(await free(dir, safe(f.name)), dir));
      } else if (big && window.showSaveFilePicker) {
        for (const f of ok) S.take(f, await into(await showSaveFilePicker({ id: "syncup-share", suggestedName: safe(f.name), startIn: "downloads" })));
      } else for (const f of ok) S.take(f, await toDownloads(f));
    } catch (e) { if (e.name !== "AbortError") toast(e.message || "It couldn't be saved."); }
  }

  // ------------------------------------------------------------------------------------------------ meeting
  const live = root.dataset.on === "1" ? SyncP2P.line(() => api("ticket", true)) : null;
  let S = null, mine = null, found = null, problem = "", looking = false, since = 0;

  /** This computer's own code, waiting for a phone. */
  function wait() {
    const code = SyncP2P.newCode();
    mine = SyncP2P.session({ live, code, host: true, name: myName(), on: (s) => changed(s) });
    draw();
  }
  async function join(code) {
    if (looking) return;
    looking = true; problem = ""; found = null; draw();
    try {
      await live.ready();
      const there = await live.who("room:p2p-" + code);
      if (mine && code === mine.code) throw new Error("That's this device's own code. Type it on the other one.");
      if (!there.length) { found = await api("drop/" + code); return; }
      if (mine) { mine.leave(); mine = null; }
      S = SyncP2P.session({ live, code, host: false, name: myName(), on: (s) => changed(s) });
    } catch (e) { problem = e.message; } finally { looking = false; draw(); }
  }
  function changed(s) {
    if (s === mine && s.state === "connecting") { S = s; mine = null; }
    if (s === S && (s.state === "connecting" || s.state === "asking") && !since) since = Date.now();
    if (s === mine && s.state === "over") { wait(); return; }
    soon();
  }
  function again() { if (S && S.state !== "over") S.leave(); S = null; since = 0; problem = ""; found = null; history.replaceState(null, "", "/share"); wait(); }

  // ------------------------------------------------------------------------------------------------ the page
  let due = 0;
  function soon() { if (!due) due = setTimeout(() => { due = 0; draw(); }, 80); }
  const top = h("header", null, h("div", { class: "brand" }, h("img", { src: document.querySelector("link[rel=icon]").href, alt: "", width: 30, height: 30 }), h("b", { text: "SyncUp Share" })), h("div", { class: "right" }));
  const main = h("main");
  let view = "";
  function draw() {
    const v = !live ? "off" : S ? (S.state === "asking" || S.state === "joining" ? "ask" : S.state === "over" && !S.ever ? "fail" : S.state === "connecting" ? "connecting" : "on") : "start";
    if (v !== view) { view = v; main.replaceChildren(); main.className = v; parts = {}; VIEWS[v](); }
    if (UPDATE[v]) UPDATE[v]();
    drawAllow();
  }
  let parts = {};

  const VIEWS = {
    off() { main.append(h("div", { class: "card center" }, h("h1", { text: "Sharing isn't available right now" }), h("p", { text: "Please try again later." }))); },
    start() {
      const canvas = h("canvas", { class: "qr", "aria-label": "QR code to connect a phone" });
      parts = { canvas, code: h("div", { class: "letters", "aria-label": "This device's code" }), note: h("p", { class: "err", role: "alert" }), found: h("div") };
      main.append(
        h("section", { class: "hero" }, h("h1", { text: PHONE ? "Send files between this phone and another device" : "Send files between your phone and this computer" }),
          h("p", { text: "Any size, straight from one to the other. Nothing is uploaded or kept in between." })),
        h("div", { class: "two" },
          h("section", { class: "card" }, h("h2", { text: PHONE ? "Connect another device" : "Connect your phone" }), canvas, parts.code,
            h("ol", null, h("li", null, PHONE ? "On the other phone, open SyncUp and go to " : "On the phone, open SyncUp and go to ", h("b", { text: "SyncUp Share" }), ", then ", h("b", { text: "Computer" }), "."),
              h("li", { text: "Scan this, or type the code." }), h("li", { text: "Press Allow here." }))),
          h("section", { class: "card" }, h("h2", { text: "Have a code?" }), h("p", { text: "Type the code the other device shows. The letters after SYNC." }),
            boxes((c) => join(c)), parts.note, parts.found,
            h("p", { class: "small" }, "No SyncUp on the other device? Open ", h("b", { text: location.host + "/share" }), " there too, and type the code from this page."))));
    },
    ask() {
      parts = { t: h("h1"), p: h("p"), n: h("div", { class: "number" }) };
      main.append(h("div", { class: "card center" }, h("div", { class: "spin" }), parts.t, parts.p, parts.n, btn("Cancel", again, "ghost")));
    },
    connecting() {
      parts = { p: h("p") };
      main.append(h("div", { class: "card center" }, h("div", { class: "spin" }), h("h1", { text: "Connecting…" }), parts.p, btn("Cancel", again, "ghost")));
    },
    fail() {
      main.append(h("div", { class: "card center" }, h("h1", { text: "Not connected" }), h("p", { text: S.why }), btn("Start again", again)));
    },
    on() {
      const pick = h("input", { type: "file", multiple: true, class: "hidden", onchange: () => { if (pick.files.length) S.offer(pick.files); pick.value = ""; } });
      parts = {
        who: h("div", { class: "who" }), lost: h("div", { class: "lost", role: "status" }), pick,
        drop: h("button", { class: "drop", type: "button", onclick: () => pick.click() }, svg(ICON.up), h("b", { text: "Choose files to send" }), h("span", { text: "or drop them anywhere on this page" })),
        inHead: h("div", { class: "head" }), ins: h("div", { class: "list" }), outHead: h("div", { class: "head" }), outs: h("div", { class: "list" }), rows: new Map(),
      };
      main.append(parts.who, parts.lost, parts.drop, pick, h("section", null, parts.inHead, parts.ins), h("section", null, parts.outHead, parts.outs));
    },
  };
  const UPDATE = {
    start() {
      if (mine && parts.drawn !== mine.code) { parts.drawn = mine.code; SyncQR.draw(parts.canvas, location.origin + "/share/" + mine.code + "/"); parts.code.replaceChildren(sync(), h("span", { class: "code" }, ...letters(mine.code))); }
      parts.note.textContent = looking ? "Looking…" : problem; parts.note.classList.toggle("quiet", looking);
      parts.found.replaceChildren(...(found ? [h("div", { class: "row" }, svg(ICON.file, "ic"), h("div", { class: "what" }, h("b", { text: found.name }), h("span", { text: size(found.size) })),
        h("a", { class: "btn", href: found.url, rel: "noopener" }, svg(ICON.down), "Download"))] : []));
    },
    ask() {
      const go = S.state === "asking";
      parts.t.textContent = go ? "Allow it on " + (S.peer ? S.peer.name : "the other device") : "Connecting…";
      parts.p.textContent = go ? "Check that the other screen shows the same number:" : "Looking for the other device.";
      parts.n.textContent = go ? S.check : "";
    },
    connecting() { parts.p.textContent = Date.now() - since > 12000 ? "This is taking longer than usual. It's quickest when both are on the same Wi-Fi." : S.peer ? S.peer.name : ""; if (Date.now() - since < 13000) setTimeout(soon, 2000); },
    on() {
      const gone = S.state === "over", lost = S.state === "lost", w = S.way;
      parts.who.replaceChildren(svg(ICON[S.peer.dev], "ic"), h("div", { class: "what" }, h("b", { text: S.peer.name }),
        h("span", { text: gone ? "Disconnected" : lost ? "Connection lost" : w ? (w.relay ? "Connected through SyncUp's relay · up to " + size(S.relayMax) : w.near ? "Connected directly · same network" : "Connected directly") : "Connected" })),
        gone ? btn("Connect again", again) : btn("Disconnect", () => { if (!S.busy() || confirm("Files are still going. Disconnect anyway?")) again(); }, "ghost"));
      parts.lost.textContent = gone ? S.why : lost ? "The connection was lost. Keep both open: it carries on by itself when it's back." : "";
      parts.lost.classList.toggle("hidden", !gone && !lost);
      parts.drop.disabled = gone;
      const ins = S.in, outs = S.out, offered = ins.filter((f) => f.state === "offered" || f.state === "stopped" || f.state === "failed");
      parts.inHead.replaceChildren(...(ins.length ? [h("h2", { text: "From " + S.peer.name }), rate(S.getRate, ins, "saving"), !gone && offered.length > 1 ? btn("Save all", () => save(offered), "", "down") : null].filter(Boolean) : []));
      parts.outHead.replaceChildren(...(outs.length ? [h("h2", { text: "To " + S.peer.name }), rate(S.sendRate, outs, "sending")].filter(Boolean) : []));
      rows(parts.ins, ins, true, gone); rows(parts.outs, outs, false, gone);
    },
  };
  function rate(r, list, state) {
    const left = list.filter((f) => f.state === state || f.state === "waiting").reduce((n, f) => n + f.size - f.got, 0);
    return left && r > 1000 ? h("span", { class: "rate", text: size(r) + "/s · " + span(left / r) }) : null;
  }
  /** One line a file; kept between draws, so a button under the mouse stays. */
  function rows(box, list, incoming, gone) {
    const seen = new Set();
    list.forEach((f) => {
      const key = (incoming ? "i" : "o") + f.id;
      seen.add(key);
      let r = parts.rows.get(key);
      if (!r) {
        const bar = h("i"), sub = h("span"), act = h("div", { class: "act" });
        r = { bar, sub, act, state: "", box, el: h("div", { class: "row" }, svg(ICON.file, "ic"), h("div", { class: "what" }, h("b", { text: f.name, title: f.name }), sub, h("div", { class: "bar" }, bar)), act) };
        parts.rows.set(key, r); box.append(r.el);
      }
      const part = f.size ? f.got / f.size : 0, going = f.state === "saving" || f.state === "sending";
      r.bar.style.width = (part * 100).toFixed(2) + "%";
      r.el.classList.toggle("going", going);
      r.sub.textContent = going ? size(f.got) + " of " + size(f.size) + " · " + (incoming && S.paused ? "paused: put both on the same Wi-Fi" : Math.floor(part * 100) + "%")
        : size(f.size) + ({ done: incoming ? " · Saved" : " · Sent", waiting: " · Waiting", stopped: " · Stopped", failed: " · " + (f.why || "Didn't work"), offered: incoming ? "" : " · Waiting for them to save it" }[f.state] || "");
      r.sub.classList.toggle("bad", f.state === "failed");
      const now = f.state + gone;
      if (r.state !== now) {
        r.state = now;
        const round = (d, t, go) => h("button", { class: "round", type: "button", title: t, "aria-label": t, onclick: go }, svg(ICON[d]));
        r.act.replaceChildren(...(f.state === "done" ? [svg(ICON.ok, "ok")] : gone ? [] : incoming
          ? f.state === "saving" || f.state === "waiting" ? [round("close", "Stop", () => S.stop(f))] : [btn("Save", () => save([f]), "tonal")]
          : [round("close", "Take it off the list", () => S.remove(f))]));
      }
    });
    parts.rows.forEach((r, k) => { if (r.box === box && !seen.has(k)) { r.el.remove(); parts.rows.delete(k); } });
  }

  // ---- somebody wants to connect to this computer
  let dialog = null;
  function drawAllow() {
    const on = mine && mine.state === "approve";
    if (!on) { if (dialog) { dialog.close(); dialog.remove(); dialog = null; } return; }
    if (dialog) return;
    dialog = h("dialog", { class: "card center" }, svg(ICON[mine.peer.dev], "big"), h("h1", { text: mine.peer.name + " wants to connect" }),
      h("p", { text: "Check that it shows the same number:" }), h("div", { class: "number", text: mine.check }),
      h("div", { class: "pair" }, btn("Don't allow", () => mine.allow(false), "ghost"), btn("Allow", () => mine.allow(true))));
    dialog.addEventListener("cancel", (e) => { e.preventDefault(); mine.allow(false); });
    document.body.append(dialog);
    dialog.showModal();
    dialog.querySelector(".pair .btn:last-child").focus();
  }

  /** S Y N C in boxes of their own, in front of every code: only to read (user, 1 Jan 2027). */
  const letters = (t) => Array.from(t, (c) => h("i", { text: c }));
  const sync = () => h("span", { class: "sync", role: "img", "aria-label": "SYNC" }, ...letters("SYNC"));

  /** Six boxes, one letter each; the word SYNC isn't typed, but a pasted "SYNC-ABC-234" (or a link) is understood. */
  function boxes(done) {
    const all = Array.from({ length: 6 }, (_, k) => h("input", { maxlength: 1, autocomplete: "off", autocapitalize: "characters", spellcheck: "false", "aria-label": "Letter " + (k + 1) }));
    let soonest = null;
    function put(text, from) {
      let t = SyncP2P.clean((/\/share\/([A-Za-z0-9]{6})/.exec(text) || [])[1] || text);
      if (t.startsWith("SYNC") && t.length === 10) t = t.slice(4);
      for (const c of t) { if (from > 5) break; all[from++].value = c; }
      all[Math.min(from, 5)].focus();
      // The last letter starts it at once. A letter changed in the middle (after a wrong code): only once no more come.
      clearTimeout(soonest);
      if (all.every((x) => x.value)) soonest = setTimeout(() => done(all.map((x) => x.value).join("")), from > 5 ? 0 : 900);
    }
    all.forEach((x, k) => {
      x.addEventListener("input", () => { const v = x.value; x.value = ""; put(v, k); });
      x.addEventListener("focus", () => x.select());
      x.addEventListener("keydown", (e) => {
        if (e.key === "Backspace" && !x.value && k) { all[k - 1].value = ""; all[k - 1].focus(); e.preventDefault(); }
        else if (e.key === "ArrowLeft" && k) all[k - 1].focus(); else if (e.key === "ArrowRight" && k < 5) all[k + 1].focus();
        else if (e.key === "Enter") put("", 6);
      });
      x.addEventListener("paste", (e) => { e.preventDefault(); put(e.clipboardData.getData("text"), 0); });
    });
    return h("div", { class: "boxes", role: "group", "aria-label": "Code" }, sync(), h("span", { class: "code" }, ...all));
  }

  // ---- files dropped anywhere on the page
  const can = () => S && view === "on" && S.state !== "over";
  addEventListener("dragover", (e) => { e.preventDefault(); if (can()) document.body.classList.add("over"); });
  addEventListener("dragleave", (e) => { if (!e.relatedTarget) document.body.classList.remove("over"); });
  addEventListener("drop", (e) => {
    e.preventDefault(); document.body.classList.remove("over");
    if (!can()) return toast("Connect a device first, then drop the files here.");
    // A folder has no size and can't be read as a file.
    const files = Array.from(e.dataTransfer.items || []).filter((i) => i.kind === "file" && !(i.webkitGetAsEntry && i.webkitGetAsEntry() && i.webkitGetAsEntry().isDirectory)).map((i) => i.getAsFile()).filter(Boolean);
    if (files.length) S.offer(files); else toast("Folders can't be sent. Choose the files inside, or zip the folder first.");
  });
  addEventListener("beforeunload", (e) => { if (S && S.busy()) { e.preventDefault(); e.returnValue = ""; } });
  addEventListener("pagehide", () => { if (S) S.bye(); if (mine) mine.bye(); });

  root.replaceChildren(top, main);
  if (APP) root.prepend(h("div", { class: "app" }, h("span", { text: "On this phone? SyncUp does this better." }), h("a", { class: "btn", href: APP, text: "Open in SyncUp" })));
  if (live) { wait(); if (root.dataset.code) join(root.dataset.code); else if (root.dataset.bad === "1") { problem = "That isn't a SyncUp code. Codes have 6 letters and numbers."; draw(); } } else draw();
  window.SyncUpShare = { get s() { return S; }, get mine() { return mine; }, save };   // (for tests)
})();
