/* SyncUp Talk on the web (mobileapi/talk_web.py; user, 12 Dec 2026).
 *
 * 1. Linking: the page asks /talk/api/pair for a one-time code, shows it as a QR (drawn here, no library) and as
 *    SYNC-XXXX-XXXX, and waits: the person's phone scans or types it in Talk → Linked devices and taps Approve. The
 *    browser's own secret is kept in localStorage and sent as X-Talk-Web.
 * 2. Talk: the same API the app uses (/app/v1/pesu/…), with SyncUp Live (the relay) for messages, typing, ✓✓, online
 *    and battery the moment they happen, and polling underneath. Browser notifications while the tab isn't showing.
 * No library, no cookies; nothing is drawn from HTML strings (all text goes in as text).
 */
(function () {
  "use strict";
  var root = document.getElementById("talk");
  var API = root.getAttribute("data-api"), WEB = root.getAttribute("data-web");
  var KEY = "syncup_talk_web";
  var token = "";
  try { token = localStorage.getItem(KEY) || ""; } catch (e) { /* private mode: link every visit */ }

  // Theme (⋮ → Theme, user, 12 Dec 2026): System (the browser's own), Light or Dark — kept in this browser, set
  // before anything is drawn.
  var THEME_KEY = "syncup_talk_theme";
  function themeNow() { try { return localStorage.getItem(THEME_KEY) || "system"; } catch (e) { return "system"; } }
  function applyTheme(t) {
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
    else document.documentElement.removeAttribute("data-theme");
  }
  applyTheme(themeNow());

  // ================================================================================================ small helpers
  function h(tag, props) {
    var el = document.createElement(tag);
    if (props) Object.keys(props).forEach(function (k) {
      var v = props[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "style") el.style.cssText = v;
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    });
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach(function (k) { add(el, k); }); return; }
    el.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  function svg(path) {
    var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    var p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", path);
    s.appendChild(p);
    return s;
  }
  var ICON = {
    send: "M2.01 21 23 12 2.01 3 2 10l15 2-15 2z",
    mic: "M12 14a3 3 0 0 0 2.99-3L15 5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5.3-3c0 3-2.54 5.1-5.3 5.1S6.7 14 6.7 11H5c0 3.41 2.72 6.23 6 6.72V21h2v-3.28c3.28-.48 6-3.3 6-6.72z",
    stop: "M7 7h10v10H7z",
    clip: "M16.5 6v11.5a4 4 0 0 1-8 0V5a2.5 2.5 0 0 1 5 0v10.5a1 1 0 0 1-2 0V6H10v9.5a2.5 2.5 0 0 0 5 0V5a4 4 0 0 0-8 0v12.5a5.5 5.5 0 0 0 11 0V6z",
    search: "M15.5 14h-.79l-.28-.27A6.47 6.47 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z",
    more: "M12 8a2 2 0 1 0-2-2 2 2 0 0 0 2 2zm0 2a2 2 0 1 0 2 2 2 2 0 0 0-2-2zm0 6a2 2 0 1 0 2 2 2 2 0 0 0-2-2z",
    plus: "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z",
    back: "M20 11H7.8l5.6-5.6L12 4l-8 8 8 8 1.4-1.4L7.8 13H20z",
    close: "M19 6.4 17.6 5 12 10.6 6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12z",
    up: "M7.4 15.4 12 10.8l4.6 4.6L18 14l-6-6-6 6z",
    down: "M7.4 8.6 12 13.2l4.6-4.6L18 10l-6 6-6-6z",
    bell: "M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2zm6-6V11a6 6 0 0 0-5-5.9V4a1 1 0 0 0-2 0v1.1A6 6 0 0 0 6 11v5l-2 2v1h16v-1z",
    bellOff: "M20 18.69 7.84 6.14 5.27 3.49 4 4.76l2.8 2.8v.01c-.52.99-.8 2.16-.8 3.42v5l-2 2v1h13.73l2 2L21 19.72zM12 22c1.11 0 2-.89 2-2h-4c0 1.11.89 2 2 2zm6-7.32V11c0-3.08-1.64-5.64-4.5-6.32V4a1.5 1.5 0 0 0-3 0v.68c-.15.03-.29.08-.42.12-.1.03-.2.07-.3.11-.23.09-.46.2-.69.32L18 14.68z",
    reply: "M10 9V5l-7 7 7 7v-4.1c5 0 8.5 1.6 11 5.1-1-5-4-10-11-11z",
    forward: "M14 9V5l7 7-7 7v-4.1c-5 0-8.5 1.6-11 5.1 1-5 4-10 11-11z",
    copy: "M16 1H4a2 2 0 0 0-2 2v14h2V3h12zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2zm0 16H8V7h11z",
    edit: "M3 17.25V21h3.75L17.81 9.94l-3.75-3.75zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75z",
    trash: "M6 19a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7H6zM19 4h-3.5l-1-1h-5l-1 1H5v2h14z",
    smile: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zm3.5-9a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zm-7 0a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zm3.5 6.5c2.33 0 4.31-1.46 5.11-3.5H6.89c.8 2.04 2.78 3.5 5.11 3.5z",
    dots: "M6 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm12 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm-6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
    info: "M11 7h2v2h-2zm0 4h2v6h-2zm1-9a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16z",
    block: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zM4 12a8 8 0 0 1 12.9-6.31L5.69 16.9A7.9 7.9 0 0 1 4 12zm8 8a7.9 7.9 0 0 1-4.9-1.69L18.31 7.1A8 8 0 0 1 12 20z",
    flag: "M14.4 6 14 4H5v17h2v-7h5.6l.4 2h7V6z",
    image: "M21 19V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5z",
    video: "M17 10.5V7a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3.5l4 4v-11z",
    gif: "M11.5 9H13v6h-1.5zM9 9H6c-.6 0-1 .5-1 1v4c0 .5.4 1 1 1h3c.6 0 1-.5 1-1v-2H8.5v1.5h-2v-3H10V10c0-.5-.4-1-1-1zm10 1.5V9h-4.5v6H16v-2h2v-1.5h-2v-1z",
    audio: "M12 3v10.55A4 4 0 1 0 14 17V7h4V3z",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm2 16H8v-2h8zm0-4H8v-2h8zm-3-5V3.5L18.5 9z",
    pin: "M12 2a7 7 0 0 0-7 7c0 5.25 7 13 7 13s7-7.75 7-13a7 7 0 0 0-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z",
    chat: "M20 2H4a2 2 0 0 0-2 2v18l4-4h14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2zm0 14H5.17L4 17.17V4h16z",
    phone: "M17 1.01 7 1a2 2 0 0 0-2 2v18a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3a2 2 0 0 0-2-1.99zM17 19H7V5h10z",
    clock: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16zm.5-13H11v6l5.25 3.15.75-1.23-4.5-2.67z",
    alert: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-2h2zm0-4h-2V7h2z",
    tick: "M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z",
    ticks: "M18 7l-1.41-1.41-6.34 6.34 1.41 1.41zm4.24-1.41L11.66 16.17 7.48 12l-1.41 1.41L11.66 19l12-12zM.41 13.41 6 19l1.41-1.41L1.83 12z",
    battery: "M15.67 4H14V2h-4v2H8.33C7.6 4 7 4.6 7 5.33v15.33C7 21.4 7.6 22 8.33 22h7.33c.74 0 1.34-.6 1.34-1.33V5.33C17 4.6 16.4 4 15.67 4z",
    charging: "M15.67 4H14V2h-4v2H8.33C7.6 4 7 4.6 7 5.33v15.33C7 21.4 7.6 22 8.33 22h7.33c.74 0 1.34-.6 1.34-1.33V5.33C17 4.6 16.4 4 15.67 4zM11 20v-5.5H9L13 7v5.5h2z",
    logout: "M17 7l-1.41 1.41L18.17 11H8v2h10.17l-2.58 2.58L17 17l5-5zM4 5h8V3H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h8v-2H4z",
    support: "M21 12.22C21 6.73 16.74 3 12 3c-4.69 0-9 3.65-9 9.28-.6.34-1 .98-1 1.72v2c0 1.1.9 2 2 2h1v-6.1c0-3.87 3.13-7 7-7s7 3.13 7 7V19h-8v2h8c1.1 0 2-.9 2-2v-1.22c.59-.31 1-.92 1-1.64v-2.3c0-.7-.41-1.31-1-1.62zM8 13a1 1 0 1 0 2 0 1 1 0 1 0-2 0zm6 0a1 1 0 1 0 2 0 1 1 0 1 0-2 0zm4-1.97C17.52 8.18 15.04 6 12.05 6c-3.03 0-6.29 2.51-6.03 6.45 2.47-1.01 4.33-3.21 4.86-5.89 1.31 2.63 4 4.44 7.12 4.47z",
    verified: "M23 12l-2.44-2.79.34-3.69-3.61-.82-1.89-3.2L12 2.96 8.6 1.5 6.71 4.69 3.1 5.5l.34 3.7L1 12l2.44 2.79-.34 3.7 3.61.82L8.6 22.5l3.4-1.47 3.4 1.46 1.89-3.19 3.61-.82-.34-3.69L23 12zm-12.91 4.72l-3.8-3.81 1.48-1.48 2.32 2.33 5.85-5.87 1.48 1.48-7.33 7.35z",
    clearAll: "M5 13h14v-2H5v2zm-2 4h14v-2H3v2zM7 7v2h14V7H7z",
    theme: "M20 15.31 23.31 12 20 8.69V4h-4.69L12 .69 8.69 4H4v4.69L.69 12 4 15.31V20h4.69L12 23.31 15.31 20H20v-4.69zM12 18V6c3.31 0 6 2.69 6 6s-2.69 6-6 6z",
    lock: "M18 8h-1V6A5 5 0 0 0 7 6v2H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10a2 2 0 0 0-2-2zM9 6a3 3 0 0 1 6 0v2H9V6zm9 14H6V10h12v10zm-6-3a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
    lockOpen: "M18 8h-1V6A5 5 0 0 0 7.1 5h2.07A3 3 0 0 1 15 6v2H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10a2 2 0 0 0-2-2zm0 12H6V10h12v10zm-6-3a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
    down: "M7.41 8.59 12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41z",
    call: "M6.62 10.79a15.05 15.05 0 0 0 6.59 6.59l2.2-2.2a1 1 0 0 1 1.02-.24c1.12.37 2.33.57 3.57.57a1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1.02z",
    newChat: "M20 2H4a2 2 0 0 0-2 2v18l4-4h14a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2zm-3 9h-4v4h-2v-4H7V9h4V5h2v4h4z",
  };
  function iconBtn(name, title, onclick) {
    return h("button", { class: "icon-btn", title: title, "aria-label": title, onclick: onclick }, svg(ICON[name]));
  }
  function toast(text) {
    if (!text) return;
    var t = h("div", { class: "toast", text: text });
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 3800);
  }
  function two(n) { return n < 10 ? "0" + n : "" + n; }
  function timeText(ms) {
    var d = new Date(ms), hr = d.getHours();
    return ((hr % 12) || 12) + ":" + two(d.getMinutes()) + (hr < 12 ? " am" : " pm");
  }
  function sameDay(a, b) { var x = new Date(a), y = new Date(b); return x.toDateString() === y.toDateString(); }
  function dayText(ms) {
    var now = Date.now();
    if (sameDay(ms, now)) return "Today";
    if (sameDay(ms, now - 86400000)) return "Yesterday";
    return new Date(ms).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: new Date(ms).getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
  }
  function listWhen(ms) {
    if (!ms) return "";
    if (sameDay(ms, Date.now())) return timeText(ms);
    if (sameDay(ms, Date.now() - 86400000)) return "Yesterday";
    return new Date(ms).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  }
  function seenText(ms) {
    var ago = Date.now() - ms;
    if (ago < 60000) return "just now";
    if (ago < 3600000) return Math.floor(ago / 60000) + " min ago";
    if (sameDay(ms, Date.now())) return "today at " + timeText(ms);
    if (sameDay(ms, Date.now() - 86400000)) return "yesterday at " + timeText(ms);
    return dayText(ms) + " at " + timeText(ms);
  }
  // The app's avatar colours, picked the app's way (Kotlin String.hashCode() and 0x7fffffff), so a person has the same colour on both.
  var COLOURS = ["#2563EB", "#16A34A", "#7C3AED", "#DB2777", "#EA580C", "#4F46E5", "#C026D3", "#CA8A04"];
  function hash(s) { var x = 0; for (var i = 0; i < s.length; i++) x = (x * 31 + s.charCodeAt(i)) | 0; return x & 0x7fffffff; }
  function initials(name, fallback) {
    // Like the app (ui/ChatExtras.kt initials): first + last word, or a one-word name's first two letters;
    // brackets, dots and emoji left out ("Kavi (test)" → KT).
    var parts = String(name || "").replace(/[\p{P}\p{S}]/gu, " ").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return (fallback || "?").slice(0, 2).toUpperCase();
    var lead = function (w, n) { return Array.from(w).slice(0, n).join(""); };
    return (parts.length === 1 ? lead(parts[0], 2) : lead(parts[0], 1) + lead(parts[parts.length - 1], 1)).toUpperCase();
  }
  function avatar(name, key, small, online) {
    return h("div", { class: "avatar" + (small ? " sm" : ""), style: "background:" + COLOURS[hash(key || name || "?") % COLOURS.length] },
      initials(name, key), online ? h("span", { class: "dot" }) : null);
  }
  function syncId(code) { code = String(code || "").replace(/-/g, ""); return code ? "SYNC-" + code.slice(0, 4) + "-" + code.slice(4) : ""; }
  function label(p) { return (p && p.name) || syncId(p && (p.shown || p.code)) || "Someone"; }
  function sized(url, w) { return /\/image\/upload\//.test(url) ? url.replace("/upload/", "/upload/w_" + w + ",c_limit,q_auto,f_auto/") : url; }
  function sizeText(b) { if (!b) return ""; if (b < 1024 * 1024) return Math.max(1, Math.round(b / 1024)) + " KB"; return (b / 1048576).toFixed(1) + " MB"; }
  var PLACE = /^📍 Location\nhttps:\/\/maps\.google\.com\/\?q=(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)(?:\n\n([\s\S]+))?$/;
  function place(text) {
    var m = PLACE.exec(String(text || "").trim());
    if (!m) return null;
    var lat = parseFloat(m[1]), lng = parseFloat(m[2]);
    return (lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180) ? { lat: lat, lng: lng, caption: (m[3] || "").trim() } : null;
  }
  // A battery sent from the app (user, 1 Jan 2027 — BatteryMessage there): an ordinary line, shown as a card.
  var BATT = /^🔋 (Battery|Your battery) (\d{1,3})%( · Charging)?(?:\n\n([\s\S]+))?$/;
  function battery(text) {
    var m = BATT.exec(String(text || "").trim());
    return m && +m[2] <= 100 ? { level: +m[2], charging: !!m[3], caption: (m[4] || "").trim(), yours: m[1] !== "Battery" } : null;
  }
  // A finished call (user, 1 Jan 2027 — mobileapi/talk_calls.py writes the line, CallLine in the app): shown as a card.
  var callLine = window.TalkCalls.line;
  function callWords(c, mine) { var t = window.TalkCalls.told(c, mine); return t.missed ? t.title : t.title + " · " + t.how; }
  function callCard(c, mine, again) {
    var t = window.TalkCalls.told(c, mine);
    return h("button", { class: "call-line" + (t.missed ? " missed" : ""), title: "Call back", onclick: again },
      h("span", { class: "ic" }, svg(ICON[c.video ? "video" : "call"])),
      h("span", null, h("b", { text: t.title }), h("br"), h("span", { class: "how", text: t.missed ? "Click to call back" : t.how })));
  }
  // "yours": the battery of the one who gets the message ("please charge it").
  function batteryWords(b, mine) { return (!b.yours ? "Battery " : mine ? "Their battery " : "Your battery ") + b.level + "%" + (b.charging ? " · Charging" : ""); }
  // What a message is, in words and an icon: [icon name or null, words].
  function kindOf(kind, gif, name) {
    if (gif) return ["gif", "GIF"];
    if (kind === "image") return ["image", "Photo"];
    if (kind === "video") return ["video", "Video"];
    if (kind === "audio") return ["audio", "Voice message"];
    if (kind === "file") return ["file", name || "Document"];
    return [null, ""];
  }
  function previewParts(m) {
    if (!m) return [null, "New chat"];
    var p = place(m.text);
    if (p) return ["pin", p.caption ? "Location · " + p.caption : "Location"];
    var b = battery(m.text);
    if (b) return ["battery", batteryWords(b, m.mine) + (b.caption ? " · " + b.caption : "")];
    var cl = callLine(m.text);
    if (cl) return [cl.video ? "video" : "call", callWords(cl, m.mine)];
    var md = m.media, k = md ? kindOf(md.kind, md.gif, md.name) : [null, ""];
    if (m.text) return [k[0], k[1] && k[0] !== "file" ? m.text : k[1] ? k[1] + " · " + m.text : m.text];
    return [k[0], k[1] || "New message"];
  }
  function preview(m) { return previewParts(m)[1]; }
  // A list row's last line: a small icon (for a photo, video, location…) and the words.
  function lastLine(prefix, m, words) {
    var pp = m ? previewParts(m) : [null, ""];
    return h("span", { class: "t" }, prefix || "", pp[0] ? h("span", { class: "ki" }, svg(ICON[pp[0]])) : null, words != null ? words : pp[1]);
  }
  function linkify(text) {
    var out = [], re = /(https?:\/\/[^\s<]+[^\s<.,;:!?)\]'"])/g, last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      out.push(h("a", { href: m[1], target: "_blank", rel: "noopener noreferrer" }, m[1]));
      last = m.index + m[1].length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }

  // ================================================================================================ the server
  function call(method, path, body, base) {
    var opts = { method: method, headers: {} };
    if (token) opts.headers["X-Talk-Web"] = token;
    var url = (base || API) + path;
    if (method === "GET" && body) {
      var q = new URLSearchParams();
      Object.keys(body).forEach(function (k) { if (body[k] != null) q.set(k, body[k]); });
      url += "?" + q.toString();
    } else if (body !== undefined && method !== "GET") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).catch(function () { throw new Error("No connection — check the internet and try again."); })
      .then(function (r) {
        return r.text().then(function (t) {
          var data = {};
          try { data = t ? JSON.parse(t) : {}; } catch (e) { /* not JSON */ }
          if (r.status === 401 && data.web_logged_out) { loggedOut(); throw new Error("This browser was logged out of Talk."); }
          if (!r.ok) throw new Error(data.error || (r.status >= 500 ? "Talk is having trouble. Please try again in a little while." : "Something went wrong. Please try again."));
          return data;
        });
      });
  }
  function keep(t) { token = t || ""; try { if (token) localStorage.setItem(KEY, token); else localStorage.removeItem(KEY); } catch (e) { /* private mode */ } }

  // ================================================================================================ linking
  var linkTimers = [];
  function clearLinkTimers() { linkTimers.forEach(function (t) { clearTimeout(t); clearInterval(t); }); linkTimers = []; }

  function showOff() {
    root.replaceChildren(h("div", { class: "link-page" }, h("div", { class: "link-card" }, h("div", { class: "steps" },
      h("h1", { text: "Talk is switched off right now" }), h("p", { class: "sub", text: "Please try again later." })))));
  }

  function showLink(note) {
    stopApp();
    clearLinkTimers();
    var canvas = h("canvas", { width: 232, height: 232, "aria-label": "QR code to link this browser" });
    var over = h("div", { class: "over hidden" });
    var code = h("div", { class: "code", text: "…" });
    var bar = h("i");
    var noteEl = h("p", { class: "note" + (note ? "" : " hidden"), style: "color:var(--danger)", text: note || "" });
    var card = h("div", { class: "link-card" },
      h("div", { class: "steps" },
        h("h1", { text: "Use Talk on this computer" }),
        h("p", { class: "sub", text: "Your Talk chats, groups and messages — right here in the browser." }),
        h("ol", null,
          h("li", null, "Open ", h("b", { text: "SyncUp" }), " on your phone and go to ", h("b", { text: "Talk" }), "."),
          h("li", null, "Tap ⋮ → ", h("b", { text: "Linked devices" }), " → ", h("b", { text: "Link a device" }), "."),
          h("li", null, "Scan this QR, or tap ", h("b", { text: "Enter code instead" }), " and type the code."),
          h("li", null, "Tap ", h("b", { text: "Approve" }), " on your phone.")),
        noteEl,
        h("p", { class: "note", text: "The code changes every 2 minutes and works once. Nobody can link without your phone saying yes." })),
      h("div", { class: "qr-side" }, h("div", { class: "qr-box" }, canvas, over), code, h("div", { class: "timer" }, bar)));
    root.replaceChildren(h("div", { class: "link-page" }, card));

    function fresh() {
      clearLinkTimers();
      over.classList.add("hidden");
      call("POST", "pair", {}, WEB).then(function (d) {
        if (d.token) keep(d.token);
        window.SyncQR.draw(canvas, d.qr);
        code.textContent = d.shown;
        var left = function () { return Math.max(0, d.expires_ms - Date.now()); };
        var tick = function () { bar.style.width = (100 * left() / d.life_ms) + "%"; };
        tick();
        linkTimers.push(setInterval(tick, 1000));
        linkTimers.push(setTimeout(fresh, left() + 300));
        poll();
      }).catch(function (e) {
        over.textContent = e.message;
        over.classList.remove("hidden");
        linkTimers.push(setTimeout(fresh, 15000));
      });
    }
    function poll() {
      linkTimers.push(setTimeout(function () {
        call("GET", "state", null, WEB).then(function (s) {
          if (s.state === "linked") { clearLinkTimers(); startApp(s); return; }
          if (s.state === "asked") { showAsked(); poll(); return; }
          if (s.state === "denied") { noteEl.textContent = "That wasn't approved on the phone. Here's a new code."; noteEl.classList.remove("hidden"); fresh(); return; }
          if (s.state === "expired" || s.state === "gone") { if (s.state === "gone") keep(""); fresh(); return; }
          poll();
        }).catch(function () { poll(); });
      }, 2000));
    }
    var asked = false;
    function showAsked() {
      if (asked) return;
      asked = true;
      card.replaceChildren(h("div", { class: "wait", style: "margin:0 auto" },
        h("div", { class: "phone" }, svg(ICON.phone)),
        h("h1", { text: "Approve on your phone" }),
        h("p", { class: "sub", text: "Your phone is asking whether to link this browser to your Talk. Tap Approve there." }),
        h("div", { class: "spinner" }),
        h("button", { class: "btn ghost", text: "Cancel", onclick: function () { showLink(); } })));
    }
    fresh();
  }

  // ================================================================================================ the app's state
  var S = null;           // everything about the linked Talk
  var timers = [];
  var relay = null;

  function stopApp() {
    timers.forEach(function (t) { clearInterval(t); clearTimeout(t); });
    timers = [];
    calls.stop();
    if (relay) { relay.stop(); relay = null; }
    S = null;
    document.title = "SyncUp Talk";
  }

  function loggedOut() {
    if (!S) return;
    keep("");
    stopApp();
    showLink("This browser was logged out of Talk.");
  }

  function startApp(state) {
    stopApp();
    S = {
      me: state.me, canFind: !!state.can_find, link: state.link, stay: state.stay_days, browser: state.browser,
      chats: [], requests: [], groups: [], groupUnread: 0, loaded: false,
      open: null, thread: null, query: "", found: null, online: {},
      // SyncUp Support (the chat with admin) among the chats, like the phone: signed in, not an agent, chat on.
      support: !!state.support, sup: null, agentsOn: false,
      // Locked chats (user, 12 Dec 2026): out of the list until opened with the Talk chat PIN; [lockView] = showing them.
      lockOpen: false, lockView: false, hiddenAt: 0,
    };
    buildApp();
    refreshList();
    timers.push(setInterval(function () { if (!document.hidden) refreshList(); }, 15000));
    timers.push(setInterval(function () { if (!document.hidden && S.thread) S.thread.poll(); }, 4000));
    timers.push(setInterval(checkOnline, 12000));
    relay = startRelay();
    document.addEventListener("visibilitychange", onVisible);
  }
  function onVisible() {
    if (!S) return;
    if (document.hidden) { S.hiddenAt = Date.now(); return; }
    // Away for over a minute: the locked chats close again.
    if (S.lockOpen && S.hiddenAt && Date.now() - S.hiddenAt > 60000) relock();
    S.hiddenAt = 0;
    refreshList();
    if (S.thread) S.thread.poll();
  }

  var listSoon = null;
  function refreshSoon() { clearTimeout(listSoon); listSoon = setTimeout(refreshList, 500); }

  function refreshList() {
    if (!S) return Promise.resolve();
    var a = call("GET", "pesu/chats").then(function (d) {
      if (!S) return;
      S.chats = d.chats || []; S.requests = d.requests || []; S.groupUnread = d.group_unread || 0;
      if (d.me) S.me = d.me;
      S.canFind = !!d.can_find;
    });
    var b = S.me && S.me.account ? call("GET", "pesu/groups").then(function (d) { if (S) S.groups = d.groups || []; }).catch(function () { }) : Promise.resolve();
    var c = S.support ? call("GET", "chat/unread").then(function (d) {
      if (!S) return;
      var before = S.sup;
      S.sup = { count: d.count || 0, last: d.last || null };
      // A new reply from SyncUp Support: tell the person (as for chats), unless it's open and showing.
      if (before && S.sup.count > before.count && S.sup.last && S.sup.last.sender === "admin") notifySupport(S.sup.last);
    }).catch(function () { }) : Promise.resolve();
    return Promise.all([a, b, c]).then(function () { if (S) { S.loaded = true; drawList(); } }).catch(function (e) { toast(e.message); });
  }

  // ================================================================================================ the page
  var el = {};
  function buildApp() {
    el.list = h("div", { class: "list" });
    el.search = h("input", { type: "search", placeholder: "Search chats and messages", "aria-label": "Search", oninput: onSearch });
    el.notify = h("div", { class: "banner hidden" }, h("span", { class: "bi" }, svg(ICON.bell)), h("span", { class: "grow", text: "Get a notification when a message comes while this tab is in the background." }),
      h("button", { class: "btn", text: "Turn on", onclick: askNotify }), iconBtn("close", "Not now", function () { el.notify.classList.add("hidden"); }));
    if (window.Notification && Notification.permission === "default") el.notify.classList.remove("hidden");
    el.side = h("aside", { class: "side" },
      h("div", { class: "side-head" }, avatar(S.me && S.me.name, S.me && S.me.code, true), h("div", { class: "title", text: "Talk" }),
        iconBtn("newChat", "New chat", newChat), iconBtn("more", "More", sideMenu)),
      el.notify,
      h("div", { class: "search" }, svg(ICON.search), el.search),
      el.list,
      h("div", { class: "side-foot" }, h("span", { class: "grow", text: "Linked to your phone · " + (S.stay ? "stays linked " + S.stay + " day" + (S.stay === 1 ? "" : "s") + " without use" : "stays linked until you log out") }),
        h("button", { class: "btn ghost with-ic", onclick: logOut }, svg(ICON.logout), "Log out")));
    el.main = h("main", { class: "main" });
    el.app = h("div", { class: "app" }, el.side, el.main);
    root.replaceChildren(el.app);
    drawEmpty();
  }

  function drawEmpty() {
    el.app.classList.remove("open");
    el.main.replaceChildren(h("div", { class: "empty" }, h("div", { class: "big" }, svg(ICON.chat)),
      h("h2", { text: "SyncUp Talk" }), h("p", { text: "Pick a chat on the left, or start a new one." }),
      h("p", { class: "note", text: "Your messages stay on your Talk — this browser is linked to your phone." })));
  }

  function sideMenu(ev) {
    var at = ev.currentTarget;
    menu(at, [
      ["New chat", newChat, false, "newChat"],
      window.Notification && Notification.permission !== "granted" ? ["Turn on notifications", askNotify, false, "bell"] : null,
      ["Theme", function () { setTimeout(function () { themeMenu(at); }, 0); }, false, "theme"],
      ["Log out of this browser", logOut, true, "logout"],
    ]);
  }

  // System, Light or Dark: a tick on the one in use.
  function themeMenu(at) {
    var now = themeNow();
    menu(at, [["system", "System default"], ["light", "Light"], ["dark", "Dark"]].map(function (o) {
      return [o[1], function () {
        try { if (o[0] === "system") localStorage.removeItem(THEME_KEY); else localStorage.setItem(THEME_KEY, o[0]); } catch (e) { /* private mode */ }
        applyTheme(o[0]);
      }, false, now === o[0] ? "tick" : null];
    }));
  }

  function askNotify() {
    if (!window.Notification) return toast("This browser can't show notifications.");
    Notification.requestPermission().then(function (p) {
      el.notify.classList.add("hidden");
      toast(p === "granted" ? "Notifications are on." : "Notifications stay off. You can allow them in the browser's site settings.");
    });
  }

  function logOut() {
    confirmBox("Log out of Talk on this browser?", "Your chats stay on your phone. To use Talk here again, link it with your phone.", "Log out", function () {
      call("POST", "logout", {}, WEB).catch(function () { }).then(function () { keep(""); stopApp(); showLink(); });
    });
  }

  // ---------------------------------------------------------------------------------------------- the list
  function unreadTotal() {
    if (!S) return 0;
    return S.chats.reduce(function (n, c) { return n + (c.unread || 0); }, 0) + S.requests.length + S.groupUnread + ((S.sup && S.sup.count) || 0);
  }

  function drawList() {
    if (!S) return;
    var n = unreadTotal();
    document.title = (n ? "(" + n + ") " : "") + "SyncUp Talk";
    if (S.found) return drawFound();
    if (S.lockView) return drawLocked();
    var rows = [];
    var locked = S.chats.filter(function (c) { return c.locked; });
    // "Locked chats": one row on top, no names or counts (user chose: shown on the web, opened with the same PIN).
    if (locked.length) rows.push(h("div", { class: "row locked-row", onclick: openLocked },
      h("div", { class: "avatar lock" }, svg(ICON.lock)),
      h("div", { class: "mid" }, h("div", { class: "top" }, h("span", { class: "name", text: "Locked chats" })),
        h("div", { class: "last" }, h("span", { class: "t", text: locked.some(function (c) { return c.unread; }) ? "New messages" : "Open with your Talk chat PIN" }),
          locked.some(function (c) { return c.unread; }) ? h("span", { class: "badge dot-badge" }) : null))));
    if (S.requests.length) {
      rows.push(h("div", { class: "section", text: "Requests" }));
      S.requests.forEach(function (c) { rows.push(chatRow(c, true)); });
    }
    var items = S.chats.filter(function (c) { return !c.locked; }).map(function (c) { return { at: c.at_ms, row: function () { return chatRow(c); } }; })
      .concat(S.groups.map(function (g) { return { at: g.at_ms, row: function () { return groupRow(g); } }; }))
      .concat(S.support ? [{ at: (S.sup && S.sup.last && S.sup.last.at_ms) || 0, row: supportRow }] : [])
      .sort(function (a, b) { return b.at - a.at; });
    if (S.requests.length && items.length) rows.push(h("div", { class: "section", text: "Chats" }));
    items.forEach(function (i) { rows.push(i.row()); });
    if (!items.length && !S.requests.length) rows.push(h("div", { class: "empty", style: "padding:40px 20px" }, h("p", { text: S.loaded ? "No chats yet." : "Loading…" }),
      S.loaded ? h("button", { class: "btn", text: "Start a chat", onclick: newChat }) : null));
    el.list.replaceChildren.apply(el.list, rows);
  }

  function drawLocked() {
    var rows = [h("div", { class: "section locked-head" },
      h("button", { class: "icon-btn", title: "Back to all chats", onclick: function () { S.lockView = false; drawList(); } }, svg(ICON.back)),
      h("span", { class: "grow", text: "Locked chats" }),
      h("button", { class: "btn ghost with-ic", onclick: relock }, svg(ICON.lock), "Lock"))];
    var list = S.chats.filter(function (c) { return c.locked; });
    list.forEach(function (c) { rows.push(chatRow(c)); });
    if (!list.length) rows.push(h("div", { class: "empty", style: "padding:30px" }, h("p", { text: "No locked chats." })));
    el.list.replaceChildren.apply(el.list, rows);
  }
  function relock() {
    if (!S) return;
    S.lockOpen = false; S.lockView = false;
    if (S.thread && S.thread.type === "chat" && S.thread.chat && S.thread.chat.locked) { S.thread.close(); S.thread = null; S.open = null; drawEmpty(); }
    drawList();
  }
  // The Talk chat PIN (set on the phone: Talk settings, then Locked chats). [then]: what to do once it's right.
  // The Talk chat PIN: 4 numbers in 4 boxes, like SyncUp's own PIN on the phone. The number is never shown — each
  // box shows "*". One hidden input under the boxes does the typing (paste and Backspace just work); it checks itself
  // once the 4th number is in.
  function pinBoxes(onFull) {
    var boxes = [0, 1, 2, 3].map(function () { return h("span", { class: "pin-box" }); });
    var input = h("input", { type: "password", inputmode: "numeric", pattern: "[0-9]*", autocomplete: "off", maxlength: 4,
      class: "pin-hidden", "aria-label": "4-digit PIN" });
    var wrap = h("div", { class: "pin-boxes" }, boxes, input);
    function paint() {
      var v = input.value, focused = document.activeElement === input;
      boxes.forEach(function (b, i) {
        b.textContent = i < v.length ? "*" : "";
        b.classList.toggle("on", focused && i === Math.min(v.length, 3) && !wrap.classList.contains("bad"));
      });
    }
    input.addEventListener("input", function () {
      var v = input.value.replace(/\D/g, "").slice(0, 4);
      if (v !== input.value) input.value = v;
      wrap.classList.remove("bad");
      paint();
      if (v.length === 4) onFull(v);
    });
    input.addEventListener("focus", paint);
    input.addEventListener("blur", paint);
    wrap.addEventListener("click", function () { input.focus(); });
    return {
      el: wrap,
      focus: function () { setTimeout(function () { input.focus(); paint(); }, 50); },
      wrong: function () { input.value = ""; wrap.classList.add("bad"); paint(); input.focus(); },
      value: function () { return input.value; },
    };
  }
  // A SYNC code: one box for each letter, like the app (ui/CodeInput.kt; user, 1 Jan 2027). Only what comes after SYNC-
  // is typed. Pasting the whole code ("SYNC-ABCD-EFGH"), or a message or link with it, fills every box; a click on a
  // box puts that letter right.
  function codeClean(t) { return String(t || "").toUpperCase().replace(/[^A-Z0-9]/g, ""); }
  function codeIn(text, len) {
    text = String(text || "");
    var half = "([A-Z0-9]{" + len / 2 + "})";
    var m = new RegExp("SYNC-" + half + "-?" + half + "(?![A-Z0-9])", "i").exec(text);
    if (m) return (m[1] + m[2]).toUpperCase();
    m = new RegExp("(?:/go/[a-z]+/|syncup://[a-z]+/)([A-Z0-9]{" + len + "})(?![A-Z0-9])", "i").exec(text);
    if (m) return m[1].toUpperCase();
    var c = codeClean(text);
    if (c.length === len + 4 && c.indexOf("SYNC") === 0) c = c.slice(4);
    return c.length === len ? c : "";
  }
  function codeBoxes(len, onEnter) {
    var boxes = [], row = [], last = "";
    for (var i = 0; i < len; i++) {
      if (i === len / 2) row.push(h("span", { class: "code-dash" }));
      boxes.push(h("span", { class: "pin-box code-box" }));
      row.push(boxes[i]);
    }
    var input = h("input", { type: "text", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", class: "pin-hidden",
      "aria-label": "SYNC ID: " + len + " letters and numbers, without SYNC" });
    var wrap = h("div", { class: "pin-boxes code-boxes" }, row, input);
    function paint() {
      var v = input.value, on = document.activeElement === input, at = input.selectionStart;
      boxes.forEach(function (b, n) { b.textContent = v.charAt(n); b.classList.toggle("on", on && n === at); });
    }
    function set(v, at) { input.value = last = v; input.setSelectionRange(at, at); paint(); }
    input.addEventListener("input", function () {
      var at = codeClean(input.value.slice(0, input.selectionStart)).length, v = codeClean(input.value);
      // Full already: a letter typed in the middle takes the place of the one in that box.
      var over = v.length - len;
      if (over > 0) v = (v.slice(0, at) + v.slice(at + over)).slice(0, len);
      if (v === "SYNC" && last === "SYN") v = "";  // typed out of habit: it's already there
      set(v, Math.min(at, v.length));
    });
    input.addEventListener("paste", function (ev) {
      var whole = codeIn(ev.clipboardData && ev.clipboardData.getData("text"), len);
      if (!whole) return;
      ev.preventDefault();
      set(whole, len);
    });
    input.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); onEnter(); } });
    ["focus", "blur", "keyup"].forEach(function (k) { input.addEventListener(k, paint); });
    wrap.addEventListener("click", function (ev) {
      // The input lies over the boxes: which one was clicked comes from where.
      var n = boxes.findIndex(function (b) { var r = b.getBoundingClientRect(); return ev.clientX >= r.left - 4 && ev.clientX <= r.right + 4; });
      input.focus();
      if (n >= 0 && n < input.value.length) input.setSelectionRange(n, n + 1);
      else input.setSelectionRange(input.value.length, input.value.length);
      paint();
    });
    return { el: wrap, focus: function () { setTimeout(function () { input.focus(); paint(); }, 50); }, value: function () { return input.value; } };
  }
  function askPin(then) {
    if (S.lockOpen) return then();
    var busy = false, closer = null, err = h("div", { class: "pin-err" });
    var check = function (pin) {
      if (busy) return;
      busy = true;
      call("POST", "pesu/lock/check", { pin: pin }).then(function () { busy = false; closer(); S.lockOpen = true; then(); })
        .catch(function (e) { busy = false; err.textContent = e.message; pin4.wrong(); });
    };
    var pin4 = pinBoxes(function (v) { err.textContent = ""; check(v); });
    closer = dialog("Locked chats", "Enter your 4-digit Talk chat PIN. Forgot it? Reset it on your phone: Talk settings, then Locked chats.",
      h("div", null, pin4.el, err), "Open", function () {
        var v = pin4.value();
        if (v.length !== 4) { err.textContent = "Enter all 4 numbers."; return pin4.focus(); }
        check(v);
      });
    pin4.focus();
  }
  function openLocked() { askPin(function () { S.lockView = true; drawList(); }); }

  function chatRow(c, request) {
    var on = S.open && S.open.type === "chat" && S.open.id === c.id;
    var peer = c.peer || {};
    var line = request ? lastLine("Wants to chat: ", c.last)
      : c.blocked ? lastLine("", null, "Blocked")
      : c.reacted ? lastLine("", null, (c.reacted.code === peer.code ? label(peer) : "You") + " reacted " + c.reacted.emoji + (c.reacted.text ? " to \u201c" + c.reacted.text + "\u201d" : ""))
      : lastLine(c.last && c.last.mine ? "You: " : "", c.last);
    return h("div", { class: "row" + (on ? " on" : ""), onclick: function () { openChat("chat", c.id); } },
      avatar(label(peer), peer.code, false, S.online[peer.code]),
      h("div", { class: "mid" },
        h("div", { class: "top" }, h("span", { class: "name", text: label(peer) }), h("span", { class: "when", text: listWhen(c.at_ms) })),
        h("div", { class: "last" }, line, c.unread ? h("span", { class: "badge", text: c.unread }) : null)));
  }

  function supportAvatar(small) {
    return h("div", { class: "avatar support" + (small ? " sm" : "") }, svg(ICON.support), S.agentsOn ? h("span", { class: "dot" }) : null);
  }
  function supportRow() {
    var on = S.open && S.open.type === "support", sup = S.sup || {}, last = sup.last, unread = sup.count || 0;
    var line = !last ? lastLine("", null, "Ask us anything — we'll reply here")
      : lastLine(last.sender === "user" ? "You: " : "", last.image ? { media: { kind: "image" }, text: last.body } : { text: last.body, mine: last.sender === "user" });
    return h("div", { class: "row" + (on ? " on" : ""), onclick: function () { openChat("support", 0); } },
      supportAvatar(false),
      h("div", { class: "mid" },
        h("div", { class: "top" }, h("span", { class: "name sup" + (unread ? " strong" : "") }, "SyncUp Support"),
          h("span", { class: "verified", title: "Official" }, svg(ICON.verified)), h("span", { class: "when", text: last ? listWhen(last.at_ms) : "" })),
        h("div", { class: "last" }, line, unread ? h("span", { class: "badge", text: unread > 99 ? "99+" : unread }) : null)));
  }

  function groupRow(g) {
    var on = S.open && S.open.type === "group" && S.open.id === g.id;
    var line = g.last ? lastLine((g.last.mine ? "You" : (g.last.from && g.last.from.name) || "Someone") + ": ", g.last)
      : lastLine("", null, g.members ? g.on_talk + " of " + g.members + " on Talk" : g.on_talk + " on Talk");
    return h("div", { class: "row" + (on ? " on" : ""), onclick: function () { openChat("group", g.id); } },
      avatar(g.name, "g" + g.id),
      h("div", { class: "mid" },
        h("div", { class: "top" }, h("span", { class: "name", text: g.name }), g.muted ? h("span", { class: "muted-ic", title: "Muted" }, svg(ICON.bellOff)) : null,
          h("span", { class: "when", text: listWhen(g.at_ms) })),
        h("div", { class: "last" }, line, g.unread ? h("span", { class: "badge", text: g.unread }) : null)));
  }

  var searchWait = null;
  function onSearch() {
    clearTimeout(searchWait);
    var q = el.search.value.trim();
    if (q.length < 2) { S.found = null; drawList(); return; }
    searchWait = setTimeout(function () {
      call("GET", "pesu/search", { q: q, locked: S.lockOpen ? 1 : undefined }).then(function (d) { if (S && el.search.value.trim() === q) { S.found = d; drawList(); } }).catch(function (e) { toast(e.message); });
    }, 350);
  }

  function drawFound() {
    var f = S.found, rows = [];
    if ((f.chats || []).length) { rows.push(h("div", { class: "section", text: "Chats" })); f.chats.forEach(function (c) { rows.push(chatRow(c)); }); }
    if ((f.groups || []).length) { rows.push(h("div", { class: "section", text: "Groups" })); f.groups.forEach(function (g) { rows.push(groupRow(g)); }); }
    if ((f.messages || []).length) {
      rows.push(h("div", { class: "section", text: "Messages" }));
      f.messages.forEach(function (m) {
        rows.push(h("div", { class: "row", onclick: function () { openChat(m.group ? "group" : "chat", m.group || m.chat, m.id); } },
          avatar(m.title, m.group ? "g" + m.group : m.title, true),
          h("div", { class: "mid" }, h("div", { class: "top" }, h("span", { class: "name", text: m.title }), h("span", { class: "when", text: listWhen(m.at_ms) })),
            h("div", { class: "last" }, lastLine(m.mine ? "You: " : m.from_name ? m.from_name + ": " : "", { text: m.text, media: m.kind ? { kind: m.kind, name: m.name } : null })))));
      });
    }
    if (!rows.length) rows.push(h("div", { class: "empty", style: "padding:30px" }, h("p", { text: "Nothing found." })));
    el.list.replaceChildren.apply(el.list, rows);
  }

  function newChat() {
    var byFind = false, closer = null;
    var code = codeBoxes(8, function () { go(closer); });
    // S Y N C in boxes of their own: only to read (user, 1 Jan 2027).
    var sync = h("div", { class: "sync-boxes", role: "img", "aria-label": "SYNC" });
    "SYNC".split("").forEach(function (c) { sync.appendChild(h("i", { text: c })); });
    var codePart = h("div", null, sync, code.el);
    var input = h("input", { type: "text", class: "hidden", placeholder: "name@example.com or 98765 43210", autocomplete: "off" });
    // No message here (user, 12 Dec 2026): find them, the chat opens, write there. They hear nothing until the first message.
    function go(close) {
      var q = input.value.trim(), id = code.value();
      if (byFind ? !q : id.length !== 8) { toast(byFind ? "Type their email or phone number." : "Fill all 8 boxes with their SYNC ID."); return show(byFind); }
      (byFind ? call("POST", "pesu/find", { q: q }) : call("POST", "pesu/chats/start", { to: id }))
        .then(function (d) { close(); refreshList().then(function () { if (d.chat) openChat("chat", d.chat.id); }); }).catch(function (e) { toast(e.message); });
    }
    var tabs = [["SYNC ID", false], ["Email or phone", true]].map(function (t) {
      return h("button", { type: "button", class: "seg-btn", text: t[0], onclick: function () { show(t[1]); } });
    });
    function show(find) {
      byFind = find;
      tabs[0].classList.toggle("on", !find); tabs[1].classList.toggle("on", find);
      codePart.classList.toggle("hidden", find); input.classList.toggle("hidden", !find);
      if (find) setTimeout(function () { input.focus(); }, 50); else code.focus();
    }
    closer = dialog("New chat", "The chat opens; they see it when you send your first message.",
      h("div", null, S.canFind ? h("div", { class: "seg" }, tabs) : null, codePart, input), "Open chat", go);
    input.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); go(closer); } });
    show(false);
  }

  // ---------------------------------------------------------------------------------------------- a chat
  function openChat(type, id, jumpTo) {
    if (!S) return;
    var lc = type === "chat" && S.chats.find(function (x) { return x.id === id && x.locked; });
    if (lc && !S.lockOpen) return askPin(function () { S.lockView = true; openChat(type, id, jumpTo); });
    if (S.thread) S.thread.close();
    S.open = { type: type, id: id };
    S.thread = type === "support" ? new SupportThread() : new Thread(type, id);
    el.app.classList.add("open");
    drawList();
    S.thread.load().then(function () { if (jumpTo) S.thread && S.thread.jump(jumpTo); });
  }

  function Thread(type, id) {
    this.type = type; this.id = id;
    this.messages = []; this.pending = []; this.upto = 0; this.hasMore = false; this.loaded = false;
    this.chat = null; this.group = null; this.members = []; this.meAccount = 0; this.blocked = [];
    this.replyTo = null; this.typing = null; this.online = false; this.wentAt = 0; this.closed = false;
    this.found = []; this.foundAt = 0; this.sendingTyping = 0;
    this.build();
  }
  var T = Thread.prototype;

  T.url = function (tail) { return (this.type === "chat" ? "pesu/chats/" : "pesu/groups/") + this.id + (tail || ""); };
  T.close = function () { this.closed = true; this.stopTyping(); };
  T.mine = function (m) { return this.type === "chat" ? !!m.mine : !!(m.mine || (m.from && S && S.me && m.from.code === S.me.code)); };
  T.title = function () {
    if (this.type === "chat") return label(this.chat && this.chat.peer);
    return (this.group && this.group.name) || "Group";
  };

  T.take = function (d) {
    if (this.type === "chat") {
      if (d.chat) {
        var pr = Math.max((d.chat.peer_read || 0), (this.chat && this.chat.peer_read) || 0), was = this.chat && this.chat.call;
        this.chat = d.chat; this.chat.peer_read = pr;
        if (!d.chat.call && was) this.chat.call = was;  // whether they can be called comes with the whole page only
      }
    } else {
      if (d.group) this.group = d.group;
      if (d.members) this.members = d.members;
      if (d.me) this.meAccount = d.me;
      if (d.blocked_codes) this.blocked = d.blocked_codes;
    }
  };

  T.add = function (list) {
    var self = this, have = {};
    this.messages.forEach(function (m) { have[m.id] = true; });
    var fresh = (list || []).filter(function (m) { return !have[m.id]; });
    if (!fresh.length) return false;
    fresh.forEach(function (m) {
      if (self.mine(m) && !m.media) {
        var i = self.pending.findIndex(function (p) { return !p.failed && p.text === (m.text || "").trim(); });
        if (i >= 0) self.pending.splice(i, 1);
      }
      if (!self.mine(m) && self.typing) self.typing = null;
    });
    countNew(this, fresh, function (m) { return !self.mine(m); });
    this.messages = this.messages.concat(fresh).sort(function (a, b) { return a.id - b.id; });
    fresh.forEach(function (m) { if (m.id > self.upto) self.upto = m.id; });
    return true;
  };

  T.load = function () {
    var self = this;
    return call("GET", this.url()).then(function (d) {
      if (self.closed) return;
      self.take(d);
      self.add(d.messages);
      self.hasMore = d.has_more;
      self.loaded = true;
      self.draw();
      self.scrollEnd();
      refreshSoon();  // read now: the list's count follows
    }).catch(function (e) { if (!self.closed) { self.msgs.replaceChildren(h("div", { class: "empty" }, h("p", { text: e.message }))); } });
  };

  T.poll = function () {
    var self = this;
    if (!this.loaded || this.closed || this.polling) return;
    this.polling = true;
    // Every 8th time (~30 s) the newest page again, not only what's new: reactions, edits and deletes of earlier
    // messages show even when SyncUp Live isn't reachable.
    var whole = (this.polls = (this.polls || 0) + 1) % 8 === 0 && this.messages.length;
    call("GET", this.url(), whole ? null : { after: this.upto || 0 }).then(function (d) {
      if (self.closed) return;
      if (whole) {
        var page = d.messages || [], from = page.length ? page[0].id : self.upto + 1;
        var before = JSON.stringify(self.messages.filter(function (m) { return m.id >= from; }));
        self.messages = self.messages.filter(function (m) { return m.id < from; });
        self.take(d); self.add(page);
        if (JSON.stringify(self.messages.filter(function (m) { return m.id >= from; })) !== before) { var e = self.atEnd(); self.draw(); if (e) self.scrollEnd(); }
        return;
      }
      if (self.closed) return;
      var before = JSON.stringify([self.chat && self.chat.peer_read, self.chat && self.chat.peer_battery, self.chat && self.chat.state, self.members.map(function (m) { return m.read; })]);
      self.take(d);
      var changed = self.add(d.messages);
      var after = JSON.stringify([self.chat && self.chat.peer_read, self.chat && self.chat.peer_battery, self.chat && self.chat.state, self.members.map(function (m) { return m.read; })]);
      if (changed || before !== after) { var end = self.atEnd(); self.draw(); if (end) self.scrollEnd(); }
      if (changed) refreshSoon();
    }).catch(function () { }).then(function () { self.polling = false; });
  };

  T.loadOlder = function () {
    var self = this;
    if (!this.hasMore || this.loadingOlder || !this.messages.length) return;
    this.loadingOlder = true;
    var first = this.messages[0].id, box = this.msgs, h0 = box.scrollHeight;
    call("GET", this.url(), { before: first }).then(function (d) {
      if (self.closed) return;
      self.add(d.messages);
      self.hasMore = d.has_more;
      self.draw();
      box.scrollTop = box.scrollHeight - h0;
    }).catch(function (e) { toast(e.message); }).then(function () { self.loadingOlder = false; });
  };

  T.jump = function (mid) {
    var self = this;
    var go = function () {
      var b = self.msgs.querySelector('[data-id="' + mid + '"] .bubble');
      if (!b) return toast("That message isn't there any more.");
      b.scrollIntoView({ block: "center" });
      b.classList.remove("flash"); void b.offsetWidth; b.classList.add("flash");
    };
    if (this.messages.some(function (m) { return m.id === mid; })) return go();
    call("GET", this.url(), { from_id: mid }).then(function (d) {
      self.messages = []; self.add(d.messages); self.hasMore = d.has_more; self.draw(); go();
    }).catch(function (e) { toast(e.message); });
  };

  T.atEnd = function () { var b = this.msgs; return b.scrollHeight - b.scrollTop - b.clientHeight < 120; };
  T.scrollEnd = function () { var b = this.msgs; b.scrollTop = b.scrollHeight; this.stuck = true; this.newCount = 0; showDown(this); };

  // Stays at the bottom (user, 13 Dec 2026): at the end, new messages — and the pictures / GIFs that finish loading
  // after them, or the box getting shorter (emoji panel, a reply) — keep it there. Scrolled up to read, nothing pulls
  // you down: a round ↓ button shows instead, with how many new messages came.
  function stickToEnd(t) {
    var box = t.msgs;
    t.stuck = true; t.newCount = 0;
    t.downBtn = h("button", { class: "jump-down hidden", title: "Go to the newest", "aria-label": "Go to the newest", onclick: function () { t.scrollEnd(); } },
      svg(ICON.down), h("span", { class: "badge hidden" }));
    t.downWrap = h("div", { class: "jump-wrap" }, t.downBtn);
    box.addEventListener("scroll", function () {
      t.stuck = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
      if (t.stuck) t.newCount = 0;
      showDown(t);
    });
    var again = function () { if (t.stuck && !t.closed) box.scrollTop = box.scrollHeight; };
    ["load", "loadedmetadata", "loadeddata"].forEach(function (e) { box.addEventListener(e, again, true); });
    if (window.ResizeObserver) new ResizeObserver(again).observe(box);
  }
  function showDown(t) {
    if (!t.downBtn) return;
    t.downBtn.classList.toggle("hidden", !!t.stuck);
    var b = t.downBtn.lastChild;
    b.textContent = t.newCount > 99 ? "99+" : String(t.newCount || 0);
    b.classList.toggle("hidden", !t.newCount);
  }
  // New messages from the others while scrolled up: counted on the ↓ button (older pages loading don't count).
  function countNew(t, fresh, theirs) {
    if (!t.loaded || t.stuck) return;
    var n = fresh.filter(function (m) { return m.id > t.upto && theirs(m); }).length;
    if (n) { t.newCount = (t.newCount || 0) + n; showDown(t); }
  }

  // ---- drawing
  T.build = function () {
    var self = this;
    this.head = h("div", { class: "chat-head" });
    this.findbar = h("div", { class: "findbar hidden" });
    this.msgs = h("div", { class: "msgs", onscroll: function () { if (self.msgs.scrollTop < 80) self.loadOlder(); } });
    stickToEnd(this);
    this.bottom = h("div");
    el.main.replaceChildren(this.head, this.findbar, this.msgs, this.bottom);
    this.msgs.replaceChildren(h("div", { class: "spinner" }));
    this.drawHead();
  };

  T.subtitle = function () {
    if (this.typing && this.typing.until > Date.now()) {
      var who = this.type === "group" ? (this.memberName(this.typing.account) || "Someone") + " is " : "";
      return { text: who + (this.typing.what === "recording" ? "recording a voice note…" : "typing…"), hi: true };
    }
    if (this.type === "group") {
      var on = this.members.filter(function (m) { return m.on_talk; }).length;
      return { text: on + " of " + this.members.length + " on Talk" };
    }
    var peer = (this.chat && this.chat.peer) || {};
    var seen = Math.max(peer.last_seen_ms || 0, this.wentAt);
    if (this.online) return { text: "Online" + (peer.name ? " · " + syncId(peer.shown || peer.code) : "") };
    if (seen) return { text: "Last seen " + seenText(seen) };
    return { text: peer.name ? syncId(peer.shown || peer.code) : "" };
  };

  T.memberName = function (account) {
    var m = this.members.find(function (x) { return x.account === account; });
    return m && m.name;
  };

  T.drawHead = function () {
    var self = this, sub = this.subtitle();
    var peer = this.type === "chat" ? ((this.chat && this.chat.peer) || {}) : null;
    this.head.replaceChildren(
      h("button", { class: "icon-btn back", title: "Back", onclick: function () { self.close(); S.thread = null; S.open = null; drawEmpty(); drawList(); } }, svg(ICON.back)),
      h("div", { class: "who", onclick: function () { self.info(); } },
        peer ? avatar(label(peer), peer.code, true, this.online) : avatar(this.title(), "g" + this.id, true),
        h("div", { style: "min-width:0" }, h("div", { class: "n", text: this.title() }), sub.text ? h("div", { class: "s" + (sub.hi ? " hi" : ""), text: sub.text }) : null)),
      this.callBtn("call", "Voice call", false), this.callBtn("video", "Video call", true),
      this.loaded ? iconBtn("search", "Search this chat", function () { self.openFind(); }) : null,
      this.loaded ? iconBtn("more", "More", function (ev) { self.chatMenu(ev); }) : null);
  };
  // The call buttons (calls.js): only between two people; greyed when this person can't be called now, with the
  // reason when clicked.
  T.callBtn = function (icon, title, video) {
    var self = this, c = this.type === "chat" && this.loaded && this.chat;
    if (!c || !(S.me && S.me.calls) || c.state !== "open") return null;
    var b = iconBtn(icon, title, function () { self.ring(video); });
    if (c.call && !c.call.ok) b.classList.add("dim");
    return b;
  };
  T.ring = function (video) {
    var c = this.chat;
    if (this.type !== "chat" || !c) return;
    if (!(S.me && S.me.calls)) return toast("Calls are switched off right now.");
    if (c.call && !c.call.ok) return toast(c.call.why);
    calls.start("pesu/chats/" + this.id + "/call", c.peer, video);
  };

  // Drawn without flicker (user, 13 Dec 2026): a message that didn't change keeps its element, so pictures don't
  // reload, GIFs and players keep playing and an open menu stays; only what's new or changed goes in, in place.
  T.draw = function () {
    if (this.closed) return;
    this.drawHead();
    var self = this, out = [], lastDay = 0, lastFrom = null;
    var old = this.rowCache || {}, cache = this.rowCache = {}, peerRead = (this.chat && this.chat.peer_read) || 0;
    function kept(key, sig, make) {
      var c = old[key], el = c && c.sig === sig ? c.el : make();
      cache[key] = { sig: sig, el: el };
      return el;
    }
    if (this.hasMore) out.push(kept("more", "", function () { return h("div", { class: "day", text: "Scroll up for older messages" }); }));
    this.messages.forEach(function (m) {
      if (!lastDay || !sameDay(lastDay, m.at_ms)) {
        var dt = dayText(m.at_ms);
        out.push(kept("day:" + new Date(m.at_ms).toDateString(), dt, function () { return h("div", { class: "day", text: dt }); }));
        lastFrom = null;
      }
      lastDay = m.at_ms;
      var from = lastFrom;
      out.push(kept("m:" + m.id, JSON.stringify(m) + "|" + (m.id <= peerRead) + "|" + from, function () { return self.row(m, from); }));
      lastFrom = self.mine(m) ? "me" : (m.from && m.from.account) || "them";
    });
    this.pending.forEach(function (p) {
      out.push(h("div", { class: "msg mine " + (p.failed ? "failed" : "pending"), title: p.failed ? "Not sent — click to try again" : "", onclick: p.failed ? function () { self.retry(p); } : null },
        h("div", { class: "bubble" }, p.text, p.failed
          ? h("span", { class: "meta" }, svg(ICON.alert), "Not sent · click to retry")
          : h("span", { class: "meta", title: "Sending" }, svg(ICON.clock)))));
    });
    if (this.typing && this.typing.until > Date.now()) out.push(h("div", { class: "typing", text: this.subtitle().text }));
    out.push(this.downWrap);
    patchKids(this.msgs, out);
    if (this.stuck) this.msgs.scrollTop = this.msgs.scrollHeight;
    showDown(this);
    this.drawBottom();
  };

  // [parent]'s children become [want], touching only what differs: an element in both stays where it is (never taken
  // out and put back, which would stop a playing video or reload a picture).
  function patchKids(parent, want) {
    var keep = new Set(want);
    Array.prototype.slice.call(parent.childNodes).forEach(function (c) { if (!keep.has(c)) parent.removeChild(c); });
    var cur = parent.firstChild;
    want.forEach(function (n) {
      if (n === cur) cur = cur.nextSibling;
      else parent.insertBefore(n, cur);
    });
  }

  T.row = function (m, lastFrom) {
    var self = this, mine = this.mine(m), md = m.media;
    var bubble = h("div", { class: "bubble" });
    if (m.reply) bubble.appendChild(this.quote(m.reply));
    if (md) bubble.appendChild(media(md));
    var p = place(m.text), b = battery(m.text), cl = callLine(m.text);
    if (cl) {
      bubble.appendChild(callCard(cl, mine, function () { self.ring(cl.video); }));
    } else if (b) {
      var owner = b.yours && !mine ? "Your battery" : mine && !b.yours ? "My battery" : ((this.type === "group" ? m.from && m.from.name : label(this.chat && this.chat.peer)) || "Someone") + "'s battery";
      bubble.appendChild(h("div", { class: "batt-sent" }, h("div", { class: "who", text: owner }), batteryGlyph(b.level, b.charging, 92),
        h("div", { class: "lv", style: "color:" + batteryColour(b.level), text: b.level + "%" }), h("div", { class: "st", text: b.charging ? "Charging" : "Not charging" })));
      if (b.caption) add(bubble, linkify(b.caption));
    } else if (p) {
      bubble.appendChild(h("a", { class: "place", href: "https://maps.google.com/?q=" + p.lat.toFixed(5) + "," + p.lng.toFixed(5), target: "_blank", rel: "noopener noreferrer" },
        h("span", { class: "pin" }, svg(ICON.pin)), h("span", null, h("b", { text: "Location" }), h("br"), p.lat.toFixed(5) + ", " + p.lng.toFixed(5))));
      if (p.caption) add(bubble, linkify(p.caption));
    } else if (m.text) add(bubble, linkify(m.text));
    var seen = mine && this.type === "chat" && m.id <= ((this.chat && this.chat.peer_read) || 0);
    bubble.appendChild(h("span", { class: "meta" }, (m.edited ? "Edited · " : "") + timeText(m.at_ms),
      mine && this.type === "chat" ? h("span", { class: "tk" + (seen ? " seen" : ""), title: seen ? "Seen" : "Sent" }, svg(ICON[seen ? "ticks" : "tick"])) : null));
    var showFrom = this.type === "group" && !mine && lastFrom !== ((m.from && m.from.account) || "them");
    var reacts = (m.reactions || []).length ? h("div", { class: "reacts" }, m.reactions.map(function (r) {
      var meCode = S.me && S.me.code;
      return h("span", { class: r.who.indexOf(meCode) >= 0 ? "me" : "", title: r.who.length + " reacted", text: r.emoji + (r.who.length > 1 ? " " + r.who.length : ""), onclick: function () { self.react(m, r.emoji); } });
    })) : null;
    var wrap = h("div", { class: "msg" + (mine ? " mine" : ""), "data-id": m.id },
      showFrom ? h("div", { class: "from", text: (m.from && m.from.name) || "Someone" }) : null,
      m.blocked ? h("div", { class: "bubble", style: "opacity:.6", text: "Message from someone you blocked" }) : bubble,
      reacts,
      m.peer_deleted ? h("div", { class: "note", text: "Deleted by " + label(this.chat && this.chat.peer) }) : null,
      m.blocked ? null : h("div", { class: "tools" },
        h("button", { title: "React", "aria-label": "React", onclick: function (ev) { ev.stopPropagation(); self.reactMenu(ev, m); } }, svg(ICON.smile)),
        h("button", { title: "Reply", "aria-label": "Reply", onclick: function () { self.reply(m); } }, svg(ICON.reply)),
        h("button", { title: "More", "aria-label": "More", onclick: function (ev) { ev.stopPropagation(); self.msgMenu(ev, m); } }, svg(ICON.dots))));
    wrap.addEventListener("contextmenu", function (ev) { if (!m.blocked) { ev.preventDefault(); self.msgMenu(ev, m); } });
    return wrap;
  };

  T.quote = function (q) {
    var self = this;
    if (q.gone) return h("div", { class: "quote" }, h("div", { class: "qt", text: q.gone === "deleted" ? "Message deleted" : "Message unavailable" }));
    var who = q.mine ? "You" : q.name || (this.type === "chat" ? label(this.chat && this.chat.peer) : "Someone");
    var b = battery(q.text);
    var qc = callLine(q.text);
    var k = qc ? [qc.video ? "video" : "call", ""] : place(q.text) ? ["pin", "Location"] : b ? ["battery", ""] : kindOf(q.kind, q.gif, q.file);
    var what = qc ? callWords(qc, q.mine) : place(q.text) ? "Location" : b ? batteryWords(b, q.mine) : q.text || k[1];
    return h("div", { class: "quote", onclick: function () { self.jump(q.id); } }, h("div", { class: "qn", text: who }),
      h("div", { class: "qt" }, k[0] ? h("span", { class: "ki" }, svg(ICON[k[0]])) : null, what));
  };

  function media(md) {
    if (md.gif) return h("video", { src: md.url, autoplay: true, loop: true, muted: true, playsinline: true, onclick: function () { view(md); } });
    if (md.kind === "image") return h("img", { class: "pic", src: sized(md.url, 800), alt: "Photo", loading: "lazy", onclick: function () { view(md); } });
    if (md.kind === "video") return h("video", { src: md.url, controls: true, preload: "metadata", playsinline: true });
    if (md.kind === "audio") return h("audio", { src: md.url, controls: true, preload: "metadata" });
    return h("a", { class: "file", href: md.url, target: "_blank", rel: "noopener noreferrer", download: md.name || true },
      h("span", { class: "ic" }, svg(ICON.file)), h("span", null, h("b", { text: md.name || "File" }), h("br"), sizeText(md.bytes)));
  }
  function view(md) {
    var v = h("div", { class: "viewer", onclick: function () { v.remove(); } },
      md.gif ? h("video", { src: md.url, autoplay: true, loop: true, muted: true, playsinline: true }) : h("img", { src: md.url, alt: "Photo" }));
    document.body.appendChild(v);
  }

  T.drawBottom = function () {
    var self = this;
    if (this.type === "chat" && this.chat) {
      var c = this.chat, peer = c.peer || {};
      if (c.state === "request" && !c.i_asked) {
        this.bottom.replaceChildren(h("div", { class: "request-bar" },
          h("span", { class: "grow", text: label(peer) + " wants to chat with you." }),
          h("button", { class: "btn ghost", text: "Block", onclick: function () { self.block(true); } }),
          h("button", { class: "btn ghost", text: "Decline", onclick: function () { self.action("decline"); } }),
          h("button", { class: "btn", text: "Accept", onclick: function () { self.action("accept"); } })));
        return;
      }
      var why = c.state === "declined" ? "They didn't accept your request." : c.blocked ? "You blocked them." : peer.gone ? "This person can't get messages any more." : "";
      if (why) {
        this.bottom.replaceChildren(h("div", { class: "request-bar" }, h("span", { class: "grow", text: why }),
          c.blocked ? h("button", { class: "btn", text: "Unblock", onclick: function () { self.block(false); } }) : null));
        return;
      }
    }
    if (!this.composer) this.composer = this.buildComposer();
    if (this.bottom.firstChild !== this.composer) this.bottom.replaceChildren(this.composer);
  };

  // ---- writing
  T.buildComposer = function () {
    var self = this;
    this.box = h("textarea", { rows: 1, placeholder: "Message", "aria-label": "Message",
      oninput: function () { self.grow(); self.typed(); },
      onkeydown: function (ev) { if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); self.sendText(); } },
      onpaste: function (ev) {
        var files = ev.clipboardData && ev.clipboardData.files;
        if (files && files.length) { ev.preventDefault(); self.sendFile(files[0]); }
      } });
    this.replying = h("div", { class: "replying hidden" });
    this.uploadBar = h("div", { class: "upload hidden" });
    this.sendBtn = h("button", { class: "send", title: "Record a voice note", "aria-label": "Record a voice note", onclick: function () { self.sendOrRecord(); } }, svg(ICON.mic));
    this.fileIn = h("input", { type: "file", class: "hidden", onchange: function () { var f = self.fileIn.files[0]; self.fileIn.value = ""; if (f) self.sendFile(f, self.fileKind); } });
    this.recBar = h("div", { class: "recbar hidden" }, h("span", { class: "dot" }), h("span", { class: "rt", text: "0:00" }),
      h("span", { style: "flex:1" }), h("button", { class: "btn ghost", text: "Cancel", onclick: function () { self.stopRecording(false); } }));
    this.emoji = emojiPicker(this.box, function () { self.grow(); self.typed(); });
    var line = h("div", { class: "line" },
      iconBtn("clip", "Attach", function (ev) { self.attachMenu(ev); }), this.box, this.recBar, this.fileIn, this.emoji.button, this.sendBtn);
    var wrap = h("div", { class: "compose" }, this.replying, this.uploadBar, this.emoji.panel, line);
    // Drop files onto the chat to send them.
    this.msgs.addEventListener("dragover", function (ev) { ev.preventDefault(); });
    this.msgs.addEventListener("drop", function (ev) { ev.preventDefault(); var f = ev.dataTransfer.files[0]; if (f) self.sendFile(f); });
    return wrap;
  };

  T.grow = function () {
    var b = this.box;
    b.style.height = "auto";
    b.style.height = Math.min(160, b.scrollHeight) + "px";
    var hasText = !!b.value.trim();
    this.sendBtn.replaceChildren(svg(hasText ? ICON.send : ICON.mic));
    this.sendBtn.title = hasText ? "Send" : "Record a voice note";
  };

  T.typed = function () {
    if (!relay) return;
    if (!this.box.value.trim()) return this.stopTyping();
    var now = Date.now();
    if (now - this.sendingTyping < 3000) return;
    this.sendingTyping = now;
    this.say("");
  };
  T.say = function (what) {
    if (!relay) return;
    if (this.type === "chat") {
      var code = this.chat && this.chat.peer && this.chat.peer.code;
      if (code) relay.send("pesu:" + code, { kind: "typing", chat: this.id, what: what });
    } else relay.send("pg:" + this.id, { kind: "typing", group: this.id, what: what });
  };
  T.stopTyping = function () { if (this.sendingTyping) { this.sendingTyping = 0; this.say("stop"); } };

  T.reply = function (m) {
    var self = this;
    this.replyTo = m;
    if (!this.replying) return;
    var who = this.mine(m) ? "You" : this.type === "chat" ? label(this.chat && this.chat.peer) : (m.from && m.from.name) || "Someone";
    this.replying.replaceChildren(h("div", { class: "t" }, h("b", { text: "Replying to " + who }), h("span", { text: preview(m) })),
      iconBtn("close", "Cancel reply", function () { self.replyTo = null; self.replying.classList.add("hidden"); }));
    this.replying.classList.remove("hidden");
    this.box.focus();
  };
  T.takeReply = function () {
    var r = this.replyTo;
    this.replyTo = null;
    if (this.replying) this.replying.classList.add("hidden");
    return r;
  };

  T.post = function (body) {
    var self = this;
    return call("POST", this.url("/send"), body).then(function (d) {
      if (d.message) self.add([d.message]);
      if (d.chat) self.take({ chat: d.chat });
      self.draw(); self.scrollEnd(); refreshSoon();
    });
  };

  T.sendOrRecord = function () {
    if (this.recorder) return this.stopRecording(true);
    if (this.box.value.trim()) return this.sendText();
    this.record();
  };

  T.sendText = function () {
    var text = this.box.value.trim();
    if (!text) return;
    this.box.value = ""; this.grow(); this.stopTyping();
    var r = this.takeReply();
    var p = { key: Date.now() + Math.random(), text: text, reply: r, failed: false };
    this.pending.push(p);
    this.draw(); this.scrollEnd();
    this.deliver(p);
  };
  T.deliver = function (p) {
    var self = this;
    this.post({ text: p.text, reply_to: p.reply ? p.reply.id : undefined }).then(function () {
      var i = self.pending.indexOf(p);
      if (i >= 0) self.pending.splice(i, 1);
      self.draw();
    }).catch(function (e) { p.failed = true; self.draw(); toast(e.message); });
  };
  T.retry = function (p) { p.failed = false; this.draw(); this.deliver(p); };

  T.attachMenu = function (ev) {
    var self = this;
    function pick(kind, accept) { self.fileKind = kind; self.fileIn.accept = accept; self.fileIn.click(); }
    menu(ev.currentTarget, [
      ["Photos & videos", function () { pick(null, "image/*,video/*"); }, false, "image"],
      ["Audio", function () { pick("audio", "audio/*"); }, false, "audio"],
      ["Document", function () { pick("file", ""); }, false, "file"],
      "-",  // the same order as the app's 📎 (user, 1 Jan 2027)
      ["Location", function () { self.location(); }, false, "pin"],
      ["GIF", function () { self.gifDialog(function () { pick("gif", "image/gif,video/mp4"); }); }, false, "gif"],
    ]);
  };

  // GIF (user, 12 Dec 2026): find one on Giphy / Tenor in a new tab, then paste or drag its link here; or pick a GIF
  // file from this computer. (A search inside this page would need a Giphy / Tenor API key.)
  T.gifDialog = function (fromComputer) {
    var self = this, chosen = null, close;
    var words = h("input", { type: "text", placeholder: "What GIF? (e.g. happy birthday)", "aria-label": "GIF search words",
      onkeydown: function (ev) { if (ev.key === "Enter") { ev.preventDefault(); site("giphy"); } } });
    var link = h("input", { type: "text", placeholder: "Paste the GIF's link here", "aria-label": "GIF link", oninput: check });
    var preview = h("div", { class: "gif-preview hidden" });
    var note = h("p", { class: "gif-note hidden" });
    function site(which) {
      var q = words.value.trim().replace(/\s+/g, "-");
      var url = which === "giphy" ? (q ? "https://giphy.com/search/" + encodeURIComponent(q) : "https://giphy.com/")
        : (q ? "https://tenor.com/search/" + encodeURIComponent(q) + "-gifs" : "https://tenor.com/");
      window.open(url, "_blank", "noopener");
      link.focus();
    }
    function say(text) { note.textContent = text || ""; note.classList.toggle("hidden", !text); }
    function check() {
      var raw = link.value.trim();
      chosen = gifLink(raw);
      preview.replaceChildren();
      preview.classList.toggle("hidden", !chosen);
      if (!raw) return say("");
      if (!chosen) {
        return say(/tenor\.com\/view\//i.test(raw)
          ? "That's Tenor's page. Right-click the GIF there, choose \"Copy image address\", and paste that."
          : "That link isn't a GIF. Right-click the GIF, choose \"Copy image address\", and paste that.");
      }
      say("");
      var shown = chosen;
      var bad = function () { if (chosen === shown) { chosen = null; preview.classList.add("hidden"); say("That GIF didn't open. Try copying its image address again."); } };
      preview.appendChild(shown.mp4
        ? h("video", { src: shown.url, autoplay: true, loop: true, muted: true, playsinline: true, onerror: bad })
        : h("img", { src: shown.url, alt: "GIF", onerror: bad }));
      var v = preview.querySelector("video"); if (v) { v.muted = true; v.play().catch(function () { }); }
    }
    var body = h("div", { class: "gif-pick" },
      h("div", { class: "gif-find" }, words,
        h("button", { class: "btn ghost", text: "Giphy", title: "Find it on Giphy (new tab)", onclick: function () { site("giphy"); } }),
        h("button", { class: "btn ghost", text: "Tenor", title: "Find it on Tenor (new tab)", onclick: function () { site("tenor"); } })),
      h("p", { class: "gif-help", text: "Open the GIF you like, right-click it and choose \"Copy image address\" (or drag it into this box), then paste it below." }),
      link, note, preview,
      h("button", { class: "btn ghost gif-file", onclick: function () { close(); fromComputer(); } }, svg(ICON.file), "Choose a GIF from this computer"));
    close = dialog("Send a GIF", null, body, "Send", function (done) {
      if (!chosen) { say(link.value.trim() ? note.textContent || "That link isn't a GIF." : "Paste a GIF's link first."); return link.focus(); }
      done();
      self.sendGifLink(chosen.url);
    });
    // A GIF dragged in from the other tab (its link), or a GIF file dragged from the computer.
    var box = body.parentNode;
    box.addEventListener("dragover", function (ev) { ev.preventDefault(); });
    box.addEventListener("drop", function (ev) {
      ev.preventDefault();
      var f = ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (f) { close(); return self.sendFile(f, /gif|mp4/.test(f.type) ? "gif" : undefined); }
      var u = (ev.dataTransfer.getData("text/uri-list") || ev.dataTransfer.getData("text/plain") || "").split(/\s+/)[0];
      if (u) { link.value = u; check(); }
    });
    setTimeout(function () { words.focus(); }, 0);
  };

  // A GIF from its link: Cloudinary fetches it itself (nothing comes down to this computer) and keeps it as a looping MP4.
  T.sendGifLink = function (url) {
    var self = this;
    var caption = this.box.value.trim();
    this.box.value = ""; this.grow();
    var reply = this.takeReply();
    this.uploadBar.replaceChildren("Sending the GIF… ", h("progress"));
    this.uploadBar.classList.remove("hidden");
    var done = function () { self.uploadBar.classList.add("hidden"); };
    call("POST", "pesu/media", { kind: "video", name: "gif", gif: true }).then(function (signed) {
      return upload(signed, url, function () { }).then(function (result) {
        var most = Math.min(GIF_MOST, signed.max_bytes);
        if (result.bytes > most) throw new Error("That GIF is too big to send (up to " + Math.round(most / 1048576) + " MB).");
        return result;
      });
    }).then(function (result) {
      return self.post({ text: caption, media: { kind: "video", gif: true, result: result }, reply_to: reply ? reply.id : undefined });
    }).then(done).catch(function (e) {
      done();
      if (caption && !self.box.value) { self.box.value = caption; self.grow(); }
      toast(/upload didn't go through/.test(e.message || "") ? "That GIF couldn't be fetched from its site. Try another link, or download it and choose it from this computer." : (e.message || "Couldn't send it."));
    });
  };
  var GIF_MOST = 10 * 1048576;  // as the phone

  // A photo is made smaller first (like the app): at most 1600 px, JPEG.
  function shrink(file) {
    return new Promise(function (resolve) {
      if (!/^image\/(jpeg|png|webp|bmp)$/.test(file.type)) return resolve(file);
      var img = new Image(), url = URL.createObjectURL(file);
      img.onload = function () {
        URL.revokeObjectURL(url);
        var s = Math.min(1, 1600 / Math.max(img.width, img.height));
        var c = document.createElement("canvas");
        c.width = Math.round(img.width * s); c.height = Math.round(img.height * s);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        c.toBlob(function (b) { resolve(b ? new File([b], "photo.jpg", { type: "image/jpeg" }) : file); }, "image/jpeg", 0.85);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }

  T.sendFile = function (file, kind0) {
    var self = this;
    var gif = kind0 === "gif" || file.type === "image/gif";
    var kind = gif ? "video" : kind0 === "file" ? "file" : kind0 === "audio" ? "audio"
      : /^image\//.test(file.type) ? "image" : /^video\//.test(file.type) ? "video" : /^audio\//.test(file.type) ? "audio" : "file";
    var caption = kind === "audio" && kind0 === "voice" ? "" : this.box.value.trim();
    if (kind0 !== "voice") { this.box.value = ""; this.grow(); }
    var reply = this.takeReply();
    var words = gif ? "GIF" : kind === "image" ? "photo" : kind === "video" ? "video" : kind === "file" ? "file" : "voice note";
    var bar = h("progress", { max: 100, value: 0 });
    this.uploadBar.replaceChildren("Sending the " + words + "… ", bar);
    this.uploadBar.classList.remove("hidden");
    var done = function () { self.uploadBar.classList.add("hidden"); };
    (kind === "image" && !gif ? shrink(file) : Promise.resolve(file)).then(function (f) {
      return call("POST", "pesu/media", { kind: kind, name: f.name || "file", gif: gif || undefined }).then(function (signed) {
        if (f.size > signed.max_bytes) throw new Error("That's too big to send (up to " + Math.round(signed.max_bytes / 1048576) + " MB).");
        return upload(signed, f, function (p) { bar.value = Math.round(p * 100); });
      });
    }).then(function (result) {
      var media = { kind: kind, result: result };
      if (gif) media.gif = true;
      return self.post({ text: caption, media: media, reply_to: reply ? reply.id : undefined });
    }).then(done).catch(function (e) {
      done();
      if (caption && !self.box.value) { self.box.value = caption; self.grow(); }
      toast(e.message || "Couldn't send it.");
    });
  };

  function upload(signed, file, progress) {
    return new Promise(function (resolve, reject) {
      var fd = new FormData();
      Object.keys(signed.params).forEach(function (k) { fd.append(k, signed.params[k]); });
      fd.append("file", file);
      var x = new XMLHttpRequest();
      x.open("POST", signed.url);
      x.upload.onprogress = function (e) { if (e.lengthComputable) progress(e.loaded / e.total); };
      x.onload = function () {
        var d = null; try { d = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
        if (x.status >= 200 && x.status < 300 && d) resolve(d);
        else reject(new Error((d && d.error && d.error.message) || "The upload didn't go through. Please try again."));
      };
      x.onerror = function () { reject(new Error("No connection — check the internet and try again.")); };
      x.send(fd);
    });
  }

  T.location = function () {
    var self = this;
    if (!navigator.geolocation) return toast("This browser can't find your location.");
    toast("Finding where you are…");
    navigator.geolocation.getCurrentPosition(function (pos) {
      var lat = pos.coords.latitude.toFixed(5), lng = pos.coords.longitude.toFixed(5);
      confirmBox("Send your current location?", lat + ", " + lng + " — from this computer's browser, so it may only be roughly right.", "Send", function () {
        var caption = self.box.value.trim();
        self.box.value = ""; self.grow();
        var r = self.takeReply();
        self.post({ text: "📍 Location\nhttps://maps.google.com/?q=" + lat + "," + lng + (caption ? "\n\n" + caption : ""), reply_to: r ? r.id : undefined })
          .catch(function (e) { toast(e.message); });
      });
    }, function () { toast("Allow location for this site in the browser to send where you are."); }, { enableHighAccuracy: true, timeout: 15000 });
  };

  T.record = function () {
    var self = this;
    if (!navigator.mediaDevices || !window.MediaRecorder) return toast("This browser can't record voice notes.");
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var type = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"].filter(function (t) { return MediaRecorder.isTypeSupported(t); })[0] || "";
      var rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined), parts = [], started = Date.now();
      self.recorder = { rec: rec, stream: stream, keep: true };
      rec.ondataavailable = function (e) { if (e.data && e.data.size) parts.push(e.data); };
      rec.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        var keep = self.recorder && self.recorder.keep;
        self.recorder = null;
        clearInterval(self.recTick);
        self.recBar.classList.add("hidden"); self.box.classList.remove("hidden"); self.emoji.button.classList.remove("hidden");
        self.sendBtn.classList.remove("rec"); self.grow();
        self.say("stop");
        if (!keep || Date.now() - started < 700) return;
        var mime = rec.mimeType || type || "audio/webm";
        var ext = /mp4/.test(mime) ? "m4a" : /ogg/.test(mime) ? "ogg" : "webm";
        self.sendFile(new File(parts, "voice." + ext, { type: mime.split(";")[0] }), "voice");
      };
      rec.start();
      self.emoji.close(); self.emoji.button.classList.add("hidden"); self.box.classList.add("hidden"); self.recBar.classList.remove("hidden");
      self.sendBtn.classList.add("rec"); self.sendBtn.replaceChildren(svg(ICON.send)); self.sendBtn.title = "Send the voice note";
      var rt = self.recBar.querySelector(".rt");
      self.recTick = setInterval(function () {
        var s = Math.floor((Date.now() - started) / 1000);
        rt.textContent = Math.floor(s / 60) + ":" + two(s % 60);
        if (s % 3 === 0) self.say("recording");
        if (s >= 300) self.stopRecording(true);
      }, 1000);
      self.say("recording");
    }).catch(function () { toast("Allow the microphone for this site to record a voice note."); });
  };
  T.stopRecording = function (keep) {
    if (!this.recorder) return;
    this.recorder.keep = keep;
    this.recorder.rec.stop();
  };

  // ---- a message's actions
  T.reactMenu = function (ev, m) {
    var self = this;
    menu(ev.currentTarget, [], ["👍", "❤️", "😂", "😮", "😢", "🙏"], function (e) { self.react(m, e); });
  };
  T.msgMenu = function (ev, m) {
    var self = this, mine = this.mine(m);
    var text = m.text || (m.media && m.media.url) || "";
    var canDelete = mine || this.type === "chat" || (this.group && this.group.owner);
    menu(ev.currentTarget || ev.target, [
      ["Reply", function () { self.reply(m); }, false, "reply"],
      battery(m.text) || callLine(m.text) ? null : ["Forward", function () { self.forward(m); }, false, "forward"],  // a battery stays its owner's
      text ? ["Copy", function () { navigator.clipboard.writeText(text).then(function () { toast("Copied."); }); }, false, "copy"] : null,
      mine && m.text && !m.media && !place(m.text) && !battery(m.text) && !callLine(m.text) ? ["Edit", function () { self.edit(m); }, false, "edit"] : null,
      canDelete ? [mine ? "Delete for everyone" : this.type === "chat" ? "Delete for me" : "Delete", function () { self.del(m); }, true, "trash"] : null,
    ], ["👍", "❤️", "😂", "😮", "😢", "🙏"], function (e) { self.react(m, e); }, ev.clientX, ev.clientY);
  };
  T.react = function (m, emoji) {
    var self = this;
    call("POST", this.url("/messages/" + m.id + "/react"), { emoji: emoji }).then(function (d) {
      m.reactions = d.reactions || []; self.draw();
    }).catch(function (e) { toast(e.message); });
  };
  T.edit = function (m) {
    var self = this, box = h("textarea", { rows: 3 });
    box.value = m.text;
    dialog("Edit message", null, [box], "Save", function (close) {
      var t = box.value.trim();
      if (!t) return toast("Type a message.");
      call("POST", self.url("/messages/" + m.id + "/edit"), { text: t }).then(function (d) {
        close();
        if (d.message) { var i = self.messages.findIndex(function (x) { return x.id === m.id; }); if (i >= 0) self.messages[i] = d.message; }
        self.draw();
      }).catch(function (e) { toast(e.message); });
    });
  };
  T.del = function (m) {
    var self = this, mine = this.mine(m);
    confirmBox(mine ? "Delete for everyone?" : this.type === "chat" ? "Delete for me?" : "Delete this message?",
      mine ? "It goes for everyone in this chat, with its photo or file." : this.type === "chat" ? "It goes from your side. They'll see that you deleted it." : "It goes for everyone in the group.",
      "Delete", function () {
        call("POST", self.url("/messages/" + m.id + "/delete"), {}).then(function () {
          self.messages = self.messages.filter(function (x) { return x.id !== m.id; }); self.draw(); refreshSoon();
        }).catch(function (e) { toast(e.message); });
      });
  };
  T.forward = function (m) {
    var self = this, picked = [];
    var rows = S.chats.filter(function (c) { return c.state === "open" && !c.blocked; }).map(function (c) { return { key: { chat: c.id }, name: label(c.peer), code: c.peer.code }; })
      .concat(S.groups.map(function (g) { return { key: { group: g.id }, name: g.name, code: "g" + g.id }; }));
    var list = h("div", { style: "max-height:46vh;overflow:auto" }, rows.map(function (r) {
      var box = h("input", { type: "checkbox", onchange: function () {
        if (box.checked) { if (picked.length >= 5) { box.checked = false; return toast("You can forward to 5 chats at a time."); } picked.push(r.key); }
        else picked = picked.filter(function (k) { return k !== r.key; });
      } });
      return h("label", { class: "pick" }, box, avatar(r.name, r.code, true), h("span", { text: r.name }));
    }));
    dialog("Forward to…", "Up to 5 chats. It's sent as a new message.", [list], "Send", function (close) {
      if (!picked.length) return toast("Pick a chat.");
      var from = self.type === "chat" ? { chat: self.id } : { group: self.id };
      call("POST", "pesu/forward", { from: from, message: m.id, to: picked }).then(function (d) {
        close();
        toast((d.failed || []).length ? "Sent to " + d.sent.length + ". " + d.failed[0].error : "Sent.");
        refreshSoon(); self.poll();
      }).catch(function (e) { toast(e.message); });
    });
  };

  // ---- the chat's menu, search and info
  T.chatMenu = function (ev) {
    var self = this;
    if (this.type === "group") {
      var g = this.group || {};
      menu(ev.currentTarget, [
        ["Search", function () { self.openFind(); }, false, "search"],
        ["Group info", function () { self.info(); }, false, "info"],
        [g.muted ? "Unmute notifications" : "Mute notifications", function () {
          call("POST", self.url("/mute"), { on: !g.muted }).then(function (d) { g.muted = d.muted; toast(d.muted ? "Muted." : "Unmuted."); refreshSoon(); }).catch(function (e) { toast(e.message); });
        }, false, g.muted ? "bell" : "bellOff"],
        ["Report", function () { self.report(); }, true, "flag"],
      ]);
      return;
    }
    var c = this.chat || {};  // their battery is in Contact info, not here (user, 1 Jan 2027)
    menu(ev.currentTarget, [
      ["Contact info", function () { self.info(); }, false, "info"],
      ["Search", function () { self.openFind(); }, false, "search"],
      [c.locked ? "Unlock chat" : "Lock chat", function () { self.setLocked(!c.locked); }, false, c.locked ? "lockOpen" : "lock"],
      [c.blocked ? "Unblock" : "Block", function () { self.block(!c.blocked); }, false, "block"],
      ["Report", function () { self.report(); }, true, "flag"],
      // Clear chat (user, 12 Dec 2026): like Delete, but the chat stays in the list, empty.
      ["Clear chat", function () {
        confirmBox("Clear this chat?", "Every message goes from your side, here and on your phone. " + label(c.peer || {}) + " keeps theirs until they clear it too.", "Clear", function () {
          call("POST", self.url("/clear"), {}).then(function () {
            self.messages = []; self.upto = 0; self.hasMore = false;
            self.load(); refreshList(); toast("Chat cleared.");
          }).catch(function (e) { toast(e.message); });
        });
      }, true, "clearAll"],
      ["Delete chat", function () {
        confirmBox("Delete this chat?", "It goes from your list. If they write again, it comes back.", "Delete", function () {
          self.action("hide").then(function () { S.thread = null; S.open = null; drawEmpty(); });
        });
      }, true, "trash"],
    ]);
  };
  T.setLocked = function (on) {
    var self = this;
    if (on && !(S.me && S.me.lock_pin)) return toast("Set a Talk chat PIN on your phone first: Talk settings, then Locked chats.");
    var go = function () {
      call("POST", self.url("/lock"), { locked: on }).then(function () {
        if (self.chat) self.chat.locked = on;
        if (on) { S.lockOpen = true; S.lockView = true; }
        toast(on ? "Chat locked. Find it under Locked chats." : "Chat unlocked.");
        refreshList();
      }).catch(function (e) { toast(e.message); });
    };
    on ? go() : askPin(go);
  };
  T.action = function (what) {
    var self = this;
    return call("POST", this.url("/" + what), {}).then(function () { refreshList(); if (what !== "hide") self.load(); }).catch(function (e) { toast(e.message); });
  };
  T.block = function (on) {
    var self = this, code = this.chat && this.chat.peer && this.chat.peer.code;
    call("POST", on ? "pesu/block" : "pesu/unblock", { code: code }).then(function () { toast(on ? "Blocked." : "Unblocked."); self.load(); refreshSoon(); }).catch(function (e) { toast(e.message); });
  };
  T.report = function () {
    var self = this, reason = "spam";
    var reasons = [["spam", "Spam or scam"], ["abuse", "Harassment or hate"], ["sexual", "Sexual content"], ["child", "A child may be at risk"], ["threat", "Threats or violence"], ["other", "Something else"]];
    var note = h("textarea", { rows: 2, placeholder: "Anything else we should know (optional)" });
    var also = h("input", { type: "checkbox", checked: this.type === "chat" });
    var picks = reasons.map(function (r, i) {
      return h("label", { class: "pick" }, h("input", { type: "radio", name: "why", checked: i === 0, onchange: function () { reason = r[0]; } }), r[1]);
    });
    dialog("Report", "The last messages go to SyncUp's team with your report.", [picks, note, this.type === "chat" ? h("label", { class: "pick" }, also, "Also block them") : null], "Report", function (close) {
      call("POST", self.url("/report"), { reason: reason, note: note.value.trim(), block: self.type === "chat" && also.checked }).then(function () {
        close(); toast("Thanks — we'll look at it."); if (self.type === "chat" && also.checked) self.load();
      }).catch(function (e) { toast(e.message); });
    });
  };
  T.openFind = function () {
    var self = this;
    var input = h("input", { type: "search", placeholder: "Search this chat", oninput: function () { self.find(input.value); } });
    this.findCount = h("span", { class: "count" });
    this.findbar.replaceChildren(input, this.findCount,
      iconBtn("up", "Older", function () { if (self.foundAt < self.found.length - 1) { self.foundAt++; self.jump(self.found[self.foundAt]); self.showCount(); } }),
      iconBtn("down", "Newer", function () { if (self.foundAt > 0) { self.foundAt--; self.jump(self.found[self.foundAt]); self.showCount(); } }),
      iconBtn("close", "Close search", function () { self.findbar.classList.add("hidden"); self.found = []; }));
    this.findbar.classList.remove("hidden");
    input.focus();
  };
  T.showCount = function () { this.findCount.textContent = this.found.length ? (this.foundAt + 1) + " of " + this.found.length : "Nothing"; };
  T.find = function (q) {
    var self = this;
    clearTimeout(this.findWait);
    q = q.trim();
    if (q.length < 2) { this.found = []; this.findCount.textContent = ""; return; }
    this.findWait = setTimeout(function () {
      call("GET", self.url("/search"), { q: q }).then(function (d) {
        self.found = d.ids || []; self.foundAt = 0; self.showCount();
        if (self.found.length) self.jump(self.found[0]);
      }).catch(function (e) { toast(e.message); });
    }, 400);
  };
  T.info = function () {
    var self = this;
    if (this.type === "group") {
      var members = this.members.map(function (m) {
        return h("div", { class: "row", style: "cursor:default" }, avatar(m.name, "a" + m.account, true),
          h("div", { class: "mid" }, h("div", { class: "name", text: (m.me ? "You" : m.name) + (m.owner ? " · Owner" : "") }),
            h("div", { class: "last", text: m.on_talk ? "On Talk" : "Not on Talk yet" })));
      });
      return dialog(this.title(), this.members.length + " members", [members], null);
    }
    var peer = (this.chat && this.chat.peer) || {}, b = this.chat && this.chat.peer_battery, shown = batteryShown(b), parts = [];
    parts.push(h("div", { class: "center" }, avatar(label(peer), peer.code), h("p", { text: syncId(peer.shown || peer.code) })));
    if (shown) {
      parts.push(h("div", { class: "battery-card" },
        h("div", { class: "lv" }, batteryGlyph(shown.level, shown.charging, 40), shown.level + "%"),
        h("div", { class: "note", text: (shown.charging ? "Charging" : "Not charging") + " · updated " + seenText(shown.at_ms) }),
        h("p", { text: (peer.name || "They") + " share their battery with you. It updates live while you both have SyncUp open." })));
    } else {
      // No fresh level: a greyed, crossed-out battery that says so (user, 1 Jan 2027).
      var old = b && !b.hint && b.level != null;
      parts.push(h("div", { class: "battery-card off" },
        h("div", { class: "lv" }, batteryGlyph(old ? b.level : 0, false, 40, true), old ? b.level + "%" : "No battery status"),
        h("div", { class: "note", text: old ? "Old battery status · last updated " + seenText(b.at_ms) : label(peer) + "'s phone hasn't sent one lately." })));
    }
    dialog(label(peer), null, parts, null);
  };

  // ================================================================================================ SyncUp Support
  // The chat with admin, as one of Talk's chats (like the phone): the same chat/… API the app uses. Words and
  // photos; your own messages can be edited or deleted; ✓✓ when SyncUp has read them.
  function SupportThread() {
    var self = this;
    this.type = "support"; this.id = 0; this.messages = []; this.pending = []; this.upto = 0;
    this.hasMore = false; this.loaded = false; this.closed = false;
    this.readUpto = 0; this.adminTyping = false; this.adminOnline = false; this.images = false; this.typedAt = 0;
    this.head = h("div", { class: "chat-head" });
    this.msgs = h("div", { class: "msgs", onscroll: function () { if (self.msgs.scrollTop < 80) self.loadOlder(); } });
    stickToEnd(this);
    this.bottom = h("div");
    el.main.replaceChildren(this.head, this.msgs, this.bottom);
    this.msgs.replaceChildren(h("div", { class: "spinner" }));
    this.bottom.replaceChildren(this.buildComposer());
    this.drawHead();
  }
  var ST = SupportThread.prototype;
  ST.close = function () { this.closed = true; };
  ST.atEnd = T.atEnd; ST.scrollEnd = T.scrollEnd;
  ST.take = function (d) {
    this.readUpto = Math.max(this.readUpto, d.read_upto_id || 0);
    this.adminTyping = !!d.admin_typing; this.adminOnline = !!d.admin_online; this.images = !!d.images;
    this.calls = d.calls || null;  // {ok, why}: the call buttons (mobileapi/support_calls.py); none: no buttons
    if (this.attachBtn) this.attachBtn.classList.toggle("hidden", !this.images);
  };
  ST.add = function (list) {
    var self = this, have = {};
    this.messages.forEach(function (m) { have[m.id] = true; });
    var fresh = (list || []).filter(function (m) { return !have[m.id]; });
    if (!fresh.length) return false;
    countNew(this, fresh, function (m) { return m.sender !== "user"; });
    fresh.forEach(function (m) {
      if (m.sender === "user" && !m.image) {
        var i = self.pending.findIndex(function (p) { return !p.failed && p.text === (m.body || "").trim(); });
        if (i >= 0) self.pending.splice(i, 1);
      }
      if (m.id > self.upto) self.upto = m.id;
    });
    this.messages = this.messages.concat(fresh).sort(function (a, b) { return a.id - b.id; });
    return true;
  };
  ST.load = function () {
    var self = this;
    return call("GET", "chat/thread").then(function (d) {
      if (self.closed) return;
      self.take(d); self.add(d.messages); self.hasMore = d.has_more; self.loaded = true;
      self.draw(); self.scrollEnd();
      refreshSoon();  // read now: the list's count follows
    }).catch(function (e) { if (!self.closed) self.msgs.replaceChildren(h("div", { class: "empty" }, h("p", { text: e.message }))); });
  };
  ST.poll = function () {
    var self = this;
    if (!this.loaded || this.closed || this.polling) return;
    this.polling = true;
    // Every 8th time the newest page again: edits and deletes of earlier messages show too.
    var whole = (this.polls = (this.polls || 0) + 1) % 8 === 0 && this.messages.length;
    var before = JSON.stringify([this.readUpto, this.adminTyping, this.adminOnline, this.calls]);
    call("GET", "chat/thread", whole ? null : { after: this.upto || 0 }).then(function (d) {
      if (self.closed) return;
      var changed;
      if (whole) {
        var page = d.messages || [], from = page.length ? page[0].id : self.upto + 1;
        var old = JSON.stringify(self.messages.filter(function (m) { return m.id >= from; }));
        self.messages = self.messages.filter(function (m) { return m.id < from; });
        self.add(page);
        changed = JSON.stringify(self.messages.filter(function (m) { return m.id >= from; })) !== old;
      } else changed = self.add(d.messages);
      self.take(d);
      if (changed || before !== JSON.stringify([self.readUpto, self.adminTyping, self.adminOnline, self.calls])) { var e = self.atEnd(); self.draw(); if (e) self.scrollEnd(); }
      if (changed) refreshSoon();
    }).catch(function () { }).then(function () { self.polling = false; });
  };
  ST.loadOlder = function () {
    var self = this;
    if (!this.hasMore || this.loadingOlder || !this.messages.length) return;
    this.loadingOlder = true;
    var box = this.msgs, h0 = box.scrollHeight;
    call("GET", "chat/thread", { before: this.messages[0].id }).then(function (d) {
      if (self.closed) return;
      self.add(d.messages); self.hasMore = d.has_more; self.draw();
      box.scrollTop = box.scrollHeight - h0;
    }).catch(function (e) { toast(e.message); }).then(function () { self.loadingOlder = false; });
  };
  ST.drawHead = function () {
    var self = this;
    var sub = this.adminTyping ? { text: "typing…", hi: true } : { text: this.adminOnline || S.agentsOn ? "Online" : "We reply as soon as we can" };
    this.head.replaceChildren(
      h("button", { class: "icon-btn back", title: "Back", onclick: function () { self.close(); S.thread = null; S.open = null; drawEmpty(); drawList(); } }, svg(ICON.back)),
      h("div", { class: "who", style: "cursor:default" }, supportAvatar(true),
        h("div", { style: "min-width:0" },
          h("div", { class: "n" }, "SyncUp Support", h("span", { class: "verified", title: "Official" }, svg(ICON.verified))),
          h("div", { class: "s" + (sub.hi ? " hi" : ""), text: sub.text }))),
      this.callBtn("call", "Voice call", false), this.callBtn("video", "Video call", true));
  };
  // A call with SyncUp Support (calls.js): it rings in the admin portal and on the support agents' phones.
  ST.callBtn = function (icon, title, video) {
    var self = this;
    if (!this.calls) return "";
    var b = iconBtn(icon, title, function () { self.ring(video); });
    if (!this.calls.ok) b.classList.add("dim");
    return b;
  };
  ST.ring = function (video) {
    if (!this.calls) return toast("Calls are switched off right now.");
    if (!this.calls.ok) return toast(this.calls.why);
    calls.start("chat/call", SUPPORT, video, true);
  };
  ST.draw = function () {
    if (this.closed) return;
    this.drawHead();
    var self = this, out = [], lastDay = 0;
    // Unchanged messages keep their elements (no flicker — as T.draw).
    var old = this.rowCache || {}, cache = this.rowCache = {}, readUpto = this.readUpto || 0;
    function kept(key, sig, make) {
      var c = old[key], el = c && c.sig === sig ? c.el : make();
      cache[key] = { sig: sig, el: el };
      return el;
    }
    if (this.hasMore) out.push(kept("more", "", function () { return h("div", { class: "day", text: "Scroll up for older messages" }); }));
    if (!this.messages.length && !this.pending.length) out.push(h("div", { class: "empty" }, h("p", { text: "Ask us anything — we'll reply here." })));
    this.messages.forEach(function (m) {
      if (!lastDay || !sameDay(lastDay, m.created_at_ms)) {
        var dt = dayText(m.created_at_ms);
        out.push(kept("day:" + new Date(m.created_at_ms).toDateString(), dt, function () { return h("div", { class: "day", text: dt }); }));
      }
      lastDay = m.created_at_ms;
      out.push(kept("m:" + m.id, JSON.stringify(m) + "|" + (m.id <= readUpto), function () { return self.row(m); }));
    });
    this.pending.forEach(function (p) {
      out.push(h("div", { class: "msg mine " + (p.failed ? "failed" : "pending"), title: p.failed ? "Not sent — click to try again" : "", onclick: p.failed ? function () { self.retry(p); } : null },
        h("div", { class: "bubble" }, p.text, p.failed
          ? h("span", { class: "meta" }, svg(ICON.alert), "Not sent · click to retry")
          : h("span", { class: "meta", title: "Sending" }, svg(ICON.clock)))));
    });
    if (this.adminTyping) out.push(h("div", { class: "typing", text: "SyncUp Support is typing…" }));
    out.push(this.downWrap);
    patchKids(this.msgs, out);
    if (this.stuck) this.msgs.scrollTop = this.msgs.scrollHeight;
    showDown(this);
  };
  ST.row = function (m) {
    var self = this, mine = m.sender === "user", bubble = h("div", { class: "bubble" });
    if (m.image) bubble.appendChild(h("img", { class: "pic", src: sized(m.image.url, 800), alt: "Photo", loading: "lazy", onclick: function () { view({ url: m.image.url }); } }));
    var cl = m.image ? null : callLine(m.body);
    if (cl) bubble.appendChild(callCard(cl, mine, function () { self.ring(cl.video); }));
    else if (m.body) add(bubble, linkify(m.body));
    var seen = mine && m.id <= this.readUpto;
    bubble.appendChild(h("span", { class: "meta" }, (m.edited ? "Edited · " : "") + timeText(m.created_at_ms),
      mine ? h("span", { class: "tk" + (seen ? " seen" : ""), title: seen ? "Seen" : "Sent" }, svg(ICON[seen ? "ticks" : "tick"])) : null));
    var wrap = h("div", { class: "msg" + (mine ? " mine" : ""), "data-id": m.id }, bubble,
      h("div", { class: "tools" }, h("button", { title: "More", "aria-label": "More", onclick: function (ev) { ev.stopPropagation(); self.msgMenu(ev, m); } }, svg(ICON.dots))));
    wrap.addEventListener("contextmenu", function (ev) { ev.preventDefault(); self.msgMenu(ev, m); });
    return wrap;
  };
  ST.msgMenu = function (ev, m) {
    var self = this, mine = m.sender === "user", text = m.body || (m.image && m.image.url) || "";
    menu(ev.currentTarget || ev.target, [
      text ? ["Copy", function () { navigator.clipboard.writeText(text).then(function () { toast("Copied."); }); }, false, "copy"] : null,
      mine && m.body && !callLine(m.body) ? ["Edit", function () { self.edit(m); }, false, "edit"] : null,
      mine ? ["Delete", function () { self.del(m); }, true, "trash"] : null,
    ], null, null, ev.clientX, ev.clientY);
  };
  ST.edit = function (m) {
    var self = this, box = h("textarea", { rows: 3 });
    box.value = m.body;
    dialog("Edit message", null, [box], "Save", function (close) {
      var t = box.value.trim();
      if (!t && !m.image) return toast("Type a message.");
      call("POST", "chat/messages/" + m.id + "/edit", { body: t }).then(function (d) {
        close();
        if (d.message) { var i = self.messages.findIndex(function (x) { return x.id === m.id; }); if (i >= 0) self.messages[i] = d.message; }
        self.draw();
      }).catch(function (e) { toast(e.message); });
    });
  };
  ST.del = function (m) {
    var self = this;
    confirmBox("Delete this message?", "It goes for you and for SyncUp, with its photo.", "Delete", function () {
      call("POST", "chat/messages/" + m.id + "/delete", {}).then(function () {
        self.messages = self.messages.filter(function (x) { return x.id !== m.id; }); self.draw(); refreshSoon();
      }).catch(function (e) { toast(e.message); });
    });
  };
  ST.buildComposer = function () {
    var self = this;
    this.box = h("textarea", { rows: 1, placeholder: "Message", "aria-label": "Message",
      oninput: function () { var b = self.box; b.style.height = "auto"; b.style.height = Math.min(160, b.scrollHeight) + "px"; self.typed(); },
      onkeydown: function (ev) { if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); self.sendText(); } },
      onpaste: function (ev) {
        var files = ev.clipboardData && ev.clipboardData.files;
        if (files && files.length && self.images && /^image\//.test(files[0].type)) { ev.preventDefault(); self.sendPhoto(files[0]); }
      } });
    this.uploadBar = h("div", { class: "upload hidden" });
    this.fileIn = h("input", { type: "file", accept: "image/*", class: "hidden", onchange: function () { var f = self.fileIn.files[0]; self.fileIn.value = ""; if (f) self.sendPhoto(f); } });
    this.attachBtn = iconBtn("image", "Send a photo", function () { self.fileIn.click(); });
    this.attachBtn.classList.add("hidden");
    var send = h("button", { class: "send", title: "Send", "aria-label": "Send", onclick: function () { self.sendText(); } }, svg(ICON.send));
    this.emoji = emojiPicker(this.box, function () { var b = self.box; b.style.height = "auto"; b.style.height = Math.min(160, b.scrollHeight) + "px"; self.typed(); });
    return h("div", { class: "compose" }, this.uploadBar, this.emoji.panel, h("div", { class: "line" }, this.attachBtn, this.box, this.fileIn, this.emoji.button, send));
  };
  ST.typed = function () {
    var now = Date.now();
    if (!this.box.value.trim() || now - this.typedAt < 4000) return;
    this.typedAt = now;
    call("POST", "chat/typing", {}).catch(function () { });
  };
  ST.post = function (body) {
    var self = this;
    return call("POST", "chat/send", body).then(function (d) {
      if (d.message) self.add([d.message]);
      self.draw(); self.scrollEnd(); refreshSoon();
    });
  };
  ST.sendText = function () {
    var text = this.box.value.trim();
    if (!text) return;
    this.box.value = ""; this.box.style.height = "auto";
    var p = { text: text, failed: false };
    this.pending.push(p);
    this.draw(); this.scrollEnd();
    this.deliver(p);
  };
  ST.deliver = function (p) {
    var self = this;
    this.post({ body: p.text }).then(function () {
      var i = self.pending.indexOf(p);
      if (i >= 0) self.pending.splice(i, 1);
      self.draw();
    }).catch(function (e) { p.failed = true; self.draw(); toast(e.message); });
  };
  ST.retry = function (p) { p.failed = false; this.draw(); this.deliver(p); };
  ST.sendPhoto = function (file) {
    var self = this, caption = this.box.value.trim(), bar = h("progress", { max: 100, value: 0 });
    this.box.value = "";
    this.uploadBar.replaceChildren("Sending the photo… ", bar);
    this.uploadBar.classList.remove("hidden");
    var done = function () { self.uploadBar.classList.add("hidden"); };
    shrink(file).then(function (f) {
      return call("POST", "chat/image", {}).then(function (signed) {
        if (f.size > signed.max_bytes) throw new Error("That's too big to send (up to " + Math.round(signed.max_bytes / 1048576) + " MB).");
        return upload(signed, f, function (x) { bar.value = Math.round(x * 100); });
      });
    }).then(function (result) { return self.post({ body: caption, image: result }); }).then(done).catch(function (e) {
      done();
      if (caption && !self.box.value) self.box.value = caption;
      toast(e.message || "Couldn't send it.");
    });
  };

  // ================================================================================================ battery
  function batteryShown(b) { return b && !b.hint && b.level != null && Date.now() - b.at_ms < 2 * 3600000 ? b : null; }
  function batteryColour(l) { return l <= 15 ? "#DC2626" : l <= 30 ? "#D97706" : "#16A34A"; }
  // A battery drawn to the level (like the app's BatteryGlyph): outline, nub, coloured fill, a bolt while charging;
  // off = no fresh level: grey and crossed out.
  function batteryGlyph(level, charging, width, off) {
    var NS = "http://www.w3.org/2000/svg", s = document.createElementNS(NS, "svg");
    var lv = Math.max(0, Math.min(100, level || 0)), col = off ? "currentColor" : batteryColour(lv);
    s.setAttribute("viewBox", "0 0 28 14"); s.setAttribute("width", width || 26); s.setAttribute("height", Math.round((width || 26) / 2));
    s.setAttribute("class", "batt-glyph"); s.setAttribute("aria-hidden", "true");
    function el(tag, a) { var e = document.createElementNS(NS, tag); Object.keys(a).forEach(function (k) { e.setAttribute(k, a[k]); }); s.appendChild(e); return e; }
    el("rect", { x: 0.9, y: 0.9, width: 23.2, height: 12.2, rx: 3, fill: "none", stroke: "currentColor", "stroke-width": 1.6, opacity: 0.75 });
    el("rect", { x: 25, y: 4.5, width: 2.2, height: 5, rx: 1, fill: "currentColor", opacity: 0.75 });
    if (lv > 0) el("rect", { x: 2.6, y: 2.6, width: Math.max(1.5, 19.8 * lv / 100), height: 8.8, rx: 1.6, fill: col, opacity: off ? 0.3 : 1 });
    if (off) {
      el("path", { d: "M5 13.6 20 .4", fill: "none", stroke: "var(--panel2)", "stroke-width": 4, "stroke-linecap": "round" });
      el("path", { d: "M5 13.6 20 .4", fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round" });
    } else if (charging) el("path", { d: "M14.2 1.6 8.6 7.7h3.6l-1.4 4.7 5.6-6.2h-3.6z", fill: "currentColor", stroke: "var(--panel)", "stroke-width": 1.1, "stroke-linejoin": "round" });
    return s;
  }

  // ================================================================================================ menus, dialogs
  var openMenu = null, openAnchor = null;
  function closeMenu() { if (openMenu) { openMenu.remove(); openMenu = null; openAnchor = null; } }
  // A click anywhere else closes it — not the very click on the button that opened it.
  document.addEventListener("click", function (e) {
    if (openMenu && !openMenu.contains(e.target) && !(openAnchor && openAnchor.contains && openAnchor.contains(e.target))) closeMenu();
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { closeMenu(); var v = document.querySelector(".veil,.viewer"); if (v) v.remove(); } });
  function menu(anchor, items, emojis, onEmoji, x, y) {
    closeMenu();
    var m = h("div", { class: "menu", onclick: function (e) { e.stopPropagation(); } });
    if (emojis && emojis.length) m.appendChild(h("div", { class: "emojis" }, emojis.map(function (e) {
      return h("button", { text: e, onclick: function () { closeMenu(); onEmoji(e); } });
    })));
    (items || []).filter(Boolean).forEach(function (it) {
      if (it === "-") { m.appendChild(h("div", { class: "split" })); return; }
      m.appendChild(h("button", { class: it[2] ? "danger" : "", onclick: function () { closeMenu(); it[1](); } },
        it[4] || (it[3] ? svg(ICON[it[3]]) : h("span", { class: "no-ic" })), it[0]));
    });
    document.body.appendChild(m);
    var r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: x, bottom: y, right: x, top: y };
    var left = x != null ? x : r.left, top = y != null ? y : r.bottom + 4;
    left = Math.max(8, Math.min(left, window.innerWidth - m.offsetWidth - 8));
    if (top + m.offsetHeight > window.innerHeight - 8) top = Math.max(8, (y != null ? y : r.top) - m.offsetHeight - 4);
    m.style.left = left + "px"; m.style.top = top + "px";
    openMenu = m;
    openAnchor = anchor && anchor.nodeType === 1 ? anchor : null;
  }
  function dialog(title, text, body, okText, onOk) {
    var veil, close = function () { veil.remove(); };
    var box = h("div", { class: "dialog", onclick: function (e) { e.stopPropagation(); } },
      h("h2", { text: title }), text ? h("p", { text: text }) : null, body,
      h("div", { class: "acts" }, h("button", { class: "btn ghost", text: okText ? "Cancel" : "Close", onclick: close }),
        okText ? h("button", { class: "btn", text: okText, onclick: function () { onOk(close); } }) : null));
    veil = h("div", { class: "veil", onclick: close }, box);
    document.body.appendChild(veil);
    return close;
  }
  function confirmBox(title, text, okText, onOk) { dialog(title, text, null, okText, function (close) { close(); onOk(); }); }

  // ================================================================================================ emoji
  // The same emoji as the phone's picker (user, 11 Dec 2026: hands and people in the light skin tone).
  var EMOJI_GROUPS = [["Smileys", "😀 😃 😄 😁 😆 😅 🤣 😂 🙂 🙃 😉 😊 😇 🥰 😍 🤩 😘 😗 😚 😙 😋 😛 😜 🤪 😝 🤑 🤗 🤭 🤫 🤔 🤐 🤨 😐 😑 😶 😏 😒 🙄 😬 🤥 😌 😔 😪 🤤 😴 😷 🤒 🤕 🤢 🤮 🤧 🥵 🥶 🥴 😵 🤯 🤠 🥳 😎 🤓 🧐 😕 😟 🙁 😮 😯 😲 😳 🥺 😦 😧 😨 😰 😥 😢 😭 😱 😖 😣 😞 😓 😩 😫 🥱 😤 😡 😠 🤬 😈 👿 💀 💩 🤡 👻 👽 🤖 😺 😸 😹 😻 😼 😽 🙀 😿 😾 🙈 🙉 🙊"], ["People & hands", "👍🏻 👎🏻 👌🏻 🤌🏻 🤏🏻 ✌🏻 🤞🏻 🤟🏻 🤘🏻 🤙🏻 👈🏻 👉🏻 👆🏻 👇🏻 ☝🏻 ✋🏻 🤚🏻 🖐🏻 🖖🏻 👋🏻 👏🏻 🙌🏻 👐🏻 🤲🏻 🤝 🙏🏻 ✍🏻 💅🏻 🤳🏻 💪🏻 🦵🏻 🦶🏻 👂🏻 👃🏻 🧠 👀 👁️ 👅 👄 💋 👶🏻 🧒🏻 👦🏻 👧🏻 🧑🏻 👨🏻 👩🏻 🧓🏻 👴🏻 👵🏻 🙋🏻 🙆🏻 🙅🏻 🤷🏻 🤦🏻 🙇🏻 💁🏻 🙎🏻 🙍🏻 💆🏻 💇🏻 🚶🏻 🏃🏻 💃🏻 🕺🏻 👯 🧘🏻 🛀🏻 👪 👫 👬 👭 💏 💑"], ["Hearts", "❤️ 🧡 💛 💚 💙 💜 🤎 🖤 🤍 💔 ❣️ 💕 💞 💓 💗 💖 💘 💝 💟 ♥️ 💌 💯 💢 💥 💫 💦 💨 🕳️ 💬 💭 💤 ✨ 🌟 ⭐ 🔥 🎉"], ["Animals & nature", "🐶 🐱 🐭 🐹 🐰 🦊 🐻 🐼 🐨 🐯 🦁 🐮 🐷 🐸 🐵 🐔 🐧 🐦 🐤 🦆 🦅 🦉 🦇 🐺 🐗 🐴 🦄 🐝 🐛 🦋 🐌 🐞 🐜 🦗 🕷️ 🦂 🐢 🐍 🦎 🐙 🦑 🦐 🦀 🐡 🐠 🐟 🐬 🐳 🐋 🦈 🐊 🐅 🐆 🦓 🦍 🐘 🦛 🦏 🐪 🐫 🦒 🐃 🐂 🐄 🐎 🐖 🐏 🐑 🐐 🦌 🐕 🐈 🐓 🦃 🦚 🦜 🦢 🕊️ 🐇 🐿️ 🌵 🎄 🌲 🌳 🌴 🌱 🌿 ☘️ 🍀 🍁 🍂 🍃 🌺 🌸 🌼 🌻 🌹 🥀 🌷 💐 🌞 🌝 🌛 🌙 🌎 🪐 ⚡ ☀️ 🌤️ ⛅ 🌥️ 🌦️ 🌧️ ⛈️ 🌩️ 🌨️ ❄️ ☃️ ⛄ 🌬️ 🌈 ☔ 🌊"], ["Food & drink", "🍏 🍎 🍐 🍊 🍋 🍌 🍉 🍇 🍓 🍈 🍒 🍑 🥭 🍍 🥥 🥝 🍅 🍆 🥑 🥦 🥬 🥒 🌶️ 🌽 🥕 🧄 🧅 🥔 🍠 🥐 🍞 🥖 🧀 🥚 🍳 🥞 🥓 🍗 🍖 🌭 🍔 🍟 🍕 🥪 🌮 🌯 🥗 🍝 🍜 🍲 🍛 🍣 🍱 🥟 🍤 🍙 🍚 🍘 🍥 🥮 🍢 🍡 🍧 🍨 🍦 🥧 🧁 🍰 🎂 🍮 🍭 🍬 🍫 🍿 🍩 🍪 🥜 🍯 🥛 ☕ 🍵 🧃 🥤 🍶 🍺 🍻 🥂 🍷 🥃 🍸 🍹 🧉 🧊 🥄 🍴 🍽️"], ["Activities", "⚽ 🏀 🏈 ⚾ 🥎 🎾 🏐 🏉 🥏 🎱 🏓 🏸 🏒 🏑 🥍 🏏 ⛳ 🏹 🎣 🥊 🥋 🎽 🛹 ⛸️ 🥌 🎿 ⛷️ 🏂 🏋️ 🤸 ⛹️ 🤺 🤾 🏌️ 🏇 🏊 🚴 🏆 🥇 🥈 🥉 🏅 🎖️ 🎗️ 🎫 🎟️ 🎪 🎭 🎨 🎬 🎤 🎧 🎼 🎹 🥁 🎷 🎺 🎸 🎻 🎲 ♟️ 🎯 🎳 🎮 🎰 🧩 🎈 🎁 🎀 🎊 🪅 🎆"], ["Travel & places", "🚗 🚕 🚙 🚌 🚎 🏎️ 🚓 🚑 🚒 🚐 🚚 🚛 🚜 🛵 🏍️ 🛺 🚲 🛴 🚨 🚔 🚍 🚘 🚖 🚡 🚠 🚟 🚃 🚋 🚞 🚝 🚄 🚅 🚈 🚂 🚆 🚇 🚊 🚉 ✈️ 🛫 🛬 🚀 🛸 🚁 🛶 ⛵ 🚤 🛥️ 🛳️ ⛴️ 🚢 ⚓ ⛽ 🚧 🚦 🚥 🗺️ 🗿 🗽 🗼 🏰 🏯 🏟️ 🎡 🎢 🎠 ⛲ ⛱️ 🏖️ 🏝️ 🏜️ 🌋 ⛰️ 🏔️ 🗻 🏕️ ⛺ 🏠 🏡 🏘️ 🏗️ 🏭 🏢 🏬 🏣 🏤 🏥 🏦 🏨 🏪 🏫 🏩 💒 🏛️ ⛪ 🕌 🛕 🕍 🕋 ⛩️ 🌅 🌄 🌠 🎇 🌇 🌆 🏙️ 🌃"], ["Objects", "⌚ 📱 💻 ⌨️ 🖥️ 🖨️ 🖱️ 💽 💾 💿 📀 📷 📸 📹 🎥 📞 ☎️ 📺 📻 🎙️ ⏰ ⏳ 📡 🔋 🔌 💡 🔦 🕯️ 💸 💵 💴 💶 💷 💰 💳 💎 ⚖️ 🔧 🔨 🛠️ ⛏️ 🔩 ⚙️ 🧱 🔫 💣 🔪 🗡️ ⚔️ 🛡️ 🔮 📿 💈 ⚗️ 🔭 🔬 💊 💉 🩸 🧬 🦠 🧪 🌡️ 🧹 🧺 🧻 🚽 🚿 🛁 🔑 🗝️ 🚪 🛋️ 🛏️ 🧸 🖼️ 🛍️ 🛒 🎁 ✉️ 📩 📦 🏷️ 📜 📃 📄 📑 📊 📈 📉 📆 📅 🗓️ 📇 🗃️ 🗳️ 🗄️ 📋 📁 📂 📰 📓 📔 📒 📕 📗 📘 📙 📚 📖 🔖 🔗 📎 📐 📏 📌 📍 ✂️ 🖊️ 🖋️ ✒️ 🖌️ 🖍️ 📝 ✏️ 🔍 🔎 🔏 🔐 🔒 🔓"], ["Symbols", "✅ ☑️ ✔️ ❌ ❎ ➕ ➖ ➗ ✖️ ♾️ ‼️ ⁉️ ❓ ❔ ❕ ❗ 〰️ ⚠️ 🚸 ⛔ 🚫 🔞 📵 🚭 ♻️ 🔰 🔱 ⭕ 🛑 💤 🆗 🆕 🆒 🆓 🆙 🆘 🔝 🔜 🔛 🔚 🔙 ⬆️ ↗️ ➡️ ↘️ ⬇️ ↙️ ⬅️ ↖️ ↕️ ↔️ ↩️ ↪️ 🔄 🔃 🎵 🎶 💲 ©️ ®️ ™️ 🔴 🟠 🟡 🟢 🔵 🟣 🟤 ⚫ ⚪ 🟥 🟧 🟨 🟩 🟦 🟪 🟫 ⬛ ⬜ 🔶 🔷 🔸 🔹 🔺 🔻 💠 🔘 🔳 🔲 🏁 🚩 🎌 🏴 🏳️ 🏳️‍🌈 🇮🇳"]];
  var RECENT_KEY = "syncup_talk_emoji_recent";
  function recentEmoji() { try { var r = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); return Array.isArray(r) ? r : []; } catch (e) { return []; } }
  function rememberEmoji(e) {
    try {
      var r = recentEmoji().filter(function (x) { return x !== e; });
      r.unshift(e);
      localStorage.setItem(RECENT_KEY, JSON.stringify(r.slice(0, 40)));
    } catch (x) { /* private mode */ }
  }
  // The emoji button + its panel above the message box. Recent is always the first tab (opened first once there are
  // some); the panel stays open while picking — the button again, or Escape in the box, closes it.
  function emojiPicker(box, changed) {
    var open = false, tab = 0, recent = [];
    var tabs = h("div", { class: "emoji-tabs" });
    var grid = h("div", { class: "emoji-grid" });
    var panel = h("div", { class: "emoji-panel hidden" }, tabs, grid);
    var btn = iconBtn("smile", "Emoji", function () { toggle(!open); });
    // Pressing an emoji or a tab keeps the cursor where it is in the box.
    panel.addEventListener("mousedown", function (ev) { ev.preventDefault(); });
    function put(e) {
      var a = box.selectionStart, b = box.selectionEnd;
      if (a == null) box.value += e; else box.setRangeText(e, a, b, "end");
      rememberEmoji(e);
      changed();
    }
    function draw() {
      var names = ["Recent"].concat(EMOJI_GROUPS.map(function (g) { return g[0].split(" & ")[0]; }));
      tabs.replaceChildren.apply(tabs, names.map(function (n, i) {
        return h("button", { class: i === tab ? "on" : "", text: n, title: i ? EMOJI_GROUPS[i - 1][0] : "Emoji you used",
          onclick: function () { tab = i; draw(); grid.scrollTop = 0; } });
      }));
      var list = tab === 0 ? recent : EMOJI_GROUPS[tab - 1][1].split(" ");
      if (!list.length) return grid.replaceChildren(h("div", { class: "emoji-none", text: "Emoji you use show here" }));
      grid.replaceChildren.apply(grid, list.map(function (e) {
        return h("button", { text: e, title: e, onclick: function () { put(e); } });
      }));
    }
    function toggle(on) {
      open = on;
      panel.classList.toggle("hidden", !open);
      btn.classList.toggle("on", open);
      btn.title = open ? "Close emoji" : "Emoji";
      if (open) {
        recent = recentEmoji();  // read once per opening, so the list doesn't jump while picking
        tab = recent.length ? 0 : 1;
        draw();
      }
      box.focus();
    }
    box.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && open) { ev.stopPropagation(); toggle(false); } });
    return { button: btn, panel: panel, close: function () { if (open) toggle(false); } };
  }

  // ================================================================================================ GIF links
  // A GIF's link, as the phone takes it: a Giphy page or file (by its ID, sent as Giphy's own MP4), a Gifer page, or
  // any direct .gif / .mp4 / .webp file. Cloudinary fetches it itself and keeps it as a looping MP4.
  function gifLink(raw) {
    var s = (raw || "").trim(), u;
    if (!/^https?:\/\//i.test(s)) return null;
    try { u = new URL(s); } catch (e) { return null; }
    var host = u.hostname.toLowerCase(), segs = u.pathname.split("/").filter(Boolean), id = null;
    if (/(^|\.)giphy\.com$/.test(host)) {
      if (["gifs", "stickers"].indexOf(segs[0]) >= 0 && segs[1]) id = segs[1].split("-").pop();
      else if (segs.indexOf("media") >= 0) id = segs[segs.indexOf("media") + 1];
      else if (segs[0] === "embed") id = segs[1];
      else if (/^i\./.test(host) && segs.length) id = segs[segs.length - 1].replace(/\.[a-z0-9]+$/i, "");
      if (id && /^v1\./.test(id)) id = segs[segs.indexOf("media") + 2];
      return id && /^[A-Za-z0-9]{8,40}$/.test(id) ? { url: "https://media.giphy.com/media/" + id + "/giphy.mp4", mp4: true } : null;
    }
    if (/(^|\.)gifer\.com$/.test(host) && !/^i\./.test(host)) {
      id = segs[segs.length - 1];
      return id && /^[A-Za-z0-9]{2,12}$/.test(id) && /[A-Z0-9]/.test(id) ? { url: "https://i.gifer.com/" + id + ".gif", mp4: false } : null;
    }
    if (/\.(gif|mp4|webp)$/i.test(u.pathname)) return { url: s, mp4: /\.mp4$/i.test(u.pathname) };
    return null;
  }

  // ================================================================================================ live
  function startRelay() {
    var ws = null, wait = 2000, stopped = false, asking = {}, keepAlive = null, last = null, rooms = {}, timer = 0;  // rooms: a call's room
    function connect() {
      timer = 0;
      if (stopped) return;
      call("GET", "live/ticket").then(function (t) {
        if (stopped) return;
        last = t;
        ws = new WebSocket(t.url + "?ticket=" + encodeURIComponent(t.ticket));
        ws.onopen = function () {
          wait = 2000; checkOnline(); calls.checkNow();
          Object.keys(rooms).forEach(function (r) { ws.send(JSON.stringify({ t: "join", room: r })); if (rooms[r].back) rooms[r].back(); });
        };
        ws.onmessage = function (e) {
          var m; try { m = JSON.parse(e.data); } catch (x) { return; }
          if (m.t === "who" && asking[m.room]) { asking[m.room](m); delete asking[m.room]; return; }
          if (m.t === "msg" && rooms[m.room]) { rooms[m.room].on(m); return; }
          if (m.t === "msg") onLive(m);
        };
        ws.onclose = function () { ws = null; if (!stopped) { if (calls.busy()) wait = 1000; later(); } };
      }).catch(function () { if (!stopped) later(); });
    }
    function later() { clearTimeout(timer); timer = setTimeout(connect, wait); wait = Math.min(wait * 2, 60000); }
    // The internet is back: don't sit out the wait, which may have grown to a minute.
    function back() { if (timer && !stopped) { clearTimeout(timer); wait = 2000; connect(); } }
    window.addEventListener("online", back);
    // Every minute something is said to the relay: an old ticket gets the line closed, and a new one is fetched (or
    // none, once this browser is logged out).
    keepAlive = setInterval(function () { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ t: "ping" })); }, 60000);
    connect();
    return {
      up: function () { return !!(ws && ws.readyState === 1); },
      ticket: function () { return last; },
      // A call's own room: [on] gets its messages, [back] runs when the line comes back after a drop.
      join: function (room, on, back) { rooms[room] = { on: on, back: back }; if (ws && ws.readyState === 1) ws.send(JSON.stringify({ t: "join", room: room })); },
      leave: function (room) { delete rooms[room]; if (ws && ws.readyState === 1) ws.send(JSON.stringify({ t: "leave", room: room })); },
      send: function (room, data) { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ t: "pub", room: room, data: data })); },
      who: function (room) {
        return new Promise(function (resolve, reject) {
          if (!ws || ws.readyState !== 1) return reject(new Error("off"));
          asking[room] = resolve;
          ws.send(JSON.stringify({ t: "who", room: room }));
          setTimeout(function () { if (asking[room]) { delete asking[room]; reject(new Error("no answer")); } }, 5000);
        });
      },
      stop: function () { stopped = true; clearTimeout(timer); window.removeEventListener("online", back); clearInterval(keepAlive); if (ws) ws.close(); },
    };
  }

  function onLive(m) {
    if (!S) return;
    var d = m.data || {}, t = S.thread;
    if (d.kind === "typing") {
      if (m.room.indexOf("pesu:") === 0 && t && t.type === "chat" && t.id === d.chat) {
        t.typing = d.what === "stop" ? null : { what: d.what, until: Date.now() + 6000 };
        t.online = true;
        t.draw();
      } else if (m.room.indexOf("pg:") === 0 && t && t.type === "group" && t.id === d.group) {
        var acct = parseInt(String(m.from || "").replace("acct:", ""), 10);
        if (acct && acct !== t.meAccount) { t.typing = d.what === "stop" ? null : { what: d.what, account: acct, until: Date.now() + 6000 }; t.draw(); }
      }
      return;
    }
    if (d.kind === "call" && m.from === "server" && d.call) { calls.onCall(d.call); return; }
    if (d.kind !== "pesu" || m.from !== "server") return;
    if (d.what === "web_out") { if (d.link === S.link) loggedOut(); return; }
    var end = t ? t.atEnd() : false;
    if (m.room.indexOf("pg:") === 0) {
      var here = t && t.type === "group" && t.id === d.group;
      if (d.what === "message" && d.msg) {
        if (here) { t.add([d.msg]); t.draw(); if (end) t.scrollEnd(); }
        if (!(d.msg.from && S.me && d.msg.from.code === S.me.code)) notify("group", d.group, d.msg);
      } else if (here && d.what === "edited" && d.msg) { replaceMsg(t, d.msg); }
      else if (here && d.what === "deleted") { t.messages = t.messages.filter(function (x) { return x.id !== d.id; }); t.draw(); }
      else if (here && d.what === "reacted") { setReacts(t, d.id, d.reactions); }
      else if (here && d.what === "seen") { t.members.forEach(function (x) { if (x.account === d.account) x.read = Math.max(x.read, d.upto); }); }
      if (d.what !== "seen" && d.what !== "reacted") refreshSoon();
      return;
    }
    var mine = t && t.type === "chat" && t.id === d.chat;
    if (d.what === "message" || d.what === "request" || d.what === "accepted") {
      // Their new message (only "this chat changed" comes live): fetch it, then tell the person.
      if (mine && !document.hidden) t.poll();  // read only while it's showing
      refreshList().then(function () {
        var c = S && S.chats.concat(S.requests).find(function (x) { return x.id === d.chat; });
        if (c && c.last && !c.last.mine && c.unread && d.what !== "accepted") notify("chat", d.chat, c.last);
      });
      return;
    }
    if (d.what === "sent" && d.msg) {
      if (mine) { t.add([d.msg]); t.draw(); if (end) t.scrollEnd(); }
    } else if (mine && d.what === "seen") { if (t.chat) t.chat.peer_read = Math.max(t.chat.peer_read || 0, d.upto || 0); t.draw(); return; }
    else if (mine && d.what === "edited" && d.msg) { replaceMsg(t, d.msg); }
    else if (mine && d.what === "deleted") { t.messages = t.messages.filter(function (x) { return x.id !== d.id; }); t.draw(); }
    else if (mine && d.what === "peer_deleted") { t.messages.forEach(function (x) { if (x.id === d.id) x.peer_deleted = true; }); t.draw(); return; }
    else if (mine && d.what === "reacted") { setReacts(t, d.id, d.reactions); }
    else if (d.what === "battery") { if (mine && t.chat) { t.chat.peer_battery = d.battery; t.drawHead(); } return; }
    refreshSoon();
  }
  function replaceMsg(t, msg) { var i = t.messages.findIndex(function (x) { return x.id === msg.id; }); if (i >= 0) t.messages[i] = msg; else t.add([msg]); t.draw(); }
  function setReacts(t, id, reactions) { t.messages.forEach(function (x) { if (x.id === id) x.reactions = reactions || []; }); t.draw(); }

  function checkOnline() {
    if (!S || !relay || !relay.up()) return;
    // The list (user, 12 Dec 2026: the dot everywhere a person shows, like the phone).
    var codes = [], seen = {};
    S.chats.concat(S.requests).forEach(function (c) { var k = c.peer && c.peer.code; if (k && !seen[k] && codes.length < 40) { seen[k] = 1; codes.push(k); } });
    var asks = codes.map(function (code) {
      return relay.who("pesu:" + code).then(function (r) { return [code, (r.subs || r.people || []).length > 0]; }, function () { return [code, !!S.online[code]]; });
    });
    if (S.support) asks.push(relay.who("agents").then(function (r) { return ["#agents", (r.subs || r.people || []).length > 0]; }, function () { return ["#agents", S.agentsOn]; }));
    Promise.all(asks).then(function (res) {
      if (!S) return;
      var changed = false;
      res.forEach(function (x) {
        if (x[0] === "#agents") { if (S.agentsOn !== x[1]) { S.agentsOn = x[1]; changed = true; } }
        else if (!!S.online[x[0]] !== x[1]) { S.online[x[0]] = x[1]; changed = true; }
      });
      if (changed) { drawList(); if (S.thread && S.thread.type === "support") S.thread.drawHead(); }
    });
    var t = S.thread;
    if (t && t.type === "chat" && t.chat && t.chat.peer) {
      var code = t.chat.peer.code;
      relay.who("pesu:" + code).then(function (r) {
        var now = (r.subs || r.people || []).length > 0;
        if (t.online && !now) t.wentAt = Date.now();
        t.online = now; S.online[code] = now;
        if (!t.closed) t.drawHead();
      }).catch(function () { });
    }
  }

  function notifySupport(last) {
    if (!window.Notification || Notification.permission !== "granted") return;
    var t = S && S.thread;
    if (t && t.type === "support" && !document.hidden) return;
    try {
      var n = new Notification("SyncUp Support", { body: last.body ? preview({ text: last.body }) : last.image ? "Photo" : "New message", tag: "talk-support", icon: root.ownerDocument.querySelector("link[rel=icon]").href });
      n.onclick = function () { window.focus(); openChat("support", 0); n.close(); };
    } catch (e) { /* some browsers only allow notifications from a service worker */ }
  }

  // ---- browser notifications: only while this tab isn't showing (or another chat is open)
  function notify(type, id, msg) {
    if (!window.Notification || Notification.permission !== "granted") return;
    var t = S.thread, open = t && t.type === type && t.id === id;
    if (open && !document.hidden) return;
    var title = "Talk", who = "";
    if (type === "chat") {
      var c = S.chats.concat(S.requests).find(function (x) { return x.id === id; });
      if (c && c.locked) {
        try {
          var nl = new Notification("Talk", { body: "You got 1 new message", tag: "talk-locked", icon: root.ownerDocument.querySelector("link[rel=icon]").href });
          nl.onclick = function () { window.focus(); openChat("chat", id); nl.close(); };
        } catch (e) { /* service-worker-only browsers */ }
        return;
      }
      title = c ? label(c.peer) : "New message";
    } else {
      var g = S.groups.find(function (x) { return x.id === id; });
      if (g && g.muted) return;
      title = g ? g.name : "Group";
      who = (msg.from && msg.from.name) ? msg.from.name + ": " : "";
    }
    try {
      var n = new Notification(title, { body: who + preview(msg), tag: "talk-" + type + "-" + id, icon: root.ownerDocument.querySelector("link[rel=icon]").href });
      n.onclick = function () { window.focus(); openChat(type, id); n.close(); };
    } catch (e) { /* some browsers only allow notifications from a service worker */ }
  }

  // ================================================================================================ calls (calls.js)
  var SUPPORT = { code: "support", name: "SyncUp Support" };
  var calls = window.TalkCalls({
    h: h, svg: svg, label: label, toast: toast, call: call,
    avatar: function (name, key) { return key === "support" ? h("div", { class: "avatar support" }, svg(ICON.support)) : avatar(name, key); },
    // Signed in: support may be calling too (the chat with admin).
    nows: function () { return S && S.me && S.me.account ? ["pesu/calls/now", "chat/calls/now"] : ["pesu/calls/now"]; },
    relay: function () { return relay || { up: function () { return false; }, send: function () { }, join: function () { }, leave: function () { }, ticket: function () { return null; } }; },
    clock: function (s) { s = Math.max(0, Math.floor(s)); return (s >= 3600 ? Math.floor(s / 3600) + ":" + two(Math.floor(s % 3600 / 60)) : Math.floor(s / 60)) + ":" + two(s % 60); },
    icon: function () { return root.ownerDocument.querySelector("link[rel=icon]").href; },
    // The page is closing: one last word to the server, sent even so.
    last: function (path, body, skip) {
      if (!skip) fetch(API + path, { method: "POST", keepalive: true, headers: { "X-Talk-Web": token, "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(function () { });
    },
  });

  // ================================================================================================ start
  if (root.getAttribute("data-on") !== "1") { showOff(); return; }
  if (!token) { showLink(); return; }
  call("GET", "state", null, WEB).then(function (s) { if (s.state === "linked") startApp(s); else showLink(); }).catch(function () { showLink(); });
})();
