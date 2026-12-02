"""SyncUp Live (user, 2 Dec 2026): tickets for the live relay — a Cloudflare Worker (cloudflare/live-relay) that phones
and the admin portal connect OUT to with a WebSocket. PythonAnywhere can't hold WebSockets, and never needs to call
the relay: it only signs short tickets (HMAC-SHA256 with LIVE_SECRET, which the Worker shares) saying which ROOMS
someone listens to, may join and may send to. Only signals go through the relay (something changed, typing, who's
online, a Together activity's state) — content still goes through this API. No LIVE_URL / LIVE_SECRET = no relay:
the app keeps polling + pushes.

Rooms:  acct:<id> (an account's phones)  ·  agents (support agents and the admin portal)  ·  pesu:<code> (a Pesu ID)
        dev:<id> (one install)  ·  room:<anything> (Share and Together activities: whoever knows the name)
"""
import base64
import hashlib
import hmac
import json
import time

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .admin_views import superuser_required
from .models import AppConfig, AppDevice

TTL = 60 * 60  # an hour; the app fetches a new ticket when it reconnects


def configured():
    return bool(getattr(settings, "LIVE_URL", "") and getattr(settings, "LIVE_SECRET", ""))


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_ticket(sub, listen, join=(), pub=(), ttl=TTL, secret=None, now=None):
    claims = {"sub": sub, "listen": list(listen), "join": list(join), "pub": list(pub),
              "exp": int((now or time.time()) + ttl)}
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new((secret or settings.LIVE_SECRET).encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(sig)}", claims


def _answer(sub, listen, join, pub):
    ticket, claims = make_ticket(sub, listen, join, pub)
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
    (any install). Each adds its rooms."""
    if not configured():
        return JsonResponse({"error": "Live isn't set up."}, status=503)
    from . import pesu  # Pesu's own rules for who is who (a key alone, or the account's ID)

    user, account, refused = pesu._resolve(request)
    if refused:
        return refused
    device = _device(request)
    cfg = AppConfig.load()
    listen, pub = [], ["room:*"]
    if account is not None:
        listen.append(f"acct:{account.id}")
        pub.append(f"acct:{account.id}")
        if cfg.chat_enabled:
            pub.append("agents")
            if account.admin_chat_mode:
                listen.append("agents")
                pub.append("acct:*")
    if user is not None and not user.banned_at and cfg.pesu_enabled:
        listen.append(f"pesu:{user.code}")
        pub.append("pesu:*")
    if device is not None:
        listen.append(f"dev:{device.id}")
    if not listen:
        return JsonResponse({"error": "Who are you?"}, status=401)
    sub = listen[0]
    return _answer(sub, listen, ["room:*"], pub)


@require_GET
@superuser_required
def console_ticket(request):
    """The admin portal's ticket: it hears the support agents' room and can nudge any account's phones."""
    if not configured():
        return JsonResponse({"error": "Live isn't set up."}, status=503)
    return _answer(f"admin:{request.user.get_username()}", ["agents"], [], ["agents", "acct:*"])
