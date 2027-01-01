/* Calls with people in the admin portal (mobileapi/support_calls.py; user, 1 Jan 2027). The call itself is the same
 * engine as in Talk on the web (static/talk/calls.js); this file is the portal around it:
 *
 * - On every page a person calling support rings as a card in the corner (Answer / Decline). Answering opens the call
 *   in a window of its own, so the portal stays usable during the call and can go to other pages.
 * - App.callPerson(accountId, video) calls someone, in such a window (Messages, the account page: [data-call]).
 * - In that window (call_window.html, <script id="call-start">) this file makes or takes the one call it's for.
 */
(function () {
  "use strict";
  var ticket = document.documentElement.getAttribute("data-relay");
  if (!ticket || !window.App || !App.relay || !window.TalkCalls) return;
  var BASE = ticket.replace(/live\/ticket$/, "");  // "/mobile/": its chat/calls/… paths match the app's
  var COLORS = ["#2563eb", "#7c3aed", "#db2777", "#ea580c", "#059669", "#4f46e5", "#c026d3", "#0284c7"];
  var box = document.getElementById("call-start");

  function h(tag, props) {
    var el = document.createElement(tag), kids = Array.prototype.slice.call(arguments, 2);
    Object.keys(props || {}).forEach(function (k) {
      var v = props[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "style") el.style.cssText = v;
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    });
    kids.forEach(function (kid) { if (kid != null && kid !== false && kid !== "") el.append(kid); });
    return el;
  }
  function svg(path) {
    var s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    s.setAttribute("viewBox", "0 0 24 24"); p.setAttribute("d", path); s.appendChild(p);
    return s;
  }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function api(method, path, body) { return App.fetchJSON(BASE + path, { method: method, body: body }); }

  var host = {
    h: h, svg: svg, call: api,
    toast: function (t) { App.toast(t, "warning"); },
    label: function (p) { return (p && p.name) || "Someone"; },
    avatar: function (name, code) {
      var n = parseInt(String(code || "").replace(/\D/g, ""), 10) || 0;
      return h("div", { class: "avatar", style: "background:" + COLORS[n % COLORS.length], text: (name || "?").trim().charAt(0).toUpperCase() });
    },
    relay: function () { return App.relay; },
    nows: function () { return ["chat/calls/now"]; },
    clock: function (s) { s = Math.max(0, Math.floor(s)); return (s >= 3600 ? Math.floor(s / 3600) + ":" + two(Math.floor(s % 3600 / 60)) : Math.floor(s / 60)) + ":" + two(s % 60); },
    icon: function () { return document.querySelector("link[rel=icon]").href; },
    // The window is closing: one last word to the server, sent even so.
    last: function (path, body, skip) {
      if (!skip) fetch(BASE + path, { method: "POST", keepalive: true, credentials: "same-origin", headers: { "X-CSRFToken": App.csrf(), "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(function () { });
    },
  };

  // ------------------------------------------------------------------------------------------------ on every page
  var windows = {};
  function openWindow(name, query) {
    var w = windows[name];
    if (w && !w.closed) { w.focus(); return; }
    var url = BASE + "call?" + query, left = Math.max(0, (screen.availWidth || 1200) - 500);
    w = windows[name] = window.open(url, name, "popup,width=460,height=720,top=60,left=" + left);
    if (!w) location.href = url;  // this browser opens no windows: the call takes this page
  }

  if (!box) {
    host.answer = function (call, video) { openWindow("syncup-call-" + call.chat, "answer=" + encodeURIComponent(call.id) + (video ? "&video=1" : "")); };
    var ringing = window.TalkCalls(host);
    App.relay.on(function (m) {
      var d = m.data || {};
      if (m.t !== "msg" || d.kind !== "call" || m.from !== "server" || !d.call) return;
      // "admin": I declined in another page of mine.
      if (m.room === "agents" || (m.room === "admin" && App.relay.ticket().sub === "admin:" + d.for)) ringing.onCall(d.call);
    });
    App.relay.onUp(ringing.checkNow);
    App.callPerson = function (id, video) { openWindow("syncup-call-" + id, "to=" + id + (video ? "&video=1" : "")); };
    document.addEventListener("click", function (e) {
      var b = e.target.closest("[data-call]");
      if (b) App.callPerson(b.getAttribute("data-call"), b.hasAttribute("data-video"));
    });
    return;
  }

  // ------------------------------------------------------------------------------------------------ the call's window
  var start = JSON.parse(box.textContent), text = document.getElementById("callText"), buttons = document.getElementById("callAgain");
  var who = start.to;
  function leave() {
    window.close();
    setTimeout(function () { location.href = BASE + "chats" + (who ? "?with=" + who.id : ""); }, 400);  // it wasn't a window of its own
  }
  host.alone = true;
  host.done = function (words) {
    App.relay.keen = false;
    if (!words) { leave(); return; }
    text.textContent = words;
    buttons.hidden = false;
  };
  var calls = window.TalkCalls(host);
  App.relay.keen = true;
  App.relay.on(function (m) {
    var d = m.data || {}, c = calls._now();
    if (m.t === "msg" && m.room === "agents" && m.from === "server" && d.kind === "call" && d.call && c && c.id === d.call.id) calls.onCall(d.call);
  });
  // While this window is there, the portal's pages show a second call but don't ring over this one.
  if (navigator.locks) navigator.locks.request("syncup-ring", function () { return new Promise(function () { }); });
  document.getElementById("callRetry").hidden = !start.to;
  document.getElementById("callRetry").addEventListener("click", function () { location.reload(); });
  document.getElementById("callClose").addEventListener("click", leave);

  var began = false, late = setTimeout(function () { if (!began) { began = true; host.done("SyncUp Live can't be reached. Check the internet and try again."); } }, 15000);
  App.relay.onUp(function () {
    if (began) return;
    began = true;
    clearTimeout(late);
    if (!start.answer) { calls.start("chat/inbox/" + start.to.id + "/call", { code: "acct" + start.to.id, name: start.to.name }, start.video, true); return; }
    calls.take(start.answer, start.video, true).catch(function (e) { host.done(e.message); });
    var named = setInterval(function () {
      var c = calls._now();
      if (!c) return;
      clearInterval(named);
      who = { id: c.call.chat, name: host.label(c.call.peer) };
      document.title = who.name + " · Call";
    }, 200);
  });
})();
