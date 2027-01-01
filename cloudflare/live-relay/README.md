# SyncUp Live relay

The common live engine (user, 2 Dec 2026). Phones and the admin portal open a WebSocket **out** to this Cloudflare
Worker. It passes small signals between them by room: a chat changed, typing, who's online, a Together activity's
state. Messages, files and photos still go through the SyncUp API and Cloudinary. Without the relay, everything works
as before with polling and pushes.

**Groups from anywhere** (1 Jan 2027): a SyncUp Group opened to people who aren't nearby meets in its own room,
`/group/<6 letters>` (`GroupRoom`, one per group, gone 10 minutes after the host leaves). Songs, videos, files and voice
pass through it encrypted by the phones: the relay only sees sealed pieces and keeps nothing. Phones on the same Wi-Fi
send straight to each other instead.

**Talk calls and big files** (1 Jan 2027): two devices find each other through `/live` and then talk to each other
directly. `GET /ice?ticket=…` gives them Cloudflare's STUN address and, when a TURN key is set (below), a login for
Cloudflare's call relay that runs out by itself.

- `worker.js` — the Worker and its two Durable Objects (`Hub`, and `GroupRoom` for groups).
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

## The call relay (TURN), once

Calls between people who aren't connected in People go only through Cloudflare's call relay (Realtime TURN), so nobody
sees the other's internet address. It also helps when two networks can't connect directly. Without it, those calls
say that the relay isn't switched on.

1. Cloudflare dashboard → **Realtime** → **TURN Server** → **Create**; name it `syncup`. It shows a **Turn Token ID** and an
   **API token** (the API token only once).
2. In this folder (PowerShell: `npx.cmd` instead of `npx`):

   ```bash
   npx wrangler@4 secret put TURN_KEY_ID          # paste the Turn Token ID
   npx wrangler@4 secret put TURN_KEY_API_TOKEN   # paste the API token
   npx wrangler@4 deploy
   ```

The first 1,000 GB a month are free, then about $0.05 a GB. A voice call through the relay uses about 60 MB an hour, a
video call about 1 GB an hour. To switch it off: `npx wrangler@4 secret delete TURN_KEY_ID`.

Files sent straight between a phone and a computer (SyncUp Share → Computer, the `/share` page) use it too, but only when
the two can't reach each other directly, and then only files up to 1 GB. `/share` is open to anybody, so its relay logins
are limited to 20 an hour for each internet address and last two hours. Have a look at the use in Cloudflare's dashboard
(Realtime → TURN Server) now and then.

## Limits (free plan)

Workers: 100,000 requests a day. A phone's connection is one request; its messages are counted much more lightly
while it waits (hibernation). Plenty for SyncUp's size; Cloudflare's dashboard shows the usage.

Groups from anywhere count more: what a phone sends up is counted at 20 messages to 1 request (what comes down is free),
so a song is about 9 requests and a 2 GB film about 1,000. When the day's 100,000 are used up, everything on the relay
stops until 00:00 UTC (5:30 in the morning in India): chats fall back to polling, and groups from anywhere say so.
Cloudflare's free plan isn't meant for serving lots of video. If groups with films become common, move to the paid
Workers plan.

## After changing worker.js

Run `npx wrangler@4 deploy` in this folder again. Nothing else changes (same address, same secret). Until then,
"From anywhere" in the app can't open a group; everything else keeps working.

## Test it on the PC (no account needed)

```bash
printf 'LIVE_SECRET=test-live-secret\n' > .dev.vars     # ignored by git
npx wrangler@4 dev --port 8787 --ip 0.0.0.0 --local
```

Run Django with `LIVE_URL=ws://10.0.2.2:8787/live LIVE_SECRET=test-live-secret` so the emulator reaches it.
