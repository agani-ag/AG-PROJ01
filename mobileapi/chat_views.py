"""
User-facing web chat, opened inside the app's in-app WebView.

Auth model: the app calls the token-authed `GET /app/v1/chat/session` (see views.chat_session),
which mints a short-lived SIGNED token and returns a URL to `chat_open`. Opening that URL exchanges
the token for a normal Django session (scoped to the account) and redirects to the clean chat page.
All subsequent page + AJAX requests authenticate via that session cookie (same-origin), so the
bearer token never lands in the WebView/URL history. Kept server-rendered so the chat UI can be
iterated without shipping a new app build.
"""
import json
from datetime import timedelta

from django.core import signing
from django.db.models import Count, Exists, Max, OuterRef, Q, Subquery
from django.db.models.functions import Lower
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import fcm
from .models import AppAccount, AppAuthToken, AppChatMessage, AppDevice, AppNotificationLog
from .serializers import chat_message_dict

WEB_PAGE = 50  # the web chat pages open on the newest 50; older ones come as you scroll up (user, 12 Dec 2026)


def _digits(v):
    return int(v) if v and str(v).isdigit() else 0


def web_page(qs, request):
    """A web chat page's messages (the console, the agents' inbox, the user's web chat), oldest first, and
    whether older ones are left: ?since=<id> (polling) → the newer ones; ?before=<id> (scrolled up) → the
    WEB_PAGE before it; neither, or since=0 (just opened) → the newest WEB_PAGE."""
    since, before = _digits(request.GET.get("since")), _digits(request.GET.get("before"))
    if since:
        return list(qs.filter(id__gt=since).order_by("id")[:500]), False
    if before:
        qs = qs.filter(id__lt=before)
    chunk = list(qs.order_by("-id")[:WEB_PAGE + 1])
    return chunk[:WEB_PAGE][::-1], len(chunk) > WEB_PAGE


def inbox_conversations(exclude_id=None):
    """The web inboxes' list (console Messages, the agents' inbox): newest activity first, at most 300, with the
    last messages fetched in one go (not one query per person)."""
    newest = AppChatMessage.objects.filter(account=OuterRef("pk")).order_by("-id").values("id")[:1]
    qs = AppAccount.objects.filter(chat_messages__isnull=False)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    people = list(
        qs.distinct().annotate(
            last_message_at=Max("chat_messages__created_at"), last_id=Subquery(newest),
            unread=Count("chat_messages", filter=Q(chat_messages__sender="user", chat_messages__read_by_admin=False)),
        ).order_by("-last_message_at")[:300]
    )
    presence = AppDevice.presence([a.id for a in people])  # Active now / Last seen, as on Devices
    last = {m.account_id: m for m in AppChatMessage.objects.filter(id__in=[a.last_id for a in people if a.last_id])}
    out = []
    for a in people:
        m = last.get(a.id)
        out.append({
            "id": a.id, "name": a.name, "email": a.login_label, "unread": a.unread,
            "last_body": (m.body[:90] or ("📷 Photo" if m.image_url else "")) if m else "",
            "last_sender": m.sender if m else "",
            "last_at_ms": int(a.last_message_at.timestamp() * 1000) if a.last_message_at else 0,
            **presence[a.id],
        })
    return out


CHAT_SALT = "syncup-chat-web"
CHAT_TOKEN_MAX_AGE = 300  # seconds — the one-time open link is valid ~5 min
SESSION_KEY = "chat_account_id"


def make_open_token(account):
    """Signed, short-lived token the app hands to the WebView to start a chat session."""
    return signing.dumps({"account_id": account.id}, salt=CHAT_SALT)


def _session_account(request):
    account_id = request.session.get(SESSION_KEY)
    if not account_id:
        return None
    return AppAccount.objects.filter(id=account_id, is_active=True).first()


def _mark_admin_read(account):
    """The person read support's messages: ✓✓ for the agents at once (SyncUp Live)."""
    n = AppChatMessage.objects.filter(
        account=account, sender="admin", read_by_user=False,
    ).update(read_by_user=True)
    if n:
        from . import live
        live.chat_read(account.id, "user")


def mark_user_read(account):
    """Support read the person's messages: ✓✓ on their phone at once (SyncUp Live)."""
    n = AppChatMessage.objects.filter(account=account, sender="user", read_by_admin=False).update(read_by_admin=True)
    if n:
        from . import live
        live.chat_read(account.id, "admin")


def _touch_presence(account):
    """Record that the user is currently on the chat screen (so admin replies skip the push)."""
    AppAccount.objects.filter(pk=account.pk).update(chat_last_seen_at=timezone.now())


@require_http_methods(["GET"])
def chat_open(request):
    """Exchange the one-time signed token for a web session, then redirect to the chat page."""
    token = request.GET.get("t", "")
    try:
        data = signing.loads(token, salt=CHAT_SALT, max_age=CHAT_TOKEN_MAX_AGE)
    except signing.BadSignature:
        return HttpResponseForbidden("This chat link has expired. Please reopen chat from the app.")
    request.session[SESSION_KEY] = data["account_id"]
    request.session.set_expiry(8 * 60 * 60)  # 8 hours
    # Support agents get the inbox; everyone else gets their own 1:1 chat.
    account = AppAccount.objects.filter(id=data["account_id"]).first()
    if account and account.admin_chat_mode:
        return redirect("chat_inbox_home")
    return redirect("chat_home")


@require_http_methods(["GET"])
def chat_home(request):
    """The chat page itself (server-rendered; polls chat_messages via JS)."""
    account = _session_account(request)
    if not account:
        return HttpResponseForbidden("Please reopen chat from the app.")
    _mark_admin_read(account)
    _touch_presence(account)
    resp = render(request, "mobileapi/chat.html", {"account": account})
    resp["Cache-Control"] = "no-store"  # always load the latest chat UI (avoid stale WebView cache)
    return resp


@require_http_methods(["GET"])
def chat_messages(request):
    """JSON message list for polling. `since` = last message id the client already has."""
    account = _session_account(request)
    if not account:
        return JsonResponse({"error": "unauthorized"}, status=401)
    rows, more = web_page(AppChatMessage.objects.filter(account=account), request)
    rows = [chat_message_dict(m) for m in rows]
    # Reading the thread clears the user's unread badge, and marks them "present" on chat.
    _mark_admin_read(account)
    _touch_presence(account)
    # Highest of the user's own messages that the admin has read → read receipts (✓ vs ✓✓).
    read_upto = (
        AppChatMessage.objects.filter(account=account, sender="user", read_by_admin=True)
        .aggregate(m=Max("id"))["m"] or 0
    )
    return JsonResponse({
        "messages": rows, "has_more": more,
        "latest_id": AppChatMessage.objects.filter(account=account).aggregate(m=Max("id"))["m"] or 0,
        "read_upto_id": read_upto,
        "admin_typing": account.is_admin_typing(),
        "admin_online": account.is_admin_online(),
    })


@require_http_methods(["POST"])
def chat_send(request):
    """User sends a message. CSRF-protected via the session (token embedded in the page)."""
    account = _session_account(request)
    if not account:
        return JsonResponse({"error": "unauthorized"}, status=401)
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        payload = {}
    body = (payload.get("body") or "").strip()
    if not body:
        return JsonResponse({"error": "empty"}, status=400)
    body = body[:4000]
    msg = AppChatMessage.objects.create(
        account=account, sender="user", body=body, read_by_user=True, read_by_admin=False,
    )
    # Clear the typing flag now that a message was sent.
    AppAccount.objects.filter(pk=account.pk).update(chat_typing_until=None)
    _notify_agents_new_message(account, body)
    return JsonResponse({"ok": True, "message": chat_message_dict(msg)})


@require_http_methods(["POST"])
def chat_typing(request):
    """The user is typing — set a short-lived flag the admin console shows as 'typing…'."""
    account = _session_account(request)
    if not account:
        return JsonResponse({"error": "unauthorized"}, status=401)
    AppAccount.objects.filter(pk=account.pk).update(
        chat_typing_until=timezone.now() + timedelta(seconds=6),
        chat_last_seen_at=timezone.now(),
    )
    return JsonResponse({"ok": True})


# People listed at once when starting a chat (console + or inbox +); searching reaches the rest.
CHAT_PEOPLE_LIMIT = 50


def chat_people():
    """Who the admin (console) or a support agent (app inbox) can start a chat with: anyone signed in to
    the app (a token that still works). Support agents are left out: their app Chat opens the inbox, which
    hides their own thread, so they'd never see the message. `on`: SyncUp is open on one of their phones
    right now — the + list's Active now, and the active counts on the Messages menu and the inbox."""
    signed_in = AppAuthToken.objects.filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()),
        account=OuterRef("pk"), revoked=False,
    )
    open_now = AppDevice.objects.filter(AppDevice.active_now_q(), account=OuterRef("pk"))
    return (AppAccount.objects.filter(Exists(signed_in), is_active=True, admin_chat_mode=False)
            .annotate(on=Exists(open_now)))


def chat_people_payload(q):
    """The + list: Active now first, then everyone else, each A-Z; `q` searches name, email, phone, username."""
    people = chat_people()
    q = (q or "").strip()
    if q:
        people = people.filter(
            Q(name__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q) | Q(username__icontains=q)
        )
    shown = list(people.order_by("-on", Lower("name"))[:CHAT_PEOPLE_LIMIT])
    presence = AppDevice.presence([a.id for a in shown])
    return {
        "total": people.count(),
        "active": people.filter(on=True).count(),
        "people": [{"id": a.id, "name": a.name, "email": a.login_label, **presence[a.id], "online": a.on} for a in shown],
    }


# --------------------------------------------------------------------------- #
# Mobile support-agent inbox (admin_chat_mode) — same session, gated on the flag
# --------------------------------------------------------------------------- #
def _session_agent(request):
    """The acting account IF it's a support agent (admin_chat_mode), else None."""
    account = _session_account(request)
    return account if (account and account.admin_chat_mode) else None


def _notify_agents_new_message(sender_account, body):
    """A user sent a message → push to ALL support agents' devices (any number of agents),
    skipping agents who are already active in the inbox."""
    agents = AppAccount.objects.filter(admin_chat_mode=True, is_active=True).exclude(pk=sender_account.pk)
    agents = [a for a in agents if not a.is_active_on_chat(20)]
    if not agents:
        return
    tokens = list(
        AppDevice.objects.filter(account__in=agents, is_active=True)
        .exclude(fcm_token="").exclude(fcm_token__isnull=True)
        .values_list("fcm_token", flat=True)
    )
    # account_id: the native inbox opens that person's chat when the push is tapped (older apps ignore it).
    # Data only: the app shows it, and takes it off the panel when the chat is read (3 Dec 2026).
    fcm.push(tokens, "New message from " + (sender_account.name or "a user"), body[:120],
             source="chat", data={"type": "chat", "account_id": str(sender_account.pk)}, silent=True)


def _notify_admin_reply(target, body):
    """Push an agent's reply to the end user's devices, unless they're active on their chat."""
    if target.is_active_on_chat():
        return
    tokens = list(
        AppDevice.objects.filter(account=target, is_active=True)
        .exclude(fcm_token="").exclude(fcm_token__isnull=True)
        .values_list("fcm_token", flat=True)
    )
    fcm.push(tokens, "New message from Admin", body[:120], source="chat", account=target,
             data={"type": "chat"}, silent=True)


@require_http_methods(["GET"])
def chat_inbox_home(request):
    agent = _session_agent(request)
    if not agent:
        return HttpResponseForbidden("Please reopen chat from the app.")
    resp = render(request, "mobileapi/chat_inbox.html", {"agent": agent})
    resp["Cache-Control"] = "no-store"
    return resp


@require_http_methods(["GET"])
def chat_inbox_list(request):
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    AppAccount.objects.filter(pk=agent.pk).update(chat_last_seen_at=timezone.now())  # agent is active
    data = inbox_conversations(exclude_id=agent.pk)
    # Active now: people with SyncUp open — the same count as the console's Messages menu.
    return JsonResponse({"conversations": data, "active": chat_people().filter(on=True).count()})


@require_http_methods(["GET"])
def chat_inbox_people(request):
    """The inbox's + (start a chat with anyone signed in to the app), as on the console."""
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    return JsonResponse(chat_people_payload(request.GET.get("q")))


@require_http_methods(["GET"])
def chat_inbox_thread(request, account_id):
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    target = get_object_or_404(AppAccount, id=account_id)
    if target.pk == agent.pk:
        return JsonResponse({"error": "forbidden"}, status=403)
    rows, more = web_page(target.chat_messages.all(), request)
    rows = [chat_message_dict(m) for m in rows]
    mark_user_read(target)
    # Agent is viewing this thread → the end user sees the "admin active" dot; and the agent
    # is marked active so they aren't pinged for new messages while looking.
    AppAccount.objects.filter(pk=target.pk).update(admin_last_seen_at=timezone.now())
    AppAccount.objects.filter(pk=agent.pk).update(chat_last_seen_at=timezone.now())
    read_upto = (
        AppChatMessage.objects.filter(account=target, sender="admin", read_by_user=True)
        .aggregate(m=Max("id"))["m"] or 0
    )
    return JsonResponse({
        "account": {
            "id": target.id, "name": target.name, "email": target.login_label,
            **AppDevice.presence([target.id])[target.id],
        },
        "messages": rows, "has_more": more,
        "latest_id": AppChatMessage.objects.filter(account=target).aggregate(m=Max("id"))["m"] or 0,
        "read_upto_id": read_upto,
        "user_typing": target.is_typing(),
    })


@require_http_methods(["POST"])
def chat_inbox_reply(request, account_id):
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    target = get_object_or_404(AppAccount, id=account_id)
    if target.pk == agent.pk:
        return JsonResponse({"error": "forbidden"}, status=403)
    try:
        body = (json.loads(request.body or b"{}").get("body") or "").strip()
    except (ValueError, TypeError):
        body = ""
    if not body:
        return JsonResponse({"error": "empty"}, status=400)
    body = body[:4000]
    msg = AppChatMessage.objects.create(
        account=target, sender="admin", body=body, read_by_admin=True, read_by_user=False,
    )
    AppAccount.objects.filter(pk=target.pk).update(chat_admin_typing_until=None)
    _notify_admin_reply(target, body)
    return JsonResponse({"ok": True, "message": chat_message_dict(msg)})


def clear_chat(account):
    """Delete every message in this person's chat, straight away and for them too. There is no undo.
    The admin console and the support inbox both clear with this."""
    from .chat_api import delete_images  # pictures go from Cloudinary too (best effort)

    pictures = list(account.chat_messages.exclude(image_public_id="").values_list("image_public_id", flat=True))
    account.chat_messages.all().delete()
    # The push log keeps the start of each reply as the notification's text: the same words.
    AppNotificationLog.objects.filter(source="chat", account=account).delete()
    delete_images(pictures)


@require_http_methods(["POST"])
def chat_inbox_clear(request, account_id):
    """A support agent clears someone's chat, exactly as Clear chat on /mobile/chats does."""
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    target = get_object_or_404(AppAccount, id=account_id)
    if target.pk == agent.pk:
        return JsonResponse({"error": "forbidden"}, status=403)
    clear_chat(target)
    return JsonResponse({"ok": True})


@require_http_methods(["POST"])
def chat_inbox_typing(request, account_id):
    agent = _session_agent(request)
    if not agent:
        return JsonResponse({"error": "unauthorized"}, status=401)
    AppAccount.objects.filter(id=account_id).update(chat_admin_typing_until=timezone.now() + timedelta(seconds=6))
    return JsonResponse({"ok": True})
