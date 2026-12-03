"""
Custom HTML admin screens for the SyncUp mobile API (superuser-only).

Function-based views + templates styled by static/css/app.css, matching the existing syncup app.
Mounted at /mobile/ (see admin_urls.py). Separate from the JSON API (/app/v1/).
"""
import json
from datetime import datetime, timezone as dt_timezone
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.core.paginator import Paginator
from django.db.models import Count, Exists, Max, OuterRef, Q, Sum
from django.db.models.functions import Lower
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from .serializers import chat_message_dict

from . import admin_insights as insights
from . import cron_views
from . import fcm
from . import remoteconfig as rc
from . import telegram as tg
from . import telegram_backup
from . import telegram_chats as tg_chats
from .forms import AppAccountForm, AppConfigForm, AppLinkForm, GeneralLinkForm, PushForm, ReminderForm
from . import push_ai
from . import chat_api
from .auth import json_body
from .chat_views import chat_people as _chat_people, chat_people_payload, clear_chat
from .cloud_api import usage_text as cloud_usage_text
from . import partner_api
from . import site_tokens
from .channel_lists import is_channel_link
from .radio import station_page, station_public_id
from .models import (
    AppAuthToken,
    AppAccount,
    AppActionRequest,
    AppChatMessage,
    AppConfig,
    AppDevice,
    AppLink,
    AppNotificationLog,
    AppPartner,
    AppSiteToken,
    PartnerTelegramChat,
    PesuUser,
    TelegramChat,
    AppReminder,
    AppTelegramLog,
    CronLock,
    RadioChannel,
    PUSH_SOURCE_CHOICES,
    PUSH_STATUS_CHOICES,
    usage_text,
)

# Chats re-checked per request while the Telegram page loops through them all. Each one costs
# up to three Telegram round-trips, so keep the batch small enough that a request stays quick.
RECHECK_BATCH = 10

superuser_required = user_passes_test(
    lambda u: u.is_authenticated and u.is_superuser, login_url=settings.LOGIN_URL
)


def _live_config_changed():
    from . import live  # lazy: live.py imports this module
    live.config_changed()


# ------------------------------------------------------------------ Dashboard
@superuser_required
def dashboard(request):
    ctx = {
        "account_count": AppAccount.objects.count(),
        "active_account_count": AppAccount.objects.filter(is_active=True).count(),
        "device_count": AppDevice.objects.filter(is_active=True).count(),
        "link_count": AppLink.objects.count(),
        "reminder_count": AppReminder.objects.filter(is_active=True).count(),
        "recent_accounts": AppAccount.objects.select_related("partner").order_by("-created_at")[:5],
        "recent_notifications": AppNotificationLog.objects.exclude(source="chat").select_related("account", "partner")[:5],
        "fcm_configured": fcm.is_configured(),
        "chat_unread_count": AppChatMessage.objects.filter(sender="user", read_by_admin=False).count(),
        "s": insights.dashboard_stats(),
    }
    return render(request, "mobileapi/dashboard.html", ctx)


# ------------------------------------------------------------------ Accounts
@superuser_required
def accounts(request):
    qs = AppAccount.objects.select_related("partner").annotate(
        link_count=Count("links", distinct=True),
        partner_count=Count("partner_connections", distinct=True),
    ).order_by(Lower("name"))   # A→Z regardless of capitals; the table header can re-sort
    # Filter: "admin" = admin-created, "self" = self sign-ups, "<id>" = connected to one partner.
    selected = (request.GET.get("partner") or "").strip()
    if selected in ("admin", "self"):
        qs = qs.filter(source=selected)
    elif selected.isdigit():
        qs = qs.filter(partner_connections__partner_id=int(selected))
    status = request.GET.get("status") or ""
    if status == "active":
        qs = qs.filter(is_active=True)
    elif status == "inactive":
        qs = qs.filter(is_active=False)

    # Device + sync facts per account (computed once, then filtered in Python — small tables).
    devices, items, sync_state = insights.account_list_facts()
    from . import pesu  # lazy: pesu → live imports this module
    talk_ids = {u.account_id: u for u in PesuUser.objects.filter(account__isnull=False)}
    app_filter = request.GET.get("app") or ""
    sync_filter = request.GET.get("sync") or ""
    talk_filter = request.GET.get("talk") or ""
    rows = []
    for a in qs:
        devs = devices.get(a.id, [])
        a.device_count = len(devs)
        a.app_code = max((d.app_version_code for d in devs), default=0)
        a.last_active = max((d.last_seen for d in devs if d.last_seen), default=None)
        # SyncUp open right now on one of their phones (the usage heartbeat; live with the table).
        a.active_now = any(d.is_active_now for d in devs)
        if status == "active_now" and not a.active_now:
            continue
        a.sync_count = items.get(a.id, 0)
        a.sync = sync_state.get(a.id)
        a.no_general = not a.gets_general_links(a.partner_count)
        if app_filter == "current" and a.app_code < insights.CURRENT_APP:
            continue
        if app_filter == "older" and not (0 < a.app_code < insights.CURRENT_APP):
            continue
        if app_filter == "none" and devs:
            continue
        if sync_filter == "on" and not (a.sync and a.sync["on"]):
            continue
        if sync_filter == "off" and a.sync and a.sync["on"]:
            continue
        # Talk: a pill on the row — who others can find and message in Talk right now.
        a.talk_id = talk_ids.get(a.id)
        a.talk = pesu.talk_state(a.talk_id, a)
        if talk_filter == "on" and a.talk != "on":
            continue
        if talk_filter == "off" and a.talk == "on":
            continue
        rows.append(a)
    partners = AppPartner.objects.annotate(
        user_count=Count("connections", distinct=True),
    ).order_by("name")
    return render(request, "mobileapi/accounts.html", {
        "accounts": rows,
        "partners": partners,
        "selected_partner": selected,
        "status": status,
        "app_filter": app_filter,
        "sync_filter": sync_filter,
        "talk_filter": talk_filter,
        "filtered": bool(selected or status or app_filter or sync_filter or talk_filter),
        "current_app": insights.CURRENT_APP,
        "admin_count": AppAccount.objects.filter(source="admin").count(),
        "self_count": AppAccount.objects.filter(source="self").count(),
        "total_count": AppAccount.objects.count(),
    })


@superuser_required
def account_add(request):
    if request.method == "POST":
        form = AppAccountForm(request.POST)
        if form.is_valid():
            account = form.save()
            messages.success(request, "Account created.")
            return redirect("mobile_account_edit", account.id)
        messages.error(request, form.errors.as_text())
    else:
        form = AppAccountForm()
    return render(request, "mobileapi/account_edit.html", {"form": form})


@superuser_required
def account_edit(request, account_id):
    account = get_object_or_404(AppAccount, id=account_id)
    if request.method == "POST":
        cloud_before = account.cloudinary_access
        form = AppAccountForm(request.POST, instance=account)
        if form.is_valid():
            form.save()
            # Cloud switched on, off or changed: their app shows it straight away (silent push).
            if account.cloudinary_access != cloud_before:
                from .cloud_api import ping_cloud
                ping_cloud([account.id], what="access")
            messages.success(request, "Account saved.")
            return redirect("mobile_account_edit", account.id)
        messages.error(request, form.errors.as_text())
    else:
        form = AppAccountForm(instance=account)
    devices = insights.account_devices(account)
    from . import pesu  # lazy: pesu → live imports this module
    talk_id = PesuUser.objects.filter(account=account).first()
    return render(request, "mobileapi/account_edit.html", {
        "talk_id": talk_id,
        "talk": pesu.talk_state(talk_id, account),
        "form": form,
        "account": account,
        "is_edit": True,
        "links": account.links.select_related("partner").all(),
        "devices": devices,
        # Live on the page (refreshed every 15 s): SyncUp open now on any of this account's phones, and their usage time.
        "usage": {
            "text": usage_text(sum(x["d"].usage_seconds or 0 for x in devices)),
            "active_now": any(x["d"].is_active_now for x in devices),
        },
        "connections": account.partner_connections.select_related("partner").all(),
        "sync": insights.sync_summary(account),
        "activity": insights.account_activity(account),
        "session_count": account.tokens.filter(revoked=False, expires_at__gt=timezone.now()).count(),
        # Their own Cloudinary folder (app → Tools → Cloudinary): files and space used, if any.
        "cloud_usage": cloud_usage_text(account),
    })


def _sign_out(account, device_id=None):
    """Revoke the account's sign-in tokens (one install, or all) and detach it from those installs.
    The app signs itself out at its next server call (every app version handles the 401)."""
    tokens = AppAuthToken.objects.filter(account=account, revoked=False)
    devices = AppDevice.objects.filter(account=account)
    if device_id:
        tokens = tokens.filter(device_id=device_id)
        devices = devices.filter(device_id=device_id)
    revoked = tokens.update(revoked=True)
    devices.update(account=None)
    return revoked


@superuser_required
@require_POST
def account_signout(request, account_id):
    """Sign the account out of one device (POST device_id) or of every device."""
    account = get_object_or_404(AppAccount, id=account_id)
    device_id = (request.POST.get("device_id") or "").strip()
    n = _sign_out(account, device_id or None)
    if device_id:
        messages.success(request, f"Signed out of that device ({n} session{'s' if n != 1 else ''} ended).")
    else:
        messages.success(request, f"Signed out everywhere ({n} session{'s' if n != 1 else ''} ended).")
    back = request.POST.get("next") or ""
    if back.startswith("/mobile/") and url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        return redirect(back)
    return redirect("mobile_account_edit", account.id)


@superuser_required
@require_POST
def account_reset(request, account_id):
    """Recover an account (e.g. someone signed up with another person's email): set a new password,
    sign out every device, and optionally erase the synced browser data."""
    account = get_object_or_404(AppAccount, id=account_id)
    pw = request.POST.get("new_password") or ""
    if len(pw) < 6:
        messages.error(request, "Reset needs a new password of at least 6 characters.")
        return redirect("mobile_account_edit", account.id)
    account.set_password(pw)
    account.partner_signin = False  # the admin set this password; partner resets no longer apply
    account.save(update_fields=["password", "partner_signin", "updated_at"])
    n = _sign_out(account)
    wiped = 0
    if request.POST.get("wipe_sync"):
        wiped = account.sync_items.all().delete()[0]
    messages.success(
        request,
        f"Account reset: new password set, {n} session(s) signed out"
        + (f", {wiped} synced item(s) erased." if wiped else "."),
    )
    return redirect("mobile_account_edit", account.id)


@superuser_required
@require_POST
def account_delete(request, account_id):
    account = get_object_or_404(AppAccount, id=account_id)
    account.delete()
    messages.success(request, "Account deleted.")
    return redirect("mobile_accounts")


# ------------------------------------------------------------------ Links
@superuser_required
def link_add(request):
    account_id = request.GET.get("account") or request.POST.get("account")
    account = get_object_or_404(AppAccount, id=account_id)
    if request.method == "POST":
        form = AppLinkForm(request.POST)
        if form.is_valid():
            link = form.save(commit=False)
            link.account = account
            link.save()
            messages.success(request, "Link added.")
            return redirect("mobile_account_edit", account.id)
        messages.error(request, form.errors.as_text())
    else:
        form = AppLinkForm()
    return render(request, "mobileapi/link_edit.html", {
        "form": form, "account": account, "all_urls": _distinct_link_urls(),
    })


@superuser_required
def link_edit(request, link_id):
    link = get_object_or_404(AppLink, id=link_id)
    account = link.account
    if request.method == "POST":
        form = AppLinkForm(request.POST, instance=link)
        if form.is_valid():
            form.save()
            messages.success(request, "Link saved.")
            return redirect("mobile_account_edit", account.id)
        messages.error(request, form.errors.as_text())
    else:
        form = AppLinkForm(instance=link)
    return render(request, "mobileapi/link_edit.html", {
        "form": form, "account": account, "link": link, "is_edit": True,
        "all_urls": _distinct_link_urls(), "token_site": token_site_info(link.url),
    })


@superuser_required
@require_POST
def link_delete(request, link_id):
    link = get_object_or_404(AppLink, id=link_id)
    account_id = link.account_id
    link.delete()
    messages.success(request, "Link deleted.")
    if account_id is None:
        return redirect("mobile_general_links")
    return redirect("mobile_account_edit", account_id)


# ------------------------------------------------------------------ General links
# Links with no account — shown to every user.
@superuser_required
def general_links(request):
    links = AppLink.objects.filter(account__isnull=True).order_by("title")
    return render(request, "mobileapi/general_links.html", {"links": links})


@superuser_required
def general_link_add(request):
    if request.method == "POST":
        form = GeneralLinkForm(request.POST)
        if form.is_valid():
            link = form.save(commit=False)
            link.account = None  # general
            link.save()
            messages.success(request, "General link added.")
            return redirect("mobile_general_links")
        messages.error(request, form.errors.as_text())
    else:
        form = GeneralLinkForm()
    return render(request, "mobileapi/general_link_edit.html", {
        "form": form, "all_urls": _distinct_link_urls(),
    })


@superuser_required
def general_link_edit(request, link_id):
    link = get_object_or_404(AppLink, id=link_id, account__isnull=True)
    if request.method == "POST":
        form = GeneralLinkForm(request.POST, instance=link)
        if form.is_valid():
            form.save()
            messages.success(request, "General link saved.")
            return redirect("mobile_general_links")
        messages.error(request, form.errors.as_text())
    else:
        form = GeneralLinkForm(instance=link)
    return render(request, "mobileapi/general_link_edit.html", {
        "form": form, "link": link, "is_edit": True, "all_urls": _distinct_link_urls(),
        "token_site": token_site_info(link.url),
    })


# ------------------------------------------------------------------ Page tokens (window.SyncUp.token)
def token_site_info(url):
    """{host, count} for the edit pages: the website a link/shortcut points at and how many page
    tokens it has been given (the "Reset tokens" button shows when there are any)."""
    host = site_tokens.site_host(url)
    return {"host": host, "count": AppSiteToken.objects.filter(host=host).count() if host else 0}


@superuser_required
@require_POST
def site_tokens_reset(request):
    """Forget every page token of one website: apps fetch new ones on their next sync, and any
    token the website saved stops working."""
    host = site_tokens.site_host("https://" + (request.POST.get("host") or "").strip())
    count = site_tokens.reset_host(host) if host else 0
    messages.success(request, f"Reset {count} token{'s' if count != 1 else ''} for {host or 'that website'}. "
                              "Apps get new ones on their next sync.")
    nxt = request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = reverse("mobile_dashboard")
    return redirect(nxt)


# ------------------------------------------------------------------ Partners (B2B API)
@superuser_required
def partners(request):
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        contact = (request.POST.get("contact_email") or "").strip()
        if not name:
            messages.error(request, "Partner name is required.")
        else:
            partner, raw_key = AppPartner.issue(name, contact)
            # API key is shown once (only the hash is stored). The signing secret is also on the
            # partner row below (needed to verify action callbacks).
            messages.success(
                request,
                f"Partner “{partner.name}” created. API key (copy now, shown only once): {raw_key} · "
                f"Signing secret (for callback verification): {partner.signing_secret}",
            )
        return redirect("mobile_partners")
    qs = AppPartner.objects.annotate(user_count=Count("accounts", distinct=True))
    return render(request, "mobileapi/partners.html", {"partners": qs})


@superuser_required
@require_POST
def partner_regenerate(request, partner_id):
    partner = get_object_or_404(AppPartner, id=partner_id)
    raw_key = partner.regenerate_key()
    messages.success(
        request,
        f"New API key for “{partner.name}” (copy it now, shown only once): {raw_key}. "
        "The old key stops working immediately.",
    )
    return redirect("mobile_partners")


@superuser_required
@require_POST
def partner_toggle(request, partner_id):
    partner = get_object_or_404(AppPartner, id=partner_id)
    partner.is_active = not partner.is_active
    partner.save(update_fields=["is_active"])
    messages.success(request, f"Partner “{partner.name}” {'enabled' if partner.is_active else 'disabled'}.")
    return redirect("mobile_partners")


# ------------------------------------------------------------------ Telegram (relay bot)
@superuser_required
def telegram_page(request):
    """Configure our Telegram bot (token stored in the DB), show the partner onboarding kit
    (bot link + QR + how to get a chat id), and the send log."""
    cfg = AppConfig.load()
    bot_link = f"https://t.me/{cfg.telegram_bot_username}" if cfg.telegram_bot_username else ""
    logs = AppTelegramLog.objects.select_related("partner")[:50]
    # Every chat the bot is known to be in, plus who may send to each (see telegram_chats.py).
    chats = list(TelegramChat.objects.all())
    allowed = tg_chats.partner_map()
    for c in chats:
        c.partner_names = allowed.get(c.chat_id, [])
    backup_choices = telegram_backup.choices()
    return render(request, "mobileapi/telegram.html", {
        "cfg": cfg,
        "backup_choices": backup_choices,
        "db_file": telegram_backup.db_file(),
        "backup_chat_listed": any(c.chat_id == cfg.telegram_backup_chat_id for c in backup_choices),
        # Partners + the chats each may send to (empty list = that partner can't send anywhere).
        "partners": AppPartner.objects.prefetch_related("telegram_chats").order_by("name"),
        "configured": bool((cfg.telegram_bot_token or "").strip()),
        "bot_link": bot_link,
        "logs": logs,
        "chats": chats,
        "chats_live": sum(1 for c in chats if c.in_chat),
        "chats_gone": sum(1 for c in chats if not c.in_chat and c.status != "unknown"),
    })


@superuser_required
@require_POST
def telegram_save(request):
    """Save the bot token (and, if the token verifies, its username) plus our own report chat id."""
    cfg = AppConfig.load()
    token = (request.POST.get("telegram_bot_token") or "").strip()
    cfg.telegram_bot_token = token
    cfg.telegram_admin_chat_id = (request.POST.get("telegram_admin_chat_id") or "").strip()[:64]
    # Refresh the username from Telegram so the bot link/QR are correct for whatever token was pasted.
    if token:
        me = tg.get_me(token=token)
        if me:
            cfg.telegram_bot_username = me.get("username", "") or cfg.telegram_bot_username
            messages.success(request, f"Saved. Connected as @{cfg.telegram_bot_username}.")
        else:
            cfg.telegram_bot_username = ""
            messages.warning(request, "Token saved, but we couldn't confirm it with Telegram just now — "
                                      "click “Verify connection” to finish setting it up.")
    else:
        cfg.telegram_bot_username = ""
        messages.success(request, "Telegram bot token cleared (relay disabled).")
    cfg.save(update_fields=["telegram_bot_token", "telegram_bot_username",
                            "telegram_admin_chat_id", "updated_at"])
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_backup_save(request):
    """Which chat gets the daily database backup: one the bot is in, or none (off)."""
    cfg = AppConfig.load()
    chosen = (request.POST.get("telegram_backup_chat_id") or "").strip()[:64]
    if chosen and chosen not in {c.chat_id for c in telegram_backup.choices()}:
        messages.error(request, "Pick a chat the bot is in. If it's missing, use Scan for chats first.")
        return redirect(reverse("mobile_telegram") + "#backup")
    cfg.telegram_backup_chat_id = chosen
    cfg.save(update_fields=["telegram_backup_chat_id", "updated_at"])
    messages.success(request, "Daily backups are on." if chosen else "Daily backups are off.")
    return redirect(reverse("mobile_telegram") + "#backup")


@superuser_required
@require_POST
def telegram_backup_now(request):
    """Send a backup straight away (the daily one still goes as usual)."""
    ok, out = telegram_backup.send()
    if ok:
        messages.success(request, "Backup sent. Check the chat.")
    else:
        messages.error(request, f"Backup not sent: {out}")
    return redirect(reverse("mobile_telegram") + "#backup")


@superuser_required
@require_POST
def telegram_partner_chat_add(request, partner_id):
    """Allow a partner to send to one more chat id."""
    partner = get_object_or_404(AppPartner, id=partner_id)
    chat_id = (request.POST.get("chat_id") or "").strip()[:64]
    label = (request.POST.get("label") or "").strip()[:120]
    if not chat_id:
        messages.error(request, "Enter the chat id to allow.")
    else:
        _, created = PartnerTelegramChat.objects.get_or_create(
            partner=partner, chat_id=chat_id, defaults={"label": label},
        )
        if created:
            messages.success(request, f"{partner.name} can now send to {label or chat_id}.")
        else:
            messages.info(request, f"{partner.name} could already send to {chat_id}.")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_partner_chat_delete(request, chat_pk):
    """Stop a partner sending to a chat."""
    chat = get_object_or_404(PartnerTelegramChat.objects.select_related("partner"), id=chat_pk)
    name, label = chat.partner.name, chat.label or chat.chat_id
    chat.delete()
    messages.success(request, f"{name} can no longer send to {label}.")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_partner_allow_any(request, partner_id):
    """Toggle a partner's 'may send to any chat' escape hatch."""
    partner = get_object_or_404(AppPartner, id=partner_id)
    partner.telegram_allow_any = not partner.telegram_allow_any
    partner.save(update_fields=["telegram_allow_any"])
    messages.success(request, f"{partner.name} may now send to "
                              f"{'any chat the bot can reach' if partner.telegram_allow_any else 'its allowed chats only'}.")
    return redirect("mobile_telegram")


@superuser_required
def telegram_verify(request):
    """AJAX: confirm the saved token works (getMe) AND remember the bot's username.

    The username is what drives the "Connected as @bot" badge, the bot link and the QR code, so
    storing it here repairs a page still showing "Token set, not verified" — which happens when
    Telegram was unreachable at the moment the token was saved."""
    me = tg.get_me()
    if not me:
        return JsonResponse({"ok": False, "error": "Telegram did not accept the saved token."})
    cfg = AppConfig.load()
    username = me.get("username", "") or ""
    changed = bool(username) and username != cfg.telegram_bot_username
    if changed:
        cfg.telegram_bot_username = username
        cfg.save(update_fields=["telegram_bot_username", "updated_at"])
    return JsonResponse({
        "ok": True, "username": username, "name": me.get("first_name", ""), "changed": changed,
    })


@superuser_required
@require_POST
def telegram_discover(request):
    """AJAX: scan Telegram for chats and save what we find.

    Replaces the old "show me the last 24h" listing: results go into the TelegramChat registry, so
    a group stays listed long after its update expired. Also seeds from chat ids we already hold
    and refreshes a batch, so one click gives a usable list on a fresh install."""
    seeded = tg_chats.seed()
    scanned = tg_chats.scan()
    if scanned["error"]:
        hook = tg.get_webhook_info() or {}
        if hook.get("url"):
            scanned["error"] += f" — a webhook is set ({hook['url']}), so scanning is disabled."
        return JsonResponse({"ok": False, "error": scanned["error"], "seeded": seeded["added"]})
    refreshed = tg_chats.refresh()
    return JsonResponse({
        "ok": True, "new": scanned["new"] + seeded["added"], "seen": scanned["seen"],
        "checked": refreshed["checked"], "gone": refreshed["gone"],
    })


@superuser_required
@require_POST
def telegram_chats_refresh(request):
    """Re-check known chats against Telegram (title, members, still a member?)."""
    result = tg_chats.refresh(limit=tg_chats.REFRESH_BATCH)
    if result["error"]:
        messages.error(request, result["error"])
    else:
        gone = f", {result['gone']} no longer reachable" if result["gone"] else ""
        messages.success(request, f"Checked {result['checked']} chat{'' if result['checked'] == 1 else 's'}{gone}.")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_chats_recheck(request):
    """AJAX: re-check one batch and report progress, so the page can loop until every chat is done.

    `?started=<epoch milliseconds>` marks the pass: chats already checked since then are skipped,
    so each call moves forward. (Epoch ms, not an ISO string — a "+05:30" offset decodes as a
    space in a query string, which silently restarted the pass and made the loop run forever.)
    Small batches keep every request quick and the progress honest.
    """
    try:
        started = datetime.fromtimestamp(int(request.GET["started"]) / 1000, tz=dt_timezone.utc)
    except (KeyError, TypeError, ValueError):
        started = timezone.now()
    result = tg_chats.refresh(limit=RECHECK_BATCH, older_than=started)
    if result["error"]:
        return JsonResponse({"ok": False, "error": result["error"]})
    return JsonResponse({
        "ok": True, "checked": result["checked"], "gone": result["gone"],
        "remaining": tg_chats.pending_recheck(started),
    })


@superuser_required
@require_POST
def telegram_chat_refresh_one(request, chat_pk):
    """Re-check a single chat."""
    chat = get_object_or_404(TelegramChat, id=chat_pk)
    tg_chats.refresh(chat_ids=[chat.chat_id], limit=1)
    chat.refresh_from_db()
    if chat.last_error:
        messages.warning(request, f"{chat.display_name}: {chat.last_error}")
    else:
        messages.success(request, f"{chat.display_name} is up to date ({chat.get_status_display().lower()}).")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_chat_assign(request, chat_pk):
    """Let a partner send to this chat (adds it to that partner's allow-list)."""
    chat = get_object_or_404(TelegramChat, id=chat_pk)
    partner_id = (request.POST.get("partner") or "").strip()
    if not partner_id:
        messages.error(request, "Pick a partner first.")
        return redirect("mobile_telegram")
    partner = get_object_or_404(AppPartner, id=partner_id)
    _, created = PartnerTelegramChat.objects.get_or_create(
        partner=partner, chat_id=chat.chat_id,
        defaults={"label": chat.display_name[:120]},
    )
    if created:
        messages.success(request, f"{partner.name} can now send to {chat.display_name}.")
    else:
        messages.info(request, f"{partner.name} could already send to {chat.display_name}.")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_chat_forget(request, chat_pk):
    """Drop a chat from the registry (it comes back if the bot sees it again)."""
    chat = get_object_or_404(TelegramChat, id=chat_pk)
    name = chat.display_name
    chat.delete()
    messages.success(request, f"Removed {name} from the list.")
    return redirect("mobile_telegram")


@superuser_required
@require_POST
def telegram_test(request):
    """Send a test message from the console to confirm delivery end-to-end."""
    chat_id = (request.POST.get("chat_id") or "").strip()
    text = (request.POST.get("text") or "").strip()
    if not chat_id or not text:
        messages.error(request, "Enter both a chat id and a message.")
        return redirect("mobile_telegram")
    ok, info = tg.send(chat_id, text)
    AppTelegramLog.objects.create(
        partner=None, chat_id=chat_id[:64], text=text,
        status="sent" if ok else "failed", message_id=info if ok else "", error="" if ok else info,
    )
    if ok:
        messages.success(request, f"Sent to {chat_id} (message id {info}).")
    else:
        messages.error(request, f"Failed: {info}")
    return redirect("mobile_telegram")


# ------------------------------------------------------------------ Radio (live channels)
def _radio_rows(cfg):
    from datetime import timedelta
    cutoff = timezone.now() - timedelta(seconds=cfg.radio_stale_after_seconds)
    return [{
        "c": c, "fresh": c.is_live and c.last_heartbeat_at >= cutoff, "page": station_page(c.stream_url),
        "station_id": station_public_id(c.broadcaster_id),
        # "192.168.1.7:8000", for reading; the link itself is lan_url.
        "lan_address": c.lan_url.removeprefix("http://").rstrip("/"),
    } for c in RadioChannel.objects.all()]


@superuser_required
def radio_page(request):
    """Master radio switch, the open ingest URL for AudioSync, and the live channel registry."""
    cfg = AppConfig.load()
    return render(request, "mobileapi/radio.html", {
        "cfg": cfg, "rows": _radio_rows(cfg),
        "ingest_url": request.build_absolute_uri("/station/presence"),
    })


@superuser_required
def radio_rows(request):
    """The Channels rows alone: the Radio page fetches these to stay live."""
    return render(request, "mobileapi/_radio_rows.html", {"rows": _radio_rows(AppConfig.load())})


@superuser_required
@require_POST
def radio_save(request):
    cfg = AppConfig.load()
    cfg.radio_enabled = request.POST.get("radio_enabled") == "on"
    try:
        cfg.radio_heartbeat_interval_seconds = max(2, int(request.POST.get("heartbeat") or 15))
        cfg.radio_stale_after_seconds = max(10, int(request.POST.get("stale") or 45))
    except (TypeError, ValueError):
        pass
    cfg.save(update_fields=[
        "radio_enabled", "radio_heartbeat_interval_seconds",
        "radio_stale_after_seconds", "updated_at",
    ])
    _live_config_changed()  # open apps show or hide Radio at once
    messages.success(request, "Radio settings saved.")
    return redirect("mobile_radio")


@superuser_required
@require_POST
def radio_channel_remove(request, channel_id):
    RadioChannel.objects.filter(id=channel_id).delete()
    messages.success(request, "Channel removed.")
    return redirect("mobile_radio")


# ------------------------------------------------------------------ Test Verify (action prompts)
@superuser_required
def action_test(request):
    """Send an OTP / code / number prompt to a user's phone from the console — for testing the
    verification flow ourselves before a partner uses the API. No partner, no callback: the user's
    response is recorded here so we can confirm it worked."""
    if request.method == "POST":
        account = AppAccount.objects.filter(id=request.POST.get("account")).first()
        atype = request.POST.get("type")
        title = (request.POST.get("title") or "Verification").strip()
        message = (request.POST.get("message") or "").strip()
        params, ok = {}, True
        if not account:
            messages.error(request, "Choose a user.")
            ok = False
        elif atype == "otp":
            code = (request.POST.get("code") or "").strip()
            if not code:
                messages.error(request, "Enter a code for the OTP test.")
                ok = False
            else:
                params = {"code": code}
        elif atype == "code":
            try:
                length = int(request.POST.get("length") or 6)
            except (TypeError, ValueError):
                length = 6
            params = {"length": max(3, min(10, length))}
        elif atype == "number":
            nums = [n.strip() for n in (request.POST.get("numbers") or "").split(",") if n.strip()]
            if not (2 <= len(nums) <= 6):
                messages.error(request, "Enter 2–6 comma-separated numbers.")
                ok = False
            else:
                params = {"numbers": nums}
        elif atype == "notice":
            body = (request.POST.get("body") or "").strip()
            if not body:
                messages.error(request, "Enter the notice body to read.")
                ok = False
            else:
                params = {"body": body}
                cta_url = (request.POST.get("cta_url") or "").strip()
                if cta_url.lower().startswith("https://"):
                    params["cta_url"] = cta_url
                    params["cta_label"] = (request.POST.get("cta_label") or "View details").strip()
        elif atype == "approve":
            params = {
                "approve_label": (request.POST.get("approve_label") or "Approve").strip()[:24],
                "reject_label": (request.POST.get("reject_label") or "Reject").strip()[:24],
            }
        else:
            messages.error(request, "Choose a type.")
            ok = False

        if ok:
            action = AppActionRequest.objects.create(
                partner=None, account=account, action_type=atype, title=title,
                message=message, params=params, callback_url="",
                expires_at=timezone.now() + timedelta(minutes=5),
            )
            delivered = partner_api.send_action_push(action)
            messages.success(
                request,
                f"Sent a {atype} prompt to {account.login_label} — {delivered} device(s). Complete it on "
                "the phone; the response shows below as soon as it's answered.",
            )
        return redirect("mobile_action_test")

    recent = (
        AppActionRequest.objects.select_related("account", "partner").order_by("-created_at")[:20]
    )
    return render(request, "mobileapi/action_test.html", {
        "accounts": AppAccount.objects.filter(is_active=True),
        "recent": recent,
        "log_days": AppConfig.load().cleanup_log_days,   # retention used by /cron/cleanup
    })


# ------------------------------------------------------------------ Devices
@superuser_required
def devices(request):
    qs = AppDevice.objects.select_related("account").defer("fcm_token", "device_secret").order_by("-last_seen")
    active = AppDevice.objects.filter(is_active=True)
    installs = AppDevice.objects.count()
    converted = AppDevice.objects.filter(converted_at__isnull=False).count()
    stats = {
        "installs": installs,
        "active": active.count(),
        "signed_in": active.filter(account__isnull=False).count(),
        "signed_out": active.filter(account__isnull=True).count(),
        "converted": converted,
        "converted_pct": round(converted * 100 / installs) if installs else 0,
        "updates_off": active.filter(updates_enabled=False).count(),
        "notif_blocked": active.filter(notifications_allowed=False).count(),
        "new_7": AppDevice.objects.filter(installed_at__gte=timezone.now() - timedelta(days=7)).count(),
        "active_now": AppDevice.objects.filter(AppDevice.active_now_q()).count(),
    }

    # Filters (server-side, so they work across pages).
    f = {k: (request.GET.get(k) or "").strip() for k in ("state", "app", "country", "notif", "q")}
    if f["state"] == "active_now":
        qs = qs.filter(AppDevice.active_now_q())
    elif f["state"] == "signed_in":
        qs = qs.filter(is_active=True, account__isnull=False)
    elif f["state"] == "signed_out":
        qs = qs.filter(is_active=True, account__isnull=True)
    elif f["state"] == "inactive":
        qs = qs.filter(is_active=False)
    if f["country"]:
        qs = qs.filter(country=f["country"])
    if f["notif"] == "blocked":
        qs = qs.filter(notifications_allowed=False)
    elif f["notif"] == "updates_off":
        qs = qs.filter(updates_enabled=False)
    if f["q"]:
        qs = qs.filter(
            Q(device_model__icontains=f["q"]) | Q(device_id__icontains=f["q"]) | Q(app_version__icontains=f["q"])
            | Q(account__name__icontains=f["q"]) | Q(account__email__icontains=f["q"]) | Q(account__phone__icontains=f["q"])
        )
    rows = list(qs)
    if f["app"] == "current":
        rows = [d for d in rows if d.app_version_code >= insights.CURRENT_APP]
    elif f["app"] == "older":
        rows = [d for d in rows if d.app_version_code < insights.CURRENT_APP]
    for d in rows:
        d.current = d.app_version_code >= insights.CURRENT_APP
    countries = (AppDevice.objects.exclude(country="").values_list("country", flat=True)
                 .distinct().order_by("country"))
    page = Paginator(rows, 100).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "mobileapi/devices.html", {
        "page": page, "stats": stats, "f": f, "countries": countries, "filtered": any(f.values()),
        "query": query.urlencode(), "matched": len(rows),
    })


@superuser_required
@require_POST
def device_deactivate(request, device_id):
    AppDevice.objects.filter(id=device_id).update(is_active=False)
    messages.success(request, "Device deactivated.")
    return redirect("mobile_devices")


# ------------------------------------------------------------------ Config
@superuser_required
def config(request):
    cfg = AppConfig.load()
    if request.method == "POST":
        form = AppConfigForm(request.POST, instance=cfg)
        if form.is_valid():
            form.save()
            _live_config_changed()  # chat, sign-up and the rest take effect in open apps at once
            messages.success(request, "Configuration saved.")
            return redirect("mobile_config")
        messages.error(request, form.errors.as_text())
    else:
        form = AppConfigForm(instance=cfg)
    return render(request, "mobileapi/config.html", {"form": form})


# ------------------------------------------------------------------ Remote Config
RC_KEY = "api_base_url"


@superuser_required
def remote_config(request):
    ctx = {"key": RC_KEY, "project_id": getattr(settings, "FIREBASE_PROJECT_ID", "")}

    if not fcm.is_configured():
        ctx["not_configured"] = True
        return render(request, "mobileapi/remote_config.html", ctx)

    if request.method == "POST":
        value = (request.POST.get("value") or "").strip()
        if not value:
            messages.error(request, "Enter a base URL.")
        else:
            try:
                rc.set_parameter(RC_KEY, value)
                messages.success(request, f'Remote Config "{RC_KEY}" published: {value}')
                return redirect("mobile_remote_config")
            except rc.RemoteConfigError as e:
                messages.error(request, f"Update failed: {e}")

    try:
        ctx["current"] = rc.get_parameter(RC_KEY)
    except rc.RemoteConfigError as e:
        ctx["error"] = str(e)
    return render(request, "mobileapi/remote_config.html", ctx)


# ------------------------------------------------------------------ Push
@superuser_required
def push(request):
    if request.method == "POST":
        form = PushForm(request.POST)
        if form.is_valid():
            audience = form.cleaned_data["audience"]
            account = form.cleaned_data["account"] if audience == "account" else None
            title = form.cleaned_data["title"]
            body = form.cleaned_data["body"]
            link_url = form.cleaned_data.get("link_url")
            image_url = form.cleaned_data.get("image_url")
            data = {"link_url": link_url} if link_url else None  # tap target
            if data:
                # Where the link opens: a Normal tab, or a SyncUp tab named by link_title (its address
                # hidden). Signed-out phones always open it in a Normal tab. v5 ignores both.
                data["open_in"] = form.cleaned_data["open_in"]
                if data["open_in"] == "syncup":
                    data["link_title"] = (form.cleaned_data.get("link_title") or "").strip() or title
                # A channel list: the phone opens Channels with this name and link filled in, to save.
                if is_channel_link(link_url):
                    data["open_in"] = "channels"
                    data["link_title"] = (form.cleaned_data.get("link_title") or "").strip() or title

            # Advanced FCM (AndroidConfig) options, optionally persisted as master defaults.
            fcm_opts = form.fcm_options()
            if form.cleaned_data.get("fcm_save_defaults"):
                # event_time is a one-off timestamp — never keep it as a default.
                defaults = {k: v for k, v in fcm_opts.items() if k != "event_time"}
                cfg = AppConfig.load()
                cfg.fcm_push_defaults = defaults
                cfg.save()
            android = fcm.build_android_config(fcm_opts)

            if account:
                tokens = list(
                    AppDevice.objects.filter(is_active=True, account=account).values_list("fcm_token", flat=True)
                )
                result = fcm.push(tokens, title, body, source="admin", account=account, data=data,
                                  image=image_url or None, android=android)
            else:
                # v6+ installs get it through the topic; v5 installs (no topics) are sent to directly.
                v5 = [d for d in AppDevice.objects.filter(is_active=True).exclude(fcm_token="")
                      if d.app_version_code < 6]
                if audience == "signed_in":
                    v5 = [d for d in v5 if d.account_id]
                elif audience == "signed_out":
                    v5 = [d for d in v5 if not d.account_id]
                result = fcm.push_audience(audience, title, body, source="admin", data=data,
                                           image=image_url or None, android=android,
                                           direct_tokens=[d.fcm_token for d in v5])
            if result.status == "not_configured":
                messages.warning(request, "Saved, but NOT sent — FCM is not configured.")
            elif result.status == "no_devices":
                messages.warning(request, "No active devices to send to.")
            elif result.status == "error":
                messages.error(request, f"Push failed: {result.error}")
            elif not account:
                label = fcm.AUDIENCE_LABELS.get(audience, audience)
                extra = f" + {result.delivered} older-app device(s) directly" if result.log.devices else ""
                messages.success(request, f"Broadcast sent to {label} (topic){extra}.")
            else:
                messages.success(request, f"Push sent: {result.delivered} ok, {result.failed} failed.")
            return redirect("mobile_push")
        messages.error(request, form.errors.as_text())
    else:
        form = PushForm()
    return render(request, "mobileapi/push.html", {
        "form": form,
        "logs": AppNotificationLog.objects.exclude(source="chat").select_related("account", "partner")[:20],
        "fcm_configured": fcm.is_configured(),
        "all_urls": _distinct_link_urls(),
        "cloud_cfg": _cloudinary_widget_cfg(),
        "ai_ready": push_ai.configured(),  # "Write with AI" shows only with an OpenAI key
    })


# ------------------------------------------------------------------ Push log
PUSH_LOG_PAGE_SIZE = 50
PUSH_LOG_PERIODS = [("1", "Last 24 hours"), ("7", "Last 7 days"), ("30", "Last 30 days"), ("all", "All time")]


@superuser_required
def push_log(request):
    """Every push SyncUp sent (see fcm.push), newest first. Chat alerts are left out unless asked
    for: there's one per chat message and they would bury everything else."""
    source = request.GET.get("source", "")
    status = request.GET.get("status", "")
    period = request.GET.get("days", "7")
    q = (request.GET.get("q") or "").strip()
    if period not in dict(PUSH_LOG_PERIODS):
        period = "7"

    rows = AppNotificationLog.objects.select_related("account", "partner", "link").annotate(
        read_by=Count("reads")).order_by("-sent_at")  # Read = people / phones that opened it in the app
    if period != "all":
        rows = rows.filter(sent_at__gte=timezone.now() - timedelta(days=int(period)))
    if source == "all":
        pass
    elif source:
        rows = rows.filter(source=source)
    else:
        rows = rows.exclude(source="chat")
    if status:
        rows = rows.filter(status=status)
    if q:
        rows = rows.filter(
            Q(title__icontains=q) | Q(body__icontains=q) | Q(account__email__icontains=q)
            | Q(account__name__icontains=q) | Q(partner__name__icontains=q)
        )

    last_day = AppNotificationLog.objects.filter(
        sent_at__gte=timezone.now() - timedelta(hours=24),
    ).exclude(source="chat")
    summary = last_day.aggregate(pushes=Count("id"), delivered=Sum("success_count"), failed=Sum("fail_count"))
    summary["problems"] = last_day.filter(status__in=["failed", "error", "not_configured"]).count()
    summary["no_devices"] = last_day.filter(status="no_devices").count()

    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "mobileapi/push_log.html", {
        "page": Paginator(rows, PUSH_LOG_PAGE_SIZE).get_page(request.GET.get("page")),
        "summary": summary,
        "source": source, "status": status, "period": period, "q": q,
        "source_choices": PUSH_SOURCE_CHOICES,
        "status_choices": PUSH_STATUS_CHOICES,
        "periods": PUSH_LOG_PERIODS,
        "log_days": AppConfig.load().cleanup_log_days,   # retention used by /cron/cleanup
        "querystring": params.urlencode(),
    })


def _cloudinary_widget_cfg():
    """Client-side (unsigned) Cloudinary config for the image widget. NEVER includes the secret.
    Upload uses the existing unsigned preset. Pick-existing shows any image in Cloudinary through a search link the
    server signs (search_url → cloud_api.console_image_search), notification images first."""
    return {
        "enabled": bool(getattr(settings, "CLOUDINARY_CLOUD_NAME", None)),
        "cloud_name": getattr(settings, "CLOUDINARY_CLOUD_NAME", "") or "",
        "upload_preset": getattr(settings, "CLOUDINARY_UPLOAD_PRESET", "syncup_unsigned"),
        "tag": "notifications",
        "folder": "notifications",
        "search_url": reverse("mobile_cloud_image_search"),
    }


def _distinct_link_urls():
    """All links' URLs across every account, de-duplicated by URL, for the 'pick an existing URL' dropdowns.
    Each carries what a link at that URL already has — title, description and User-Agent append — from the
    newest such link, a blank description or append filled from an older one that has it. The link pages fill
    those in too when one is picked (_url_pick.html); the push and reminder pages use only url and label."""
    seen = {}
    for url, title, description, ua in AppLink.objects.order_by("-id").values_list("url", "title", "description", "ua_append"):
        if not url:
            continue
        entry = seen.setdefault(url, {"url": url, "title": title or "", "description": "", "ua_append": ""})
        if not entry["description"] and description:
            entry["description"] = description
        if not entry["ua_append"] and ua:
            entry["ua_append"] = ua
    picks = sorted(seen.values(), key=lambda e: (e["title"].lower(), e["url"]))
    for e in picks:
        e["label"] = f"{e['title']} — {e['url']}"
    return picks


# ------------------------------------------------------------------ Reminders
# Reminders are pulled by the app on login / app-open / daily background sync and
# fired on-device via local alarms — no push is sent from here.
def _reminders_ctx(form, editing=None):
    reminders = (
        AppReminder.objects.select_related("account", "link")
        .annotate(
            synced_count=Count("receipts", filter=Q(receipts__synced_at__isnull=False), distinct=True),
            fired_count=Count("receipts", filter=Q(receipts__fired_at__isnull=False), distinct=True),
            last_fired=Max("receipts__fired_at"),
        )
    )
    # Cron delivery depends on an external service calling /cron/push/dispatch — if that schedule
    # dies, queued pushes silently stop going out. Surface the last run so it's visible from here.
    lock = CronLock.objects.filter(name=cron_views.PUSH_JOB).first()
    return {
        "form": form, "editing": editing, "reminders": reminders,
        "all_urls": _distinct_link_urls(), "cloud_cfg": _cloudinary_widget_cfg(),
        "ai_ready": push_ai.configured(),  # "Write with AI" shows only with an OpenAI key
        "cron_last_run": lock.updated_at if lock else None,
        "cron_interval_minutes": AppConfig.load().cron_dispatch_interval_minutes,
        "cron_configured": bool(getattr(settings, "CRON_KEY", None)),
        "pending_push_count": AppReminder.objects.filter(
            delivery="cron", is_active=True, status="pending",
        ).count(),
    }


_PICKUP_NOTE = "Devices pick it up on next app open or the daily sync."


@superuser_required
def reminders(request):
    if request.method == "POST":
        form = ReminderForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Reminder saved. {_PICKUP_NOTE}")
            return redirect("mobile_reminders")
        messages.error(request, form.errors.as_text())
    else:
        form = ReminderForm()
    return render(request, "mobileapi/reminders.html", _reminders_ctx(form))


@superuser_required
def reminder_edit(request, reminder_id):
    reminder = get_object_or_404(AppReminder, id=reminder_id)
    if request.method == "POST":
        form = ReminderForm(request.POST, instance=reminder)
        if form.is_valid():
            form.save()
            messages.success(request, f"Reminder updated. {_PICKUP_NOTE}")
            return redirect("mobile_reminders")
        messages.error(request, form.errors.as_text())
    else:
        form = ReminderForm(instance=reminder)
    return render(request, "mobileapi/reminders.html", _reminders_ctx(form, editing=reminder))


@superuser_required
@require_POST
def reminder_delete(request, reminder_id):
    reminder = get_object_or_404(AppReminder, id=reminder_id)
    reminder.delete()
    messages.success(request, "Reminder deleted.")
    return redirect("mobile_reminders")


@superuser_required
@require_POST
def reminder_toggle(request, reminder_id):
    reminder = get_object_or_404(AppReminder, id=reminder_id)
    reminder.is_active = not reminder.is_active
    reminder.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Reminder " + ("activated." if reminder.is_active else "paused."))
    return redirect("mobile_reminders")


@superuser_required
def reminder_receipts(request, reminder_id):
    """Per-device delivery detail for one reminder — exactly which devices synced/showed it."""
    reminder = get_object_or_404(AppReminder, id=reminder_id)
    receipts = list(reminder.receipts.select_related("account").all())
    # Join device metadata (platform / app version / last seen) by (account, device_id).
    device_map = {}
    if receipts:
        device_ids = [r.device_id for r in receipts]
        for d in AppDevice.objects.filter(device_id__in=device_ids).select_related("account"):
            device_map[(d.account_id, d.device_id)] = d
    rows = []
    for r in receipts:
        d = device_map.get((r.account_id, r.device_id))
        rows.append({
            "account": r.account.login_label if r.account else "—",
            "device_id": r.device_id,
            "platform": d.platform if d else "",
            "app_version": d.app_version if d else "",
            "last_seen": d.last_seen if d else None,
            "synced_at": r.synced_at,
            "fired_at": r.fired_at,
        })
    return render(request, "mobileapi/reminder_receipts.html", {"reminder": reminder, "rows": rows})


# ------------------------------------------------------------------ Chats (user ↔ admin)
def _notify_chat_reply(account, body):
    """Push an admin reply to the user's devices — UNLESS they're currently on the chat screen
    (their chat polled within the last ~15s), in which case the live poll will show it."""
    if account.is_active_on_chat():
        return
    tokens = list(
        AppDevice.objects.filter(account=account, is_active=True)
        .exclude(fcm_token="").exclude(fcm_token__isnull=True)
        .values_list("fcm_token", flat=True)
    )
    # Never raises; the message is saved regardless and the app picks it up on next poll/open.
    fcm.push(tokens, "New message from Admin", body[:120], source="chat", account=account,
             data={"type": "chat"}, silent=True)


@superuser_required
def chats(request):
    """List every account that has a chat thread, newest activity first, with unread counts."""
    accounts = (
        AppAccount.objects.filter(chat_messages__isnull=False).distinct()
        .annotate(
            last_message_at=Max("chat_messages__created_at"),
            unread=Count(
                "chat_messages",
                filter=Q(chat_messages__sender="user", chat_messages__read_by_admin=False),
            ),
        )
        .order_by("-last_message_at")
    )
    # ?with=<account id> (the account page's Message button) opens that person's chat straight away.
    start = AppAccount.objects.filter(pk=request.GET.get("with")).first() if str(request.GET.get("with") or "").isdigit() else None
    start_chat = start and {"id": start.id, "name": start.name, "email": start.login_label, **AppDevice.presence([start.id])[start.id]}
    return render(request, "mobileapi/chats.html", {"accounts": accounts, "start_chat": start_chat})


def _console_read(account):
    """The console opened a chat: the person's messages are read — their ✓✓ turns at once (SyncUp Live)."""
    from .chat_views import mark_user_read
    mark_user_read(account)


@superuser_required
def chat_detail(request, account_id):
    """View a single account's thread and reply. A reply pushes an FCM nudge to their devices."""
    account = get_object_or_404(AppAccount, id=account_id)
    if request.method == "POST":
        body = (request.POST.get("body") or "").strip()
        if body:
            AppChatMessage.objects.create(
                account=account, sender="admin", body=body[:4000],
                read_by_admin=True, read_by_user=False,
            )
            _notify_chat_reply(account, body)
            messages.success(request, "Reply sent.")
        return redirect("mobile_chat_detail", account_id=account.id)
    # Opening the thread marks the user's messages as read by admin.
    _console_read(account)
    return render(request, "mobileapi/chat_detail.html", {
        "account": account,
        "msgs": account.chat_messages.all(),
    })


# --- JSON endpoints powering the live inbox (chats.html) ---
@superuser_required
def chat_list_json(request):
    """Conversation list: accounts with a thread, newest first, with unread count + last preview."""
    accounts = (
        AppAccount.objects.filter(chat_messages__isnull=False).distinct()
        .annotate(
            last_message_at=Max("chat_messages__created_at"),
            unread=Count(
                "chat_messages",
                filter=Q(chat_messages__sender="user", chat_messages__read_by_admin=False),
            ),
        )
        .order_by("-last_message_at")
    )
    accounts = list(accounts)
    presence = AppDevice.presence([a.id for a in accounts])  # Active now / Last seen, as on Devices
    data = []
    for a in accounts:
        last = a.chat_messages.order_by("-created_at").first()
        data.append({
            "id": a.id,
            "name": a.name,
            "email": a.login_label,
            "unread": a.unread,
            "last_body": ((last.body[:90] or ("📷 Photo" if last.image_url else "")) if last else ""),
            "last_sender": (last.sender if last else ""),
            "last_at_ms": int(a.last_message_at.timestamp() * 1000) if a.last_message_at else 0,
            **presence[a.id],
        })
    return JsonResponse({"conversations": data})


def chat_counts():
    """The Messages menu's two counts: unread messages, and people with SyncUp open now (the + list's Active now)."""
    return {
        "unread": AppChatMessage.objects.filter(sender="user", read_by_admin=False).count(),
        "active": _chat_people().filter(on=True).count(),
    }


@superuser_required
@require_GET
def chat_counts_json(request):
    """The Messages menu's counts; every admin page asks again every 15 s (app.js) so they stay live."""
    return JsonResponse(chat_counts())


@superuser_required
def chat_people_json(request):
    """The + list: people the admin can message, Active now first, then everyone else, each A-Z.
    `q` to search. The app's support inbox has the same list (chat_views.chat_inbox_people)."""
    return JsonResponse(chat_people_payload(request.GET.get("q")))


@superuser_required
def chat_thread_json(request, account_id):
    """Messages for a thread (optionally since a given id for polling). Marks user msgs read."""
    account = get_object_or_404(AppAccount, id=account_id)
    qs = account.chat_messages.all()
    since = request.GET.get("since")
    if since and since.isdigit():
        qs = qs.filter(id__gt=int(since))
    rows = [chat_message_dict(m, with_author=True) for m in qs.select_related("author")]
    _console_read(account)
    # The admin is viewing this thread → stamp presence (shows the user an "admin active" dot).
    AppAccount.objects.filter(pk=account.pk).update(admin_last_seen_at=timezone.now())
    # Highest admin message the user has already read → drives read receipts (✓ vs ✓✓).
    read_upto = (
        AppChatMessage.objects.filter(account=account, sender="admin", read_by_user=True)
        .aggregate(m=Max("id"))["m"] or 0
    )
    return JsonResponse({
        "account": {
            "id": account.id, "name": account.name, "email": account.login_label,
            "active": account.is_active,
            **AppDevice.presence([account.id])[account.id],
        },
        "messages": rows,
        "read_upto_id": read_upto,
        "user_typing": account.is_typing(),
        "images": chat_api.images_ready(),  # the 📎 button shows only when pictures can be sent
    })


@superuser_required
@require_POST
def chat_clear_json(request, account_id):
    """Delete every message in this chat, straight away and for the user too. There is no undo."""
    clear_chat(get_object_or_404(AppAccount, id=account_id))
    return JsonResponse({"ok": True})


@superuser_required
@require_POST
def chat_reply_json(request, account_id):
    """AJAX reply: create an admin message (text, a picture or both), push FCM, return the new message.
    A picture is Cloudinary's answer to the upload chat_image_sign signed; it's checked before it's kept."""
    account = get_object_or_404(AppAccount, id=account_id)
    payload = json_body(request) or {}
    body = str(payload.get("body") or "").strip()[:4000]
    picture = None
    if payload.get("image") is not None:
        picture = chat_api.image_fields(payload.get("image"), account.id)
        if picture is None:
            return JsonResponse({"error": "That picture didn't upload properly. Please try again."}, status=400)
    if not body and not picture:
        return JsonResponse({"error": "empty"}, status=400)
    msg = AppChatMessage.objects.create(
        account=account, sender="admin", body=body, read_by_admin=True, read_by_user=False, **(picture or {}),
    )
    _notify_chat_reply(account, body or "📷 Photo")
    return JsonResponse({"ok": True, "message": chat_message_dict(msg, with_author=True)})


@superuser_required
@require_POST
def chat_image_sign(request, account_id):
    """The console's 📎: a signed Cloudinary upload for one picture into this person's chat folder."""
    return chat_api.sign_image(get_object_or_404(AppAccount, id=account_id).id)


@superuser_required
@require_POST
def chat_typing_admin(request, account_id):
    """Admin is typing a reply — set a short-lived flag the user's app shows as 'typing…'."""
    AppAccount.objects.filter(id=account_id).update(chat_admin_typing_until=timezone.now() + timedelta(seconds=6))
    return JsonResponse({"ok": True})
