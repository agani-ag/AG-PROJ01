# SyncUp Live relay

The common live engine (user, 2 Dec 2026). Phones and the admin portal open a WebSocket **out** to this Cloudflare
Worker. It passes small signals between them by room: a chat changed, typing, who's online, a Together activity's
state. Messages, files and photos still go through the SyncUp API and Cloudinary. Without the relay, everything works
as before with polling and pushes.

- `worker.js` — the Worker and its one Durable Object (`Hub`).
- `wrangler.toml` — its settings (free plan: SQLite Durable Object).
- Server side: `mobileapi/live.py` signs tickets with `LIVE_SECRET`; the app's engine is `app/.../live/Live.kt`.

## Put it live (once)

1. Create a free Cloudflare account at https://dash.cloudflare.com. If it asks, pick a **workers.dev subdomain**
   (for example `syncup`).
2. On your PC, in this folder:

   ```bash
   cd AG-PROJ01/cloudflare/live-relay
   npx wrangler@4 login          # opens the browser to allow it
   npx wrangler@4 deploy         # prints the address, e.g. https://syncup-live.syncup.workers.dev
   ```

3. Make a long random secret and give it to the Worker:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(36))"
   npx wrangler@4 secret put LIVE_SECRET      # paste the secret when it asks
   ```

4. On PythonAnywhere, add these two lines to `~/AG-PROJ01/.env` (same secret), then reload the web app:

   ```
   LIVE_URL=wss://syncup-live.<your-subdomain>.workers.dev/live
   LIVE_SECRET=<the same secret>
   ```

5. Check:
   - `https://syncup-live.<your-subdomain>.workers.dev/health` shows `ok`;
   - `https://microman2000.pythonanywhere.com/app/v1/config` shows your `live_url`.

To switch it off, remove the two lines from `.env` and reload — the app goes back to polling + pushes.

## Limits (free plan)

Workers: 100,000 requests a day. A phone's connection is one request; its messages are counted much more lightly
while it waits (hibernation). Plenty for SyncUp's size; Cloudflare's dashboard shows the usage.

## Test it on the PC (no account needed)

```bash
printf 'LIVE_SECRET=test-live-secret\n' > .dev.vars     # ignored by git
npx wrangler@4 dev --port 8787 --ip 0.0.0.0 --local
```

Run Django with `LIVE_URL=ws://10.0.2.2:8787/live LIVE_SECRET=test-live-secret` so the emulator reaches it.
