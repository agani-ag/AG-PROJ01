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
directly. `GET /ice?ticket=…` gives them Cloudflare's STUN address (free) and, when a call relay is set up (below), a
login for it.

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

Calls between people who aren't connected in People go only through a call relay, so nobody sees the other's internet
address. It also helps when two networks can't connect directly. Without it, those calls say that the relay isn't
switched on.

It's **Metered's free plan** (no card). `METERED_DOMAIN` is in `wrangler.toml`; the key is a secret. In this folder
(PowerShell: `npx.cmd` instead of `npx`):

```bash
npx wrangler@4 secret put METERED_API_KEY      # paste METERED_API_KEY from the backend's .env
npx wrangler@4 deploy
```

Its free traffic is limited, and when it's used up those calls don't connect until the next month (nothing is billed).
See the plan's limit and the use at dashboard.metered.ca. Metered counts what goes in and what comes out, so these are
rough: a voice call through the relay about 0.2 GB an hour, a video call about 2 GB an hour. Direct calls (people
connected in People, when their networks allow it) use none of it. To keep it small:

- a video call's picture through the relay is lighter: `RELAY_VIDEO_KBPS` in `wrangler.toml`;
- files straight between two devices (SyncUp Share → Computer, `/share`) go direct; through the relay only
  `RELAY_FILE_MB` in one connection, and the rest waits for a direct one;
- `/share` is open to anybody, so it never gets Metered's login: only the phone's side brings the relay.

Changing those two numbers needs only `npx wrangler@4 deploy`, no app update. To switch the relay off:
`npx wrangler@4 secret delete METERED_API_KEY`.

Cloudflare's own relay (Realtime TURN, 1,000 GB a month free) needs a payment card. If that's ever wanted: create a TURN
key there and set `TURN_KEY_ID` and `TURN_KEY_API_TOKEN` as secrets; it's then used instead of Metered.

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
