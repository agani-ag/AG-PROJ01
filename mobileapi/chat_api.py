"""Chat with admin, native in the app (user, 2 Dec 2026): JSON over the app's own sign-in token, so the chat is a
screen of the app instead of a web page. Same rules as the web chat (chat_views.py, kept for older apps): reading
marks messages read, being on the chat skips pushes, agents (admin_chat_mode) get everyone's chats.

  person:  GET chat/thread · POST chat/send · POST chat/typing · POST chat/image
  agent:   GET chat/inbox · GET chat/inbox/people · GET chat/inbox/<id> · POST chat/inbox/<id>/reply
           POST chat/inbox/<id>/typing · POST chat/inbox/<id>/clear · POST chat/inbox/<id>/image
  calls:   support_calls.py

Pictures: the phone asks for a signed Cloudinary upload (…/image), uploads it itself, then sends Cloudinary's answer
with the message. Its signature is checked and it must be in that chat's own folder, so only real uploads into this
chat can be attached — never an outside link. Threads come in pages: ?before=<id> (older), ?after=<id> (newer).
"""
import logging
import secrets
import time
from datetime import timedelta

import requests
from django.db.models import Count, Max, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import cloud_api
from .auth import app_token_or_talk_web, app_token_required, json_body
from .chat_views import (mark_user_read, _mark_admin_read, _notify_admin_reply, _notify_agents_new_message, _touch_presence,
                         chat_people, chat_people_payload, clear_chat)
from .models import AppAccount, AppChatMessage, AppConfig, AppDevice
from .serializers import chat_message_dict

logger = logging.getLogger(__name__)

PAGE = 50
MAX_BODY = 4000
IMAGE_MAX_BYTES = 10 * 1024 * 1024  # Cloudinary's free-plan picture limit; the app shrinks pictures well below it


def _no(message, status):
    return JsonResponse({"error": message}, status=status)


def _gate(request, agent):
    """None when this account may use this side of the chat, else the refusal."""
    if not AppConfig.load().chat_enabled:
        return _no("Chat is switched off right now.", 403)
    if agent and not request.account.admin_chat_mode:
        return _no("This is for support agents.", 403)
    if not agent and request.account.admin_chat_mode:
        return _no("Support agents use the inbox.", 403)
    return None


def _calls(account, from_support):
    """The chat's call buttons (support_calls.py): {ok, why}, or None for none."""
    from . import support_calls
    return support_calls.for_thread(account, from_support)


def _int(v):
    return int(v) if str(v or "").isdigit() else None


def page(qs, request):
    """(messages oldest first, older ones exist?) — the latest PAGE, older ones before ?before, newer after ?after."""
    after, before = _int(request.GET.get("after")), _int(request.GET.get("before"))
    limit = min(_int(request.GET.get("limit")) or PAGE, 100)
    if after is not None:
        return list(qs.filter(id__gt=after).order_by("id")[:500]), False
    if before is not None:
        qs = qs.filter(id__lt=before)
    chunk = list(qs.order_by("-id")[:limit + 1])
    return list(reversed(chunk[:limit])), len(chunk) > limit


# --------------------------------------------------------------------------- pictures
def chat_folder(account_id):
    return f"{cloud_api.base_folder()}/chat/{account_id}"


def images_ready():
    return cloud_api.configured()


def sign_image(account_id):
    """A signed Cloudinary upload for one picture into this chat's folder (the phone or console sends it itself)."""
    if not images_ready():
        return _no("Pictures can't be sent right now.", 503)
    folder = chat_folder(account_id)
    params = {"public_id": f"{folder}/{secrets.token_hex(8)}", "timestamp": str(int(time.time())), "tags": "syncup_chat"}
    if cloud_api.folder_mode() == "dynamic":
        params["asset_folder"] = folder
    key, secret = cloud_api.keys()
    return JsonResponse({
        "url": f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/image/upload",
        "params": {**params, "signature": cloud_api.sign(params, secret), "api_key": key},
        "max_bytes": IMAGE_MAX_BYTES,
    })


def image_fields(result, account_id):
    """The picture fields from Cloudinary's upload answer, or None when it isn't a real upload into this chat."""
    r = result if isinstance(result, dict) else {}
    pid, version = str(r.get("public_id") or ""), r.get("version")
    url = str(r.get("secure_url") or "")
    if (r.get("resource_type") != "image" or not pid.startswith(chat_folder(account_id) + "/")
            or not url.startswith(f"https://res.cloudinary.com/{cloud_api.cloud_name()}/image/upload/")
            or not cloud_api.response_signature_ok(pid, version, r.get("signature"), cloud_api.keys()[1])):
        return None

    def num(k):
        try:
            return int(r.get(k)) if r.get(k) is not None else None
        except (TypeError, ValueError):
            return None

    return {"image_url": url[:1000], "image_public_id": pid[:255], "image_width": num("width"),
            "image_height": num("height")}


def delete_images(public_ids):
    """Remove chat pictures from Cloudinary (a cleared chat, old messages). Best effort: Cloudinary's Admin API with
    the key (PythonAnywhere's allowlist has .cloudinary.com); if it can't be reached they just stay there."""
    ids = [p for p in public_ids if p]
    if not ids or not cloud_api.configured():
        return 0
    key, secret = cloud_api.keys()
    gone = 0
    for i in range(0, len(ids), 100):
        try:
            r = requests.delete(f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/resources/image/upload",
                                params=[("public_ids[]", p) for p in ids[i:i + 100]], auth=(key, secret),
                                timeout=(5, 20))
            r.raise_for_status()
            gone += len(ids[i:i + 100])
        except Exception as e:  # noqa: BLE001 — never fail a clear or a cleanup over this
            logger.warning("Couldn't delete %s chat picture(s) from Cloudinary: %s", len(ids[i:i + 100]), e)
    return gone


def _message_input(request, account_id):
    """(body, picture fields, refusal) from a send / reply."""
    body = json_body(request) or {}
    text = str(body.get("body") or "").strip()[:MAX_BODY]
    picture = None
    if body.get("image") is not None:
        picture = image_fields(body.get("image"), account_id)
        if picture is None:
            return "", None, _no("That picture didn't upload properly. Please try again.", 400)
    if not text and not picture:
        return "", None, _no("Type a message.", 400)
    return text, picture, None


def _push_text(text, picture):
    return text[:120] if text else "📷 Photo"


# --------------------------------------------------------------------------- the person's own chat
@require_http_methods(["GET"])
@app_token_or_talk_web
def thread(request):
    refused = _gate(request, agent=False)
    if refused:
        return refused
    account = request.account
    rows, more = page(AppChatMessage.objects.filter(account=account), request)
    if request.GET.get("before") is None:  # looking at the newest: they've read it, and they're here
        _mark_admin_read(account)
        _touch_presence(account)
    read_upto = (AppChatMessage.objects.filter(account=account, sender="user", read_by_admin=True)
                 .aggregate(m=Max("id"))["m"] or 0)
    return JsonResponse({
        "messages": [chat_message_dict(m) for m in rows], "has_more": more,
        "read_upto_id": read_upto, "admin_typing": account.is_admin_typing(),
        "admin_online": account.is_admin_online(), "images": images_ready(), "calls": _calls(account, from_support=False),
    })


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def send(request):
    refused = _gate(request, agent=False)
    if refused:
        return refused
    account = request.account
    text, picture, refused = _message_input(request, account.id)
    if refused:
        return refused
    msg = AppChatMessage.objects.create(account=account, sender="user", body=text, read_by_user=True,
                                        read_by_admin=False, **(picture or {}))
    AppAccount.objects.filter(pk=account.pk).update(chat_typing_until=None)
    _notify_agents_new_message(account, _push_text(text, picture))
    return JsonResponse({"message": chat_message_dict(msg)})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def typing(request):
    refused = _gate(request, agent=False)
    if refused:
        return refused
    now = timezone.now()
    AppAccount.objects.filter(pk=request.account.pk).update(chat_typing_until=now + timedelta(seconds=6),
                                                            chat_last_seen_at=now)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def image(request):
    refused = _gate(request, agent=False)
    return refused or sign_image(request.account.id)


def _change(msg, body):
    """Edit [msg]'s words ({body}) or delete it (body None) — for both sides, for good, picture too. Live at once."""
    from . import live
    if body is None:
        account_id, mid, picture = msg.account_id, msg.id, msg.image_public_id
        msg.delete()
        if picture:
            delete_images([picture])
        live.chat_changed(account_id, deleted_id=mid)
        return JsonResponse({"deleted": mid})
    text = str(body.get("body") or "").strip()[:MAX_BODY]
    if not text and not msg.image_url:
        return _no("Type a message.", 400)
    if text != msg.body:
        msg.body = text
        msg.edited_at = timezone.now()
        msg.save(update_fields=["body", "edited_at"])
        live.chat_changed(msg.account_id, msg=msg)
    return JsonResponse({"message": chat_message_dict(msg, with_author=msg.sender == "admin")})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def message_change(request, message_id, action):
    """The person's own message: POST chat/messages/<id>/edit {body} or /delete (user, 3 Dec 2026)."""
    refused = _gate(request, agent=False)
    if refused:
        return refused
    if action not in ("edit", "delete"):
        return _no("Not found.", 404)
    msg = AppChatMessage.objects.filter(id=message_id, account=request.account, sender="user").first()
    if msg is None:
        return _no("You can only change your own messages.", 404)
    return _change(msg, None if action == "delete" else (json_body(request) or {}))


# --------------------------------------------------------------------------- support agents
def _target(request, account_id):
    target = get_object_or_404(AppAccount, id=account_id)
    return None if target.pk == request.account.pk else target


@require_http_methods(["GET"])
@app_token_required
def inbox(request):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    agent = request.account
    AppAccount.objects.filter(pk=agent.pk).update(chat_last_seen_at=timezone.now())
    newest = AppChatMessage.objects.filter(account=OuterRef("pk")).order_by("-id").values("id")[:1]
    people = list(
        AppAccount.objects.filter(chat_messages__isnull=False).exclude(pk=agent.pk).distinct()
        .annotate(last_message_at=Max("chat_messages__created_at"), last_id=Subquery(newest),
                  unread=Count("chat_messages", filter=Q(chat_messages__sender="user", chat_messages__read_by_admin=False)))
        .order_by("-last_message_at")[:300]
    )
    presence = AppDevice.presence([a.id for a in people])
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
    return JsonResponse({"conversations": out, "active": chat_people().filter(on=True).count(),
                         "images": images_ready()})


@require_http_methods(["GET"])
@app_token_required
def inbox_people(request):
    refused = _gate(request, agent=True)
    return refused or JsonResponse(chat_people_payload(request.GET.get("q")))


@require_http_methods(["GET"])
@app_token_required
def inbox_thread(request, account_id):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    target = _target(request, account_id)
    if target is None:
        return _no("That's your own chat.", 403)
    rows, more = page(target.chat_messages.all(), request)
    if request.GET.get("before") is None:
        mark_user_read(target)
        AppAccount.objects.filter(pk=target.pk).update(admin_last_seen_at=timezone.now())
        AppAccount.objects.filter(pk=request.account.pk).update(chat_last_seen_at=timezone.now())
    read_upto = (AppChatMessage.objects.filter(account=target, sender="admin", read_by_user=True)
                 .aggregate(m=Max("id"))["m"] or 0)
    return JsonResponse({
        "account": {"id": target.id, "name": target.name, "email": target.login_label,
                    **AppDevice.presence([target.id])[target.id]},
        "messages": [chat_message_dict(m, with_author=True) for m in rows], "has_more": more,
        "read_upto_id": read_upto, "user_typing": target.is_typing(), "images": images_ready(),
        "calls": _calls(target, from_support=True),
    })


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def inbox_reply(request, account_id):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    target = _target(request, account_id)
    if target is None:
        return _no("That's your own chat.", 403)
    text, picture, refused = _message_input(request, target.id)
    if refused:
        return refused
    msg = AppChatMessage.objects.create(account=target, sender="admin", body=text, read_by_admin=True,
                                        read_by_user=False, author=request.account, **(picture or {}))
    AppAccount.objects.filter(pk=target.pk).update(chat_admin_typing_until=None)
    _notify_admin_reply(target, _push_text(text, picture))
    return JsonResponse({"message": chat_message_dict(msg, with_author=True)})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def inbox_message_change(request, account_id, message_id, action):
    """Support's messages in someone's chat: POST chat/inbox/<id>/messages/<mid>/edit {body} or /delete."""
    refused = _gate(request, agent=True)
    if refused:
        return refused
    if action not in ("edit", "delete"):
        return _no("Not found.", 404)
    msg = AppChatMessage.objects.filter(id=message_id, account_id=account_id, sender="admin").first()
    if msg is None:
        return _no("You can only change support's messages.", 404)
    return _change(msg, None if action == "delete" else (json_body(request) or {}))


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def inbox_typing(request, account_id):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    target = _target(request, account_id)
    if target is not None:
        AppAccount.objects.filter(pk=target.pk).update(chat_admin_typing_until=timezone.now() + timedelta(seconds=6))
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def inbox_clear(request, account_id):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    target = _target(request, account_id)
    if target is None:
        return _no("That's your own chat.", 403)
    clear_chat(target)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def inbox_image(request, account_id):
    refused = _gate(request, agent=True)
    if refused:
        return refused
    target = _target(request, account_id)
    if target is None:
        return _no("That's your own chat.", 403)
    return sign_image(target.id)
