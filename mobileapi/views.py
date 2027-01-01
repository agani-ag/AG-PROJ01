"""
JSON API for the SyncUp Android app (`com.agani.syncup`), namespace /app/v1/.

Function-based, csrf-exempt (token auth, no cookies), matching the existing
project's style. Contract: md/syncup-android-backend-plan.md §5.
"""
import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import requests
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm, notifications_api, site_tokens
from .auth import app_token_or_talk_web, app_token_required, json_body
from .identity import BAD_LOGIN_MESSAGE, LOGIN_MODES, NORMALIZERS
from .models import (
    PartnerConnection,
    SyncItem,
    AppAccount,
    AppActionRequest,
    AppAuthToken,
    AppChatMessage,
    AppConfig,
    AppDevice,
    AppLink,
    AppNotificationLog,
    AppReminder,
    AppReminderReceipt,
)
from .serializers import (
    PARTNER_NOTIFY_SALT, account_dict, active_general_links, link_dict, links_for, reminders_for,
)

# Ultimate fallbacks if the (DB-managed) privacy fields are ever blank.
PRIVACY_FALLBACK_COMPANY = "SyncUp"
PRIVACY_FALLBACK_DATE = "10 August 2026"
PRIVACY_FALLBACK_EMAIL = "support@syncup.app"


def _bad(msg, status=400):
    return JsonResponse({"success": False, "message": msg}, status=status)


def _client_ip(request):
    """Caller's IP for rate limiting only (never stored). Cloudflare/tunnel headers first."""
    return (
        request.META.get("HTTP_CF_CONNECTING_IP")
        or (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
        or request.META.get("REMOTE_ADDR", "")
    )


def _rate_limited(key, limit, window_seconds):
    """Simple fixed-window counter (per process — good enough to blunt brute force)."""
    count = cache.get(key, 0)
    if count >= limit:
        return True
    cache.set(key, count + 1, window_seconds)
    return False


def _upsert_device(account, device_id, fcm_token, platform="android", app_version=None, token=None):
    """Register/refresh an install (one row per device_id) and attach the signed-in account.

    Used by login and devices/register (every app version). A different account signing in on the
    same phone simply takes the row over. The session token is linked to the device so the admin
    can sign out one device."""
    now = timezone.now()
    device, created = AppDevice.objects.get_or_create(
        device_id=device_id,
        defaults={"account": account, "fcm_token": fcm_token, "installed_at": now},
    )
    device.account = account
    device.fcm_token = fcm_token or device.fcm_token
    device.platform = platform or "android"
    if app_version:
        device.app_version = app_version
    device.last_seen = now
    device.is_active = True
    if account and not device.converted_at:
        device.converted_at = now
    device.save()
    if token is not None and token.device_id != device_id:
        token.device_id = device_id[:255]
        token.save(update_fields=["device_id"])
    return device


def _find_account(mode, raw):
    """Resolve a sign-in identifier for one login mode → (account | None)."""
    value, err = NORMALIZERS[mode](raw)
    if err:
        return None
    return AppAccount.objects.filter(**{mode: value}).first()


# --------------------------------------------------------------------------- #
# 1. Login
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
def login(request):
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    # v6 sends {"login_mode": "email|phone|username", "login": "..."}; v5 sends only {"email": ...},
    # which is the email mode.
    mode = (data.get("login_mode") or "email").strip().lower()
    if mode not in LOGIN_MODES:
        return _bad("login_mode must be email, phone or username")
    identifier = data.get("login") if data.get("login") is not None else data.get("email")
    identifier = (identifier or "").strip()
    password = data.get("password") or ""
    if not identifier or not password:
        return _bad("Email and password are required" if mode == "email" else "Enter your details and password")
    if _rate_limited(f"login:{_client_ip(request)}", 20, 300):
        return _bad("Too many attempts. Try again in a few minutes.", status=429)

    account = _find_account(mode, identifier)
    if not account or not account.check_password(password):
        return _bad(BAD_LOGIN_MESSAGE[mode], status=401)
    if not account.is_active:
        return _bad("Account is inactive", status=403)
    return _issue_session(account, data)


def _issue_session(account, data):
    """Common tail of login and sign-up: optional device registration + a new token."""
    device_id = (data.get("device_id") or "").strip()
    token = AppAuthToken.issue(account, device_id=device_id)
    fcm_token = data.get("fcm_token")
    if device_id and fcm_token:
        _upsert_device(account, device_id, fcm_token, data.get("platform", "android"), data.get("app_version"), token)

    account.last_login = timezone.now()
    account.save(update_fields=["last_login"])
    return JsonResponse({
        "access_token": token.key,
        "token_type": "Bearer",
        "user": account_dict(account),
        "urls": links_for(account),
    })


# --------------------------------------------------------------------------- #
# 2. Logout
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def logout(request):
    request.auth_token.revoked = True
    request.auth_token.save(update_fields=["revoked"])
    return JsonResponse({"success": True})


# --------------------------------------------------------------------------- #
# 3. Account links (powers Refresh) — returns a bare array
# --------------------------------------------------------------------------- #
@require_http_methods(["GET"])
@app_token_required
def account_urls(request):
    return JsonResponse(links_for(request.account), safe=False)


# --------------------------------------------------------------------------- #
# 3b. Current account details (name/email) — lets the app pick up admin edits
# --------------------------------------------------------------------------- #
@require_http_methods(["GET"])
@app_token_required
def account_me(request):
    return JsonResponse(account_dict(request.account))


# --------------------------------------------------------------------------- #
# 3a. Self-managed links — removed (links come from the admin and partners only)
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def account_link_add(request):
    """Removed feature: links now come only from the admin and partners."""
    return _bad("Adding your own links is no longer available", status=403)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def account_link_delete(request, link_id):
    """Removed feature: links now come only from the admin and partners."""
    return _bad("Links can't be removed from the app", status=403)


# --------------------------------------------------------------------------- #
# 3b. Site push — a website pushes to THIS exact user (or, signed out, this phone). Its backend
#     sends the window.SyncUp.token the app put on its pages (only websites switched on in admin
#     get one — see site_tokens.py) plus the SyncUp notify key.
# --------------------------------------------------------------------------- #
PARTNER_NOTIFY_RATE = 20         # max notifications per account per minute
PARTNER_NOTIFY_MAX_BATCH = 200   # messages per request in the batch form


def _notify_key_error(key):
    """None when `key` is the SyncUp notify key (settings.SYNCUP_NOTIFY_KEY), else (code, text).
    The key limits pushing to the sites SyncUp gave it to, on top of the per-site token."""
    expected = getattr(settings, "SYNCUP_NOTIFY_KEY", "") or ""
    if not expected:
        return 503, "Notifications by token aren't set up on this server"
    if not isinstance(key, str) or not hmac.compare_digest(key.encode(), expected.encode()):
        return 403, "A valid key is required"
    return None


def _partner_notify_check(item):
    """Validate one partner message and resolve who it's for.

    Returns (message, None) when it can be sent, or (None, (http_code, text)) when it can't. The
    single and batch forms both go through here, so every message gets exactly the checks, codes
    and wording the single form has always returned.
    """
    if not isinstance(item, dict):
        return None, (400, "Each message must be a JSON object")
    token = item.get("token") or ""
    title = str(item.get("title") or "").strip()
    body = str(item.get("body") or "").strip()
    url = str(item.get("url") or "").strip()
    if not token or not title:
        return None, (400, "token and title are required")
    if not isinstance(token, str):
        return None, (403, "Invalid token")
    account = device = link = None
    site = ""
    site_token = site_tokens.find(token)
    if site_token:
        # A per-website token: a user's (all their phones) or a signed-out phone's (that phone).
        if site_token.account_id:
            account = site_token.account if site_token.account.is_active else None
        elif site_token.device_id:
            device = site_token.device if site_token.device.is_active else None
        if not account and not device:
            return None, (403, "Token revoked or account unavailable")
        site = site_token.host
        site_tokens.touch(site_token)
    else:
        # An old-style signed token (one per account, or per link for app v6), accepted for a
        # while after per-site tokens arrived.
        try:
            payload = signing.loads(token, salt=PARTNER_NOTIFY_SALT)
        except signing.BadSignature:
            return None, (403, "Invalid token")
        if not site_tokens.legacy_tokens_allowed():
            return None, (403, "This token has expired — read window.SyncUp.token again")
        account_id = payload.get("account_id") if isinstance(payload, dict) else None
        account = AppAccount.objects.filter(id=account_id, is_active=True).first() if account_id else None
        if not account:
            return None, (403, "Token revoked or account unavailable")
        # An older per-link token (app v6): its link must still be there and active.
        if payload.get("link_id"):
            link = AppLink.objects.filter(id=payload["link_id"], account=account, is_active=True).first()
            if not link:
                return None, (403, "Token revoked or link unavailable")
    # Simple per-user (or per-phone) rate limit, counted per message.
    rk = f"pnotify:{account.id}" if account else f"pnotify:d{device.id}"
    count = cache.get(rk, 0)
    if count >= PARTNER_NOTIFY_RATE:
        return None, (429, "Rate limit exceeded, try again shortly")
    cache.set(rk, count + 1, 60)
    # Tapping opens the provided https url, else the link (older tokens), else just the app.
    open_url = url if url.lower().startswith("https://") else (link.url if link else "")
    return {"account": account, "device": device, "site": site, "link": link,
            "title": title, "body": body, "open_url": open_url}, None


def _account_device_tokens(account_ids):
    """Active FCM tokens per account, for any number of accounts in one query."""
    tokens = {}
    for account_id, token in (
        AppDevice.objects.filter(account_id__in=list(account_ids), is_active=True)
        .exclude(fcm_token="").exclude(fcm_token__isnull=True)
        .values_list("account_id", "fcm_token")
    ):
        tokens.setdefault(account_id, []).append(token)
    return tokens


def _message_tokens(messages):
    """FCM tokens for each checked message (keyed by its position): the user's active phones, or
    the one signed-out phone a phone token belongs to."""
    by_account = _account_device_tokens({m["account"].id for _, m in messages if m["account"]})
    tokens = {}
    for i, m in messages:
        if m["account"]:
            tokens[i] = by_account.get(m["account"].id, [])
        else:
            tokens[i] = [m["device"].fcm_token] if m["device"].fcm_token else []
    return tokens


def _partner_push(message, tokens, save_log=True):
    link = message["link"]
    data = {"link_url": message["open_url"], "link_title": link.title if link else ""} if message["open_url"] else None
    return fcm.push(
        tokens, message["title"][:100], message["body"][:200], source="partner_token",
        account=message["account"], device=message["device"], site=message["site"], link=link,
        data=data, save_log=save_log,
    )


@csrf_exempt
@require_http_methods(["POST"])
def partner_notify(request):
    """Push to a SyncUp user (or signed-out phone) from a website: its backend sends the
    window.SyncUp.token the app put on its pages (websites switched on in admin only) together with
    the SyncUp notify key, which SyncUp gives only to the sites it knows.

      single  {"key", "token", "title", "body"?, "url"?}       -> {"success": true, "delivered": N}
      batch   {"key", "messages": [ {token, title, ...} ]}     -> one result per message, in order
    """
    data = json_body(request)
    if not isinstance(data, dict):
        return _bad("Invalid JSON")
    key_err = _notify_key_error(data.get("key"))
    if key_err:
        return _bad(key_err[1], status=key_err[0])
    if "messages" in data:
        return _partner_notify_batch(data["messages"])
    message, err = _partner_notify_check(data)
    if err:
        return _bad(err[1], status=err[0])
    tokens = _message_tokens([(0, message)])[0]
    return JsonResponse({"success": True, "delivered": _partner_push(message, tokens).delivered})


def _partner_notify_batch(items):
    if not isinstance(items, list) or not items:
        return _bad("messages must be a non-empty list")
    if len(items) > PARTNER_NOTIFY_MAX_BATCH:
        return _bad(f"messages can hold at most {PARTNER_NOTIFY_MAX_BATCH} items")

    # Check every message first, in order: the per-user rate limit counts messages.
    results, ready = [None] * len(items), []
    for i, item in enumerate(items):
        message, err = _partner_notify_check(item)
        if err:
            results[i] = {"index": i, "code": err[0], "success": False, "message": err[1]}
        else:
            ready.append((i, message))
    tokens = _message_tokens(ready)

    # Send concurrently and wait for all of them before responding. Log rows come back unsaved
    # and are written together afterwards, keeping the log writes on the request thread.
    def _send(job):
        i, message = job
        return i, _partner_push(message, tokens[i], save_log=False)

    if ready:
        logs = []
        with ThreadPoolExecutor(max_workers=min(16, len(ready))) as pool:
            for i, result in pool.map(_send, ready):
                results[i] = {"index": i, "code": 200, "success": True, "delivered": result.delivered}
                logs.append(result.log)
        AppNotificationLog.objects.bulk_create(logs)
    return JsonResponse({"success": True, "count": len(items), "sent": len(ready), "results": results})


# --------------------------------------------------------------------------- #
# 4. Change password
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def change_password(request):
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    current = data.get("current_password") or ""
    new = data.get("new_password") or ""
    account = request.account
    if not account.check_password(current):
        return _bad("Current password is incorrect")
    if len(new) < 6:
        return _bad("New password must be at least 6 characters")
    account.set_password(new)
    account.partner_signin = False
    account.save(update_fields=["password", "partner_signin", "updated_at"])
    # Revoke all other tokens; keep the one making this request.
    AppAuthToken.objects.filter(account=account).exclude(id=request.auth_token.id).update(revoked=True)
    return JsonResponse({"success": True})


# --------------------------------------------------------------------------- #
# 5 / 6. Device register / unregister
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def device_register(request):
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    device_id = data.get("device_id")
    fcm_token = data.get("fcm_token")
    if not device_id or not fcm_token:
        return _bad("device_id and fcm_token are required")
    _upsert_device(request.account, device_id, fcm_token, data.get("platform", "android"),
                   data.get("app_version"), request.auth_token)
    return JsonResponse({"success": True})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def device_unregister(request):
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    device_id = data.get("device_id")
    if not device_id:
        return _bad("device_id is required")
    # Sign-out: the install stays registered (it keeps getting public broadcasts); only the account
    # is detached.
    AppDevice.objects.filter(account=request.account, device_id=device_id).update(account=None)
    return JsonResponse({"success": True})


# --------------------------------------------------------------------------- #
# 6a. Delete account (Play data-deletion requirement) — soft delete
# --------------------------------------------------------------------------- #
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def delete_account(request):
    """User-initiated account deletion — for good (Google Play's account-deletion policy): the account
    and everything kept for it are erased, and there is nothing to restore. Deleting the account row
    takes, by cascade, its sign-in tokens, partner connections and prompts, its own links, reminders
    and their receipts, the chat with support, all synced data (browser, Calendar, Shopping,
    Wellbeing), page tokens and read marks. Pushes sent to this person go too; broadcasts stay (they
    weren't theirs). Its phones stay registered as signed-out installs, as after a sign-out, so they
    keep getting public broadcasts. The email and phone are free to sign up with again."""
    account = request.account
    from . import pesu
    from . import people
    people.forget_account(account)  # groups it owns (unless handed over), memberships, connections, shares
    pesu.forget_account(account)  # its Pesu ID, chats and their uploads on Cloudinary
    with transaction.atomic():
        AppNotificationLog.objects.filter(account=account).delete()
        AppDevice.objects.filter(account=account).update(account=None)
        account.delete()
    return JsonResponse({"success": True})


# --------------------------------------------------------------------------- #
# 6b. Reminders — synced to the device, then fired locally by the app
# --------------------------------------------------------------------------- #
# A completed one-time reminder is swept from the backend this long after its scheduled time,
# so every device (incl. broadcast recipients) has had a chance to receive & show it first.
REMINDER_SWEEP_GRACE = timedelta(hours=24)


def _sweep_completed_reminders():
    """Delete finished DEVICE reminders whose time has well passed (safety net for broadcasts and
    for per-account reminders whose device never reported back). Covers one-time reminders and
    'Repeat N times' reminders past their final occurrence.

    Scoped to delivery="device" deliberately. A cron row is deleted by nobody: it's the record of
    a server-side send, and sweeping it on `scheduled_at` alone would destroy a queued push before
    it ever went out whenever the cron fell behind by more than the grace period.
    """
    cutoff = timezone.now() - REMINDER_SWEEP_GRACE
    AppReminder.objects.filter(
        delivery="device", recurrence="once", scheduled_at__lt=cutoff,
    ).delete()
    # Counted reminders: last fire is scheduled_at + (count-1) * interval; sweep once that's well past.
    for r in AppReminder.objects.filter(
        delivery="device", recurrence="interval", repeat_count__gt=0,
    ):
        last = r.scheduled_at + timedelta(seconds=r.repeat_interval_seconds * (r.repeat_count - 1))
        if last < cutoff:
            r.delete()


@require_http_methods(["GET"])
@app_token_required
def reminders(request):
    _sweep_completed_reminders()
    # Record this device's reminder sync (background/foreground) so the admin can see it.
    device_id = request.GET.get("device_id")
    if device_id:
        AppDevice.objects.filter(account=request.account, device_id=device_id).update(
            last_reminder_sync_at=timezone.now(),
        )
    return JsonResponse(reminders_for(request.account), safe=False)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def reminder_ack(request):
    """Device reports delivery: event 'synced' (downloaded/scheduled) or 'fired' (shown).
    Body: { "device_id": "...", "event": "synced|fired", "reminder_ids": ["1","2"] }
    (single "reminder_id" also accepted)."""
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    event = data.get("event")
    if event not in ("synced", "fired"):
        return _bad("event must be 'synced' or 'fired'")
    device_id = data.get("device_id") or ""
    ids = data.get("reminder_ids")
    if not ids:
        single = data.get("reminder_id")
        ids = [single] if single else []
    if not ids:
        return _bad("reminder_ids is required")

    now = timezone.now()
    updated = 0
    for rid in ids:
        # Only rows this account can actually have been sent: its own or a broadcast, and only
        # device-fired ones (a cron row is never synced, so no device can legitimately ack it).
        # Without the account filter any logged-in account could ack — and thereby delete —
        # another account's reminder.
        reminder = AppReminder.objects.filter(
            Q(account=request.account) | Q(account__isnull=True),
            id=rid, delivery="device",
        ).first()
        if not reminder:
            continue
        receipt, _ = AppReminderReceipt.objects.get_or_create(
            reminder=reminder, account=request.account, device_id=device_id,
        )
        if event == "synced":
            receipt.synced_at = now
            receipt.save()
        else:
            receipt.fired_at = now
            receipt.save()
            # Smart delete: a per-account one-time reminder is done once its device shows it.
            # (Broadcast one-time reminders are swept later by _sweep_completed_reminders.)
            if reminder.recurrence == "once" and reminder.account_id is not None:
                reminder.delete()
        updated += 1
    return JsonResponse({"success": True, "updated": updated})


# --------------------------------------------------------------------------- #
# 6c. Chat (user ↔ admin) — the app opens a web chat page in its WebView
# --------------------------------------------------------------------------- #
@require_http_methods(["GET"])
@app_token_required
def chat_session(request):
    """Mint a short-lived signed link the app opens in its WebView to start a chat session.
    The bearer token stays in the app; the WebView gets only this one-time token."""
    from .chat_views import make_open_token
    token = make_open_token(request.account)
    url = f"{_public_url(request, 'chat_open')}?t={token}"
    return JsonResponse({"url": url})


def _chat_unread_count(account):
    """Chat-badge count. Support agent: messages awaiting reply across all other users.
    Normal user: their own unread admin messages."""
    if account.admin_chat_mode:
        return AppChatMessage.objects.filter(
            sender="user", read_by_admin=False,
        ).exclude(account=account).count()
    return AppChatMessage.objects.filter(
        account=account, sender="admin", read_by_user=False,
    ).count()


@require_http_methods(["GET"])
@app_token_or_talk_web
def chat_unread(request):
    """Chat button badge. For a support agent: messages awaiting reply across all users.
    For a normal user: their own unread admin messages.

    [last] (11 Dec 2026): the newest message — the person's own chat, or (an agent) the newest from anyone — so Talk
    can list "SyncUp Support" among its chats by time. Reading it here marks nothing read."""
    account = request.account
    qs = AppChatMessage.objects.all() if account.admin_chat_mode else AppChatMessage.objects.filter(account=account)
    m = qs.order_by("-created_at", "-id").first()
    last = None
    if m is not None:
        last = {"body": (m.body or "")[:120], "sender": m.sender, "image": bool(m.image_url),
                "at_ms": int(m.created_at.timestamp() * 1000)}
    return JsonResponse({"count": _chat_unread_count(account), "last": last})


# --------------------------------------------------------------------------- #
# Public privacy policy page (for the Play Store "Privacy policy" URL)
# --------------------------------------------------------------------------- #
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "10.0.2.2")


def _public_url(request, name):
    """Absolute URL for a view, upgraded to https for real hosts. Django behind the
    Cloudflare tunnel sees the request as http (TLS ends at the tunnel), but the app's
    WebView is https-only — so force https except on local dev hosts."""
    url = request.build_absolute_uri(reverse(name))
    host = request.get_host().split(":")[0]
    if url.startswith("http://") and host not in _LOCAL_HOSTS:
        url = "https://" + url[len("http://"):]
    return url


@require_http_methods(["GET"])
def privacy_policy(request):
    """Public HTML privacy policy. Use this page's URL in Play Console → App content.
    Content is managed in the DB (AppConfig → /mobile/config)."""
    cfg = AppConfig.load()
    return render(request, "mobileapi/privacy.html", {
        "company_name": cfg.privacy_company_name or PRIVACY_FALLBACK_COMPANY,
        "effective_date": cfg.privacy_effective_date or PRIVACY_FALLBACK_DATE,
        "contact_email": cfg.privacy_contact_email or cfg.support_email or PRIVACY_FALLBACK_EMAIL,
        "app_id": "com.agani.syncup",
        "message_days": cfg.cleanup_chat_days or 0,  # Talk and the chat with admin keep messages this long
        "unread_days": cfg.cleanup_unread_chat_days or 0,  # …and ones not read yet this long (0 = until they're read)
    })


# --------------------------------------------------------------------------- #
# 7. Server-driven config (unauthenticated)
# --------------------------------------------------------------------------- #
def _config_dict(request):
    cfg = AppConfig.load()
    return {
        "min_supported_version": cfg.min_supported_version,
        "support_email": cfg.support_email or "",
        "support_phone": cfg.support_phone or "",
        "privacy_policy_url": _public_url(request, "privacy_policy"),
        # Chat shows for every signed-in user when the master switch is on (no per-account override
        # any more); Radio likewise has just the one master switch below.
        "chat_enabled": bool(cfg.chat_enabled),
        "signup_enabled": cfg.signup_enabled,
        # One switch for everyone (the admin Radio page).
        "radio_enabled": bool(cfg.radio_enabled),
        # Pesu (anonymous chat): one switch; its rules and the child-safety standards are public pages.
        "pesu_enabled": bool(cfg.pesu_enabled),
        "pesu_terms_url": _public_url(request, "pesu_terms"),
        "child_safety_url": _public_url(request, "child_safety"),
        # SyncUp Live: the relay's WebSocket address ("" = none — the app polls as before).
        "live_url": settings.LIVE_URL if (settings.LIVE_URL and settings.LIVE_SECRET) else "",
        "announcement": {
            "active": cfg.announcement_active,
            "title": cfg.announcement_title or "",
            "message": cfg.announcement_message or "",
            "fullscreen": cfg.announcement_fullscreen,
            "blocking": cfg.announcement_blocking,
        },
        "feature_flags": cfg.feature_flags or {},
    }


@require_http_methods(["GET"])
def config(request):
    return JsonResponse(_config_dict(request))


@require_http_methods(["GET"])
def general_links(request):
    """The admin's general links for a signed-out phone's SyncUp section (no sign-in; signed-in
    phones get them in /sync after their own links). Versioned like the shortcut catalogue. Page
    tokens for these websites come from device/hello (token_sites), so none are sent here."""
    from .home_shortcuts import versioned_json

    return versioned_json(request, {"links": [link_dict(link) for link in active_general_links()]})


# --------------------------------------------------------------------------- #
# Partner action / verification — the app fetches the prompt and posts the result.
# --------------------------------------------------------------------------- #
def _action_dict(a):
    return {
        "id": str(a.id),
        "type": a.action_type,
        "title": a.title,
        "message": a.message,
        "params": a.params,
        "status": a.status,
        "expires_at": a.expires_at.isoformat(),
    }


@require_http_methods(["GET"])
@app_token_required
def action_get(request, action_id):
    a = AppActionRequest.objects.filter(id=action_id, account=request.account).first()
    if not a:
        return _bad("Action not found", 404)
    if a.status == "pending" and a.is_expired:
        a.status = "expired"
        a.save(update_fields=["status"])
    return JsonResponse({"success": True, "action": _action_dict(a)})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def action_respond(request, action_id):
    a = (
        AppActionRequest.objects.select_related("partner", "account")
        .filter(id=action_id, account=request.account).first()
    )
    if not a:
        return _bad("Action not found", 404)
    if a.status != "pending":
        return _bad("This action has already been handled", 409)
    if a.is_expired:
        a.status = "expired"
        a.save(update_fields=["status"])
        return _bad("This action has expired", 410)

    data = json_body(request) or {}
    value = data.get("value")
    if a.action_type == "code":
        value = str(value or "").strip()
        if not value:
            return _bad("value (the entered code) is required")
    elif a.action_type == "number":
        value = str(value or "").strip()
        if value not in [str(n) for n in a.params.get("numbers", [])]:
            return _bad("value must be one of the offered numbers")
    elif a.action_type == "approve":
        value = str(value or "").strip().lower()
        if value not in ("approved", "rejected"):
            return _bad("value must be 'approved' or 'rejected'")
    else:  # otp / notice — the user just read the code or message; nothing to capture
        value = "acknowledged"

    a.response = {"value": value}
    a.status = "completed"
    a.completed_at = timezone.now()
    a.save(update_fields=["response", "status", "completed_at"])
    # Admin test prompts have no callback URL — the result is just recorded for the console.
    # Delivered INLINE with a short timeout: PythonAnywhere web apps don't run background threads
    # (they're killed after the request), so a thread here would silently drop every callback.
    if a.callback_url and a.partner_id:
        _deliver_action_callback(a)
    return JsonResponse({"success": True})


def _partner_external_id(partner_id, account_id):
    conn = PartnerConnection.objects.filter(partner_id=partner_id, account_id=account_id).first()
    return (conn.external_id or "") if conn else ""


def _deliver_action_callback(a):
    """Synchronously POST the (signed) result to the partner's callback URL. Best-effort — if the
    partner's server is momentarily down the delivery is lost and the partner re-requests."""
    responded_at = a.completed_at.isoformat() if a.completed_at else None
    payload = {
        "request_id": str(a.id),
        "type": a.action_type,
        "status": "completed",
        "value": (a.response or {}).get("value"),
        "user": {"id": str(a.account_id), "external_id": _partner_external_id(a.partner_id, a.account_id)},
        "responded_at": responded_at,
    }
    # A "notice" is read-and-acknowledge — give the partner the plain contract they asked for.
    if a.action_type == "notice":
        payload["acknowledged"] = True
        payload["at"] = responded_at
    # An "approve" is a yes/no decision — surface it as a clean boolean too.
    elif a.action_type == "approve":
        payload["approved"] = (a.response or {}).get("value") == "approved"
        payload["at"] = responded_at
    body = json.dumps(payload).encode()
    sig = hmac.new(
        (a.partner.signing_secret or "").encode(), body, hashlib.sha256,
    ).hexdigest()
    try:
        requests.post(
            a.callback_url, data=body,
            headers={"Content-Type": "application/json", "X-SyncUp-Signature": f"sha256={sig}"},
            timeout=4,  # short — this runs inline, so it must not hold up the app's response
        )
    except requests.RequestException:
        pass


# --------------------------------------------------------------------------- #
# Combined refresh — one call for the app's pull-to-refresh / foreground sync
# --------------------------------------------------------------------------- #
@require_http_methods(["GET"])
@app_token_required
def sync(request):
    """Everything the app refreshes at once: the user's own details (name/email — an admin may
    have edited them), their link list, the chat-badge count, and the server config. Replaces
    four separate GETs. Reminders stay on their own endpoint (they have a scheduling/ack flow)."""
    return JsonResponse({
        "user": account_dict(request.account),
        "urls": links_for(request.account),
        # Websites switched on for this user and the page token each one gets (window.SyncUp.token).
        "token_sites": site_tokens.tokens_for(account=request.account),
        # Links with an "append to User-Agent" value, as {url, append} (see site_tokens.ua_rules_for).
        "ua_rules": site_tokens.ua_rules_for(account=request.account),
        # Notifications page badge: pushes this user hasn't opened yet.
        "notifications_new": notifications_api.new_count(account=request.account),
        "chat_unread": _chat_unread_count(request.account),
        "config": _config_dict(request),
        # Partners that added this user and are waiting to be enabled (Partners page badge).
        "partners_waiting": PartnerConnection.objects.filter(
            account=request.account, status="not_enabled", partner_active=True, partner__is_active=True,
        ).count(),
        # Any partner connection at all — the app shows its Partners page only to these users.
        "partner_count": PartnerConnection.objects.filter(
            account=request.account, partner__is_active=True,
        ).count(),
    })


# --------------------------------------------------------------------------- QR codes / shared links
GO_KINDS = {
    "decide": ("Decide together", "Join this room in SyncUp to toss, spin and pick together.", 6),
    "drop": ("A file for you", "Open SyncUp to get this file (it works for a day).", 6),
    "pesu": ("Message me on Talk", "Open SyncUp to start a Talk chat with this ID.", 8),
    # People (Settings → People): someone's connect code, or a group's invitation.
    "people": ("Connect on SyncUp", "Open SyncUp to connect, or to join this group.", 8),
    # A SyncUp Group opened to people anywhere (music, video, talk, files over the internet): the host's invite.
    "group": ("Join my group", "Open SyncUp to join this group from where you are. The host lets you in.", 6),
}


def go_page(request, kind, code):
    """What a SyncUp QR code opens in any camera app: the code, "Open in SyncUp" (syncup://kind/code) and the
    Play Store link. Nothing is looked up or kept — the app does that once it opens."""
    if kind not in GO_KINDS:
        raise Http404
    title, line, length = GO_KINDS[kind]
    clean = "".join(c for c in code.upper() if c.isalnum())
    if len(clean) != length:
        raise Http404
    # Shown as SyncUp shows every code (user, 3 Dec 2026): "SYNC-…" — typed in SyncUp's search, it goes there.
    shown = f"SYNC-{clean[:length // 2]}-{clean[length // 2:]}"
    return render(request, "mobileapi/go.html", {"title": title, "line": line, "shown": shown,
                                                 "open_url": f"syncup://{kind}/{clean}",
                                                 "play_url": "https://play.google.com/store/apps/details?id=com.agani.syncup"})


def assetlinks(request):
    """Android App Links: lets the SyncUp app open this site's /go/ links itself (a SyncUp QR scanned with the phone's
    camera opens SyncUp, not a web page). Lists the app's signing certificates (settings.APP_LINK_FINGERPRINTS)."""
    fingerprints = getattr(settings, "APP_LINK_FINGERPRINTS", [])
    statements = [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": "com.agani.syncup", "sha256_cert_fingerprints": fingerprints},
    }] if fingerprints else []
    return JsonResponse(statements, safe=False)
