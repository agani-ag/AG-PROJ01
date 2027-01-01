/* SyncUp Share on the web: a big file as an ordinary download (share.js "stream"; user, 1 Jan 2027). The page hands over
 * a stream and opens /share/save/<id>; the browser downloads that address straight into Downloads while the file comes
 * from the other device. Nothing is fetched from the server and nothing is kept. Served at /share/save-worker.js. */
const waiting = new Map();
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("message", (e) => {
  const d = e.data;
  if (d && d.t === "file") { waiting.set(d.id, d); e.ports[0].postMessage("ready"); }
  // { t: "stay" } every few seconds keeps this worker awake while a file is on its way.
});
self.addEventListener("fetch", (e) => {
  const m = /^\/share\/save\/([a-z0-9]+)$/.exec(new URL(e.request.url).pathname), f = m && waiting.get(m[1]);
  if (!f) return;
  waiting.delete(m[1]);
  e.respondWith(new Response(f.stream, { headers: {
    "Content-Type": "application/octet-stream", "Content-Length": String(f.size), "X-Content-Type-Options": "nosniff",
    "Content-Disposition": "attachment; filename*=UTF-8''" + encodeURIComponent(f.name).replace(/['()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase()),
  } }));
});
