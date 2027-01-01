"""SyncUp Live (user, 2 Dec 2026): tickets for the live relay — a Cloudflare Worker (cloudflare/live-relay) that phones
and the admin portal connect OUT to with a WebSocket. PythonAnywhere can't hold WebSockets: it signs short tickets
(HMAC-SHA256 with LIVE_SECRET, which the Worker shares) saying which ROOMS someone listens to, may join and may send
to, and it can [publish] a signal itself (POST to the relay; .workers.dev is on PythonAnywhere's allowlist). Only
signals go through the relay (something changed, typing, who's online, a Together activity's state, a remote's key)
— content still goes through this API. No LIVE_URL / LIVE_SECRET = no relay: the app keeps polling + pushes.

Rooms:  all (every open app)  ·  acct:<id> (an account's devices: remote, send to my device, instant sync)
        agents (support agents and the portal)  ·  admin (the portal)  ·  pesu:<code> (a Pesu ID)
        dev:<id> (one install)  ·  room:<anything> (Share and Together: whoever knows the name)
        pg:<group id> (a People group's Talk chat: its members on Talk)
"""
import base64
import hashlib
import hmac
import json
import logging
import time

import requests
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .admin_views import superuser_required
from .auth import json_body
from .models import AppAccount, AppConfig, AppDevice, PesuUser

logger = logging.getLogger(__name__)

TTL = 60 * 60  # an hour; the app fetches a new ticket when it reconnects


def configured():
    return bool(getattr(settings, "LIVE_URL", "") and getattr(settings, "LIVE_SECRET", ""))


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_ticket(sub, listen, join=(), pub=(), ttl=TTL, secret=None, now=None, dev=None):
    claims = {"sub": sub, "listen": list(listen), "join": list(join), "pub": list(pub),
              "exp": int((now or time.time()) + ttl)}
    if dev is not None:
        claims["dev"] = dev
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new((secret or settings.LIVE_SECRET).encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(sig)}", claims


def _http_base():
    url = settings.LIVE_URL
    url = "https://" + url[len("wss://"):] if url.startswith("wss://") else ("http://" + url[len("ws://"):] if url.startswith("ws://") else url)
    return url[:-len("/live")] if url.endswith("/live") else url.rstrip("/")


def publish(room, data, timeout=(3, 5)):
    """The server sends a signal to everyone listening to [room]. Best effort: False (and a log line) when the relay
    isn't set up or can't be reached — nothing may depend on it."""
    if not configured():
        return False
    body = json.dumps({"room": room, "data": data, "ts": int(time.time())}, separators=(",", ":"))
    sig = hmac.new(settings.LIVE_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    try:
        r = requests.post(f"{_http_base()}/publish", data=body.encode(), timeout=timeout,
                          headers={"Content-Type": "application/json", "X-Live-Signature": sig})
        r.raise_for_status()
        return True
    except Exception as e:  # noqa: BLE001
        logger.info("Live publish to %s failed: %s", room, e)
        return False


FAST = (2, 3)  # chat signals: never hold a send for long


def publish_many(items, timeout=FAST):
    """Several (room, data) in one call to the relay (user, 3 Dec 2026: chats over SyncUp Live, quick). A body too big
    for a signal drops the message itself (the apps then fetch it); an older relay gets them one by one."""
    items = [(room, data) for room, data in items if room]
    if not items or not configured():
        return False

    def body_of(rows):
        return json.dumps({"items": [{"room": r, "data": d} for r, d in rows], "ts": int(time.time())},
                          separators=(",", ":"))

    body = body_of(items)
    if len(body.encode()) > 60_000:
        items = [(r, {k: v for k, v in d.items() if k != "msg"}) for r, d in items]
        body = body_of(items)
    sig = hmac.new(settings.LIVE_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    try:
        r = requests.post(f"{_http_base()}/publish", data=body.encode(), timeout=timeout,
                          headers={"Content-Type": "application/json", "X-Live-Signature": sig})
        if r.status_code == 400:  # a relay from before batches: one by one
            return all([publish(room, data, timeout) for room, data in items])
        r.raise_for_status()
        return True
    except Exception as e:  # noqa: BLE001
        logger.info("Live publish failed: %s", e)
        return False


def chat_message(msg):
    """A new message in a chat with admin — the message itself — to the person's open apps and to every support
    agent and the console, so it shows at once without a fetch. Sent for every new message (signals.py)."""
    from .serializers import chat_message_dict
    publish_many([
        (f"acct:{msg.account_id}", {"kind": "chat", "msg": chat_message_dict(msg)}),
        ("agents", {"kind": "chat", "account": msg.account_id, "msg": chat_message_dict(msg, with_author=True)}),
    ])


def chat_changed(account_id, msg=None, deleted_id=None):
    """A message in a chat with admin was edited ([msg]) or deleted ([deleted_id]): both sides show it at once."""
    from .serializers import chat_message_dict
    if msg is not None:
        user, agents = {"kind": "chat", "edited": chat_message_dict(msg)}, {"kind": "chat", "edited": chat_message_dict(msg, with_author=True)}
    else:
        user, agents = {"kind": "chat", "deleted": deleted_id}, {"kind": "chat", "deleted": deleted_id}
    publish_many([(f"acct:{account_id}", user), ("agents", dict(agents, account=account_id))])


def chat_read(account_id, reader):
    """Read receipts at once: [reader] "user" read support's messages (→ agents), "admin" read the person's (→ their
    apps). Carries the highest read message id (✓✓ up to there)."""
    from django.db.models import Max

    from .models import AppChatMessage
    sender, flag = ("admin", "read_by_user") if reader == "user" else ("user", "read_by_admin")
    upto = AppChatMessage.objects.filter(account_id=account_id, sender=sender, **{flag: True}).aggregate(m=Max("id"))["m"] or 0
    if reader == "user":
        publish("agents", {"kind": "chat", "account": account_id, "read": upto}, timeout=FAST)
    else:
        publish(f"acct:{account_id}", {"kind": "chat", "read": upto}, timeout=FAST)


def config_changed():
    """An admin switch changed (chat, Radio, Pesu, App config): open apps fetch the config at once."""
    publish("all", {"kind": "config"})


def _answer(sub, listen, join, pub, dev=None):
    ticket, claims = make_ticket(sub, listen, join, pub, dev=dev)
    return JsonResponse({"url": settings.LIVE_URL, "ticket": ticket, "exp": claims["exp"], "sub": sub,
                         "listen": claims["listen"]})


def _device(request):
    device_id = request.META.get("HTTP_X_DEVICE_ID", "")
    secret = request.META.get("HTTP_X_DEVICE_SECRET", "")
    if not device_id or not secret:
        return None
    d = AppDevice.objects.filter(device_id=device_id).only("id", "device_secret").first()
    return d if d and d.device_secret and hmac.compare_digest(d.device_secret, secret) else None


@require_GET
def ticket(request):
    """A ticket for this phone: Bearer (signed in), X-Pesu-Key (Pesu, signed out) and/or X-Device-Id + X-Device-Secret
    (any install). Each adds its rooms; every app also hears "all" (banners, settings changes)."""
    if not configured():
        return JsonResponse({"error": "Live isn't set up."}, status=503)
    from . import pesu  # Pesu's own rules for who is who (a key alone, or the account's ID)

    user, account, refused = pesu._resolve(request)
    if refused:
        return refused
    if getattr(request, "talk_web", None) is not None:
        return _web_ticket(user, account)
    device = _device(request)
    cfg = AppConfig.load()
    mine, pub = [], ["room:*"]
    if account is not None:
        mine.append(f"acct:{account.id}")
        pub.append(f"acct:{account.id}")  # its own devices: remote, send to my device, instant sync
    if device is not None:
        mine.append(f"dev:{device.id}")
    # Talk's room once its ID is taken up (rules agreed) and switched on (18+ by date of birth; 3 Dec 2026) — an ID
    # made with the account but not used yet still gets requests as pushes.
    group_rooms = []
    if user is not None and user.adult_at is not None and pesu.reachable(user) and cfg.pesu_enabled:
        mine.append(f"pesu:{user.code}")
        pub.append("pesu:*")
        # Talk → Groups: each People group chat it's in (typing and "seen" go there; the server sends messages).
        from . import talk_groups
        group_rooms = talk_groups.rooms_for(account)
        pub.extend(group_rooms)
    if not mine:
        return JsonResponse({"error": "Who are you?"}, status=401)
    listen = list(mine)
    if account is not None and cfg.chat_enabled:
        pub.append("agents")
        if account.admin_chat_mode:
            listen.append("agents")
            pub.append("acct:*")
    listen.extend(group_rooms)
    listen.append("all")
    return _answer(mine[0], listen, ["room:*"], pub, dev=device.id if device is not None else None)


WEB_TTL = 10 * 60  # a linked browser's ticket is short: logged out from the phone, it stops hearing Talk soon


def _web_ticket(user, account):
    """Talk on the web (talk_web.py): only that person's Talk — their pesu:<code> room and their group chats' rooms.
    Never the account's devices (remote, send to my device). "agents" may be asked who's there (SyncUp Support's
    online dot), like the phone; the support chat itself is polled."""
    from . import pesu, talk_groups
    cfg = AppConfig.load()
    if not (user.adult_at is not None and pesu.reachable(user) and cfg.pesu_enabled):
        return JsonResponse({"error": "Who are you?"}, status=401)
    rooms = [f"pesu:{user.code}"]
    groups = talk_groups.rooms_for(account) if account is not None else []
    # Named like the phone's ticket (acct:<id> signed in): a group chat's phones see who's typing from it.
    sub = f"acct:{account.id}" if account is not None else f"pesu:{user.code}"
    from .talk_web import support_on
    # room:call-<token>: a Talk call's two devices agree on their connection there (talk_calls.py).
    pub = ["pesu:*", "room:call-*"] + groups + (["agents"] if support_on(user) else [])
    ticket, claims = make_ticket(sub, rooms + groups, ["room:call-*"], pub, ttl=WEB_TTL)
    return JsonResponse({"url": settings.LIVE_URL, "ticket": ticket, "exp": claims["exp"], "sub": claims["sub"],
                         "listen": claims["listen"]})


@require_GET
@superuser_required
def console_ticket(request):
    """The admin portal's ticket: it hears the support agents' room and its own alerts, can nudge any account's
    devices, and can see who is online ("who" on all)."""
    if not configured():
        return JsonResponse({"error": "Live isn't set up."}, status=503)
    # room:call-<token>: a call with a person (support_calls.py); the two devices agree on their connection there.
    return _answer(f"admin:{request.user.get_username()}", ["agents", "admin"], ["room:call-*"],
                   ["agents", "acct:*", "all", "room:call-*"])


# --------------------------------------------------------------------------- console → Live page
@superuser_required
def live_page(request):
    from .admin_views import _cloudinary_widget_cfg
    return render(request, "mobileapi/live.html", {"configured": configured(), "relay": _http_base() if configured() else "",
                                                    "cloud_cfg": _cloudinary_widget_cfg()})


@require_POST
@superuser_required
def labels(request):
    """Names for who's online: {people: [{sub, dev}]} → one row per connection, newest phones first."""
    body = json_body(request) or {}
    people = [p for p in (body.get("people") or []) if isinstance(p, dict)][:2000]
    acct_ids = {int(p["sub"][5:]) for p in people if str(p.get("sub", "")).startswith("acct:") and p["sub"][5:].isdigit()}
    dev_ids = {int(p["dev"]) for p in people if str(p.get("dev") or "").isdigit()}
    pesu_codes = {p["sub"][5:] for p in people if str(p.get("sub", "")).startswith("pesu:")}
    accounts = {a.id: a for a in AppAccount.objects.filter(id__in=acct_ids).only("id", "name", "email", "phone")}
    devices = {d.id: d for d in AppDevice.objects.filter(id__in=dev_ids).only("id", "device_model", "app_version", "account_id")}
    pesus = {u.code: u for u in PesuUser.objects.filter(code__in=pesu_codes).only("code", "name")}
    rows = []
    for p in people:
        sub, dev = str(p.get("sub", "")), p.get("dev")
        d = devices.get(int(dev)) if str(dev or "").isdigit() else None
        who, account_id = "Signed out", None
        if sub.startswith("acct:") and sub[5:].isdigit() and int(sub[5:]) in accounts:
            a = accounts[int(sub[5:])]
            who, account_id = a.name or a.email or a.phone or f"Account {a.id}", a.id
        elif sub.startswith("pesu:") and sub[5:] in pesus:
            u = pesus[sub[5:]]
            who = f"Talk {u.shown_code}" + (f" · {u.name}" if u.name else "")
        rows.append({"who": who, "account_id": account_id, "device": d.device_model if d else "",
                     "version": d.app_version if d else "", "device_id": d.id if d else None})
    rows.sort(key=lambda r: (r["account_id"] is None, r["who"].lower()))
    return JsonResponse({"rows": rows})


@require_POST
@superuser_required
def banner(request):
    """A banner on every open app, right now: {title, text, link?, style: "small" | "full", seconds: 1-60 (5),
    image?: an https picture for the full-screen banner}. It shows that long (anyone can close it sooner). Nothing
    is kept — it's for whoever is online."""
    body = json_body(request) or {}
    style = "full" if body.get("style") == "full" else "small"
    try:
        seconds = int(body.get("seconds") or 5)
    except (TypeError, ValueError):
        seconds = 5
    if not 1 <= seconds <= 60:
        return JsonResponse({"error": "Show it for 1 to 60 seconds."}, status=400)
    title = str(body.get("title") or "").strip()[:80]
    text = str(body.get("text") or "").strip()[:300]
    link = str(body.get("link") or "").strip()[:500]
    if not title and not text:
        return JsonResponse({"error": "Write a title or a message."}, status=400)
    if link and not link.startswith(("https://", "http://")):
        return JsonResponse({"error": "The link must start with https://"}, status=400)
    image = str(body.get("image") or "").strip()[:1000]
    if image and not image.startswith("https://"):
        return JsonResponse({"error": "The picture's link must start with https://"}, status=400)
    if not configured():
        return JsonResponse({"error": "Live isn't set up."}, status=503)
    ok = publish("all", {"kind": "banner", "title": title, "text": text, "link": link, "style": style,
                         "seconds": seconds, "image": image if style == "full" else "",
                         "by": request.user.get_username(), "id": int(time.time() * 1000)})
    return JsonResponse({"ok": ok} if ok else {"error": "The relay couldn't be reached. Try again."}, status=200 if ok else 502)
