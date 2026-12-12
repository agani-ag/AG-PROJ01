"""Talk on the web (user, 12 Dec 2026 — app release 15): Talk in a computer's browser at /talk, like WhatsApp Web.

Linking:
* The page asks for a one-time code (8 letters/digits, shown SYNC-XXXX-XXXX and as a QR holding "syncup-web:<code>").
  It lasts CODE_LIFE and works once; the page gets a new one by itself.
* The phone scans the QR (SyncUp's own scanner, only from Talk → Linked devices) or types the code: POST
  pesu/web/find. The browser shows "Approve on your phone".
* The phone must Approve (after its App lock, when that's on): POST pesu/web/<id>/answer. Both ways need it.
* Then the browser's own secret (kept in the browser; only its hash here) is a Talk sign-in for that person — the
  same Talk API the app uses, with an X-Talk-Web header instead of a sign-in (pesu._resolve). It works signed out
  too (a Talk ID with a phone key). Things only the phone may do are refused (pesu_api(web=False)).
* It stays linked until logged out (in the browser, or from the phone: one or all), or until it isn't used for the
  person's web_stay_days (1 / 7 / 30, or 0 = until logged out) — set from the phone only.
"""
import hashlib
import re
import secrets
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import live
from .auth import json_body
from .models import AppConfig, TalkWebLink

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no I, L, O, 0, 1: easy to type from a screen
CODE_LIFE = timedelta(minutes=2)
ASK_LIFE = timedelta(minutes=3)       # a scanned code waits this long for Approve on the phone
STAYS = (1, 7, 30, 0)
TOUCH_EVERY = timedelta(minutes=1)
PAIRS_PER_HOUR = 120                  # new codes per IP (a page left open asks every 2 minutes)
FINDS_PER_10_MIN = 20                 # codes tried per Talk ID
QR_PREFIX = "syncup-web:"


def _ms(dt):
    return int(dt.timestamp() * 1000) if dt else 0


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_code():
    return "".join(secrets.choice(ALPHABET) for _ in range(8))


def shown(code):
    return f"SYNC-{code[:4]}-{code[4:]}"


def clean_code(raw):
    """What the phone scanned or typed → the 8-character code ("" when it can't be one)."""
    text = str(raw or "").strip()
    if text.lower().startswith(QR_PREFIX):
        text = text[len(QR_PREFIX):]
    code = re.sub(r"[^A-Za-z0-9]", "", text).upper()
    if code.startswith("SYNC") and len(code) == 12:
        code = code[4:]
    return code if len(code) == 8 else ""


def browser_label(ua):
    """"Chrome on Windows" from the browser's User-Agent (only for the person to recognise it)."""
    ua = ua or ""
    if "Edg/" in ua:
        name = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        name = "Opera"
    elif "Firefox/" in ua:
        name = "Firefox"
    elif "Chrome/" in ua or "CriOS/" in ua:
        name = "Chrome"
    elif "Safari/" in ua:
        name = "Safari"
    else:
        name = "A browser"
    if "Windows" in ua:
        os_ = "Windows"
    elif "Android" in ua:
        os_ = "Android"
    elif "iPhone" in ua or "iPad" in ua:
        os_ = "iPhone" if "iPhone" in ua else "iPad"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_ = "Mac"
    elif "CrOS" in ua:
        os_ = "Chromebook"
    elif "Linux" in ua:
        os_ = "Linux"
    else:
        os_ = ""
    return f"{name} on {os_}" if os_ else name


def expired(link, now=None):
    """Not used for longer than its person allows (0 days = never by itself)."""
    days = link.user.web_stay_days if link.user_id else 30
    if not days:
        return False
    last = link.last_used_at or link.linked_at or link.created_at
    return (now or timezone.now()) - last > timedelta(days=days)


def active_link(token):
    """The linked browser for [token], or None (unknown, not linked, logged out, out of use too long, the person
    suspended or their account switched off)."""
    if not token or len(token) > 100:
        return None
    link = TalkWebLink.objects.select_related("user", "user__account").filter(token_hash=hash_token(token)).first()
    if link is None or link.state != "linked" or link.user is None:
        return None
    if link.user.banned_at or (link.user.account_id and not link.user.account.is_active):
        return None
    if expired(link):
        TalkWebLink.objects.filter(pk=link.pk, state="linked").update(state="gone", ended_at=timezone.now())
        return None
    return link


def touch(link):
    now = timezone.now()
    if not link.last_used_at or now - link.last_used_at > TOUCH_EVERY:
        TalkWebLink.objects.filter(pk=link.pk).update(last_used_at=now)
        link.last_used_at = now


def support_on(user):
    """"SyncUp Support" (the chat with admin) shows in this browser's Talk like on the phone: signed in, chat switched
    on, and not a support agent (they use the inbox)."""
    account = user.account if user.account_id else None
    return bool(account is not None and account.is_active and not account.admin_chat_mode and AppConfig.load().chat_enabled)


def link_dict(link):
    return {"id": link.id, "browser": link.browser or "A browser", "state": link.state,
            "linked_ms": _ms(link.linked_at), "last_used_ms": _ms(link.last_used_at or link.linked_at)}


def _out(link):
    """A browser logged out: its page closes itself at once (SyncUp Live), and nothing it asks works any more."""
    if link.user_id:
        live.publish(f"pesu:{link.user.code}", {"kind": "pesu", "what": "web_out", "link": link.id}, timeout=live.FAST)


def _no(message, status, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def _ip(request):
    return (request.META.get("HTTP_X_REAL_IP") or request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0]
            or request.META.get("REMOTE_ADDR", "")).strip()


def _limited(key, most, seconds):
    n = cache.get(key, 0)
    if n >= most:
        return True
    cache.set(key, n + 1, seconds)
    return False


# --------------------------------------------------------------------------- the browser
def page(request):
    """/talk — the whole Talk web app (static/talk/talk.js)."""
    return render(request, "talk/talk.html", {"talk_on": AppConfig.load().pesu_enabled})


@csrf_exempt
@require_http_methods(["POST"])
def pair(request):
    """A new one-time code for this browser (or a fresh one for the browser that's still waiting: X-Talk-Web).
    → {token (new browsers only), code, shown, qr, expires_ms}."""
    if not AppConfig.load().pesu_enabled:
        return _no("Talk is switched off right now.", 403, off=True)
    if _limited(f"talkweb:pair:{_ip(request)}", PAIRS_PER_HOUR, 3600):
        return _no("Too many tries. Wait a little and reload the page.", 429)
    now = timezone.now()
    token = request.META.get("HTTP_X_TALK_WEB", "")
    link = None
    if token and len(token) <= 100:
        link = TalkWebLink.objects.filter(token_hash=hash_token(token), state__in=("waiting", "asked", "denied")).first()
    out = {}
    if link is None:
        token = secrets.token_urlsafe(32)
        link = TalkWebLink(token_hash=hash_token(token))
        out["token"] = token
    link.code, link.code_expires_at, link.state = new_code(), now + CODE_LIFE, "waiting"
    link.user, link.asked_at = None, None
    link.browser = browser_label(request.META.get("HTTP_USER_AGENT"))
    link.save()
    out.update({"code": link.code, "shown": shown(link.code), "qr": QR_PREFIX + link.code,
                "expires_ms": _ms(link.code_expires_at), "life_ms": int(CODE_LIFE.total_seconds() * 1000)})
    return JsonResponse(out)


@require_http_methods(["GET"])
def state(request):
    """X-Talk-Web: where this browser stands — waiting | asked | denied | linked | gone (+ who, when linked)."""
    token = request.META.get("HTTP_X_TALK_WEB", "")
    if not token or len(token) > 100:
        return JsonResponse({"state": "gone"})
    link = TalkWebLink.objects.select_related("user").filter(token_hash=hash_token(token)).first()
    if link is None:
        return JsonResponse({"state": "gone"})
    if link.state == "linked":
        if active_link(token) is None:
            return JsonResponse({"state": "gone"})
        touch(link)
        from .pesu import me_dict
        return JsonResponse({"state": "linked", "browser": link.browser, "stay_days": link.user.web_stay_days,
                             "me": me_dict(link.user), "can_find": link.user.account_id is not None,
                             "link": link.id, "support": support_on(link.user)})
    now = timezone.now()
    if (link.state == "waiting" and now > link.code_expires_at) or (link.state == "asked" and now - link.asked_at > ASK_LIFE):
        return JsonResponse({"state": "expired"})
    return JsonResponse({"state": link.state})


@csrf_exempt
@require_http_methods(["POST"])
def logout(request):
    """X-Talk-Web: this browser leaves Talk (Log out in the browser)."""
    token = request.META.get("HTTP_X_TALK_WEB", "")
    link = TalkWebLink.objects.select_related("user").filter(token_hash=hash_token(token)).first() if token and len(token) <= 100 else None
    if link is not None and link.state != "gone":
        TalkWebLink.objects.filter(pk=link.pk).update(state="gone", ended_at=timezone.now())
        if link.state == "linked":
            _out(link)
    return JsonResponse({"ok": True})


# --------------------------------------------------------------------------- the phone (pesu.py wires these up)
def find(user, body):
    """The phone scanned or typed a browser's code: that browser now waits for this phone's Approve."""
    if _limited(f"talkweb:find:{user.id}", FINDS_PER_10_MIN, 600):
        return {"error": "Too many tries. Wait a few minutes."}, 429
    code = clean_code(body.get("code"))
    now = timezone.now()
    with transaction.atomic():
        link = (TalkWebLink.objects.select_for_update().filter(code=code, state="waiting", code_expires_at__gte=now).first()
                if code else None)
        if link is None:
            return {"error": "That code isn't right or has run out. Look at the computer for the new one."}, 404
        link.state, link.user, link.asked_at = "asked", user, now
        link.save(update_fields=["state", "user", "asked_at"])
    return {"link": link_dict(link)}, 200


def answer(user, link_id, body):
    """Approve (or Deny) on the phone that scanned it — within ASK_LIFE."""
    link = TalkWebLink.objects.filter(pk=link_id, user=user, state="asked").first()
    if link is None or timezone.now() - link.asked_at > ASK_LIFE:
        return {"error": "That took too long. Scan the code on the computer again."}, 404
    now = timezone.now()
    if body.get("approve") is True:
        link.state, link.linked_at, link.last_used_at = "linked", now, now
        link.save(update_fields=["state", "linked_at", "last_used_at"])
    else:
        link.state, link.ended_at = "denied", now
        link.save(update_fields=["state", "ended_at"])
    return {"link": link_dict(link)}, 200


def links(user):
    rows = [l for l in TalkWebLink.objects.select_related("user").filter(user=user, state="linked").order_by("-linked_at")
            if not expired(l)]
    return {"links": [link_dict(l) for l in rows], "stay_days": user.web_stay_days}, 200


def log_out(user, link_id=None):
    """Log out one browser ([link_id]) or all of them, from the phone."""
    qs = TalkWebLink.objects.select_related("user").filter(user=user, state="linked")
    if link_id is not None:
        qs = qs.filter(pk=link_id)
    gone = list(qs)
    TalkWebLink.objects.filter(pk__in=[l.pk for l in gone]).update(state="gone", ended_at=timezone.now())
    for l in gone:
        _out(l)
    return {"ok": True, "logged_out": len(gone)}, 200


def settings_(user, body):
    try:
        days = int(body.get("stay_days"))
    except (TypeError, ValueError):
        return {"error": "Pick 1, 7 or 30 days, or until you log out."}, 400
    if days not in STAYS:
        return {"error": "Pick 1, 7 or 30 days, or until you log out."}, 400
    user.web_stay_days = days
    user.save(update_fields=["web_stay_days"])
    return {"stay_days": days}, 200
