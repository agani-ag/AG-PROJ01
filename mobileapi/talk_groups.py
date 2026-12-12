"""Talk → Groups (user, 3 Dec 2026): every People group is also a Talk group chat, for its members who can use Talk
(opened it and agreed to its rules, 18+ by date of birth, not suspended). Talk only READS People: joining or leaving
the group adds or removes them; someone who leaves or is removed has their messages here deleted for good.

  * shown only when 2 or more members are on Talk; members are named as in People (account names), never Talk IDs;
  * everything a 1:1 chat has: photos, videos, voice, files, edit, delete, typing (phones say it in the group's Live
    room "pg:<id>"), "Seen by N" (each member's read mark), retention (the same days as Talk), report → the admin;
  * the group's Owner can delete anyone's message; mute only — nobody leaves the chat while staying in the group;
  * a message from someone you blocked comes folded ("blocked": true).

  GET pesu/groups · GET pesu/groups/<id> · POST pesu/groups/<id>/send · POST pesu/groups/<id>/messages/<mid>/edit|delete
  POST pesu/groups/<id>/mute · POST pesu/groups/<id>/report
  Extras (11 Dec 2026, talk_extras.py): send {reply_to?} · POST pesu/groups/<id>/messages/<mid>/react {emoji} ·
  thread ?from_id= · GET pesu/groups/<id>/search (talk_more.py)
"""
import logging
from datetime import timedelta

from django.db.models import Max
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm, live, pesu, talk_extras
from .auth import json_body
from .models import (PeopleGroup, PeopleMember, PesuBlock, PesuGroupMessage, PesuGroupReaction, PesuMessage,
                     PesuReport, PesuUser)
from .people import talk_ok_ids

logger = logging.getLogger(__name__)

MIN_ON_TALK = 2


def room(group_id):
    return f"pg:{group_id}"


def _ms(dt):
    return int(dt.timestamp() * 1000) if dt else 0


def _members(group):
    """[(member row, account name)] in joining order."""
    return [(m, m.account.name) for m in PeopleMember.objects.filter(group=group).select_related("account").order_by("joined_at")]


def _on_talk(group, rows=None):
    rows = _members(group) if rows is None else rows
    ok = talk_ok_ids([m.account_id for m, _ in rows])
    return [(m, n) for m, n in rows if m.account_id in ok]


def message_dict(m, me_id=None, names=None, blocked=(), ctx=None):
    """[ctx]: talk_extras.context(...) for a page (quotes + reactions); fetched for this one message when missing."""
    sender = m.sender
    names = names or {}
    originals, reactions = ctx if ctx is not None else talk_extras.context(PesuGroupMessage, [m], group_id=m.group_id)
    quote = talk_extras.quote_dict(m, originals, None, lambda u: names.get(u.account_id, "") if u.account_id else "")
    if quote and "code" in quote:
        quote["mine"] = me_id is not None and originals[m.reply_id].sender.account_id == me_id
    return {"id": m.id, "mine": me_id is not None and sender.account_id == me_id, "text": m.text,
            "media": talk_extras.media_dict(m), "at_ms": _ms(m.created_at), "edited": m.edited_at is not None,
            "from": {"account": sender.account_id, "code": sender.code,
                     "name": names.get(sender.account_id, "") if sender.account_id else ""},
            "blocked": sender.id in blocked, "reply": quote, "reactions": reactions.get(m.id, [])}


def _gate(request, group_id):
    """(group, my member row, members on Talk, refusal)."""
    account = request.pesu_account
    if account is None:
        return None, None, None, pesu._no("Sign in to use group chats.", 403)
    me = PeopleMember.objects.filter(group_id=group_id, account=account).select_related("group").first()
    if me is None:
        return None, None, None, pesu._no("You're not in this group.", 404)
    on = _on_talk(me.group)
    if not any(m.account_id == account.id for m, _ in on):
        return None, None, None, pesu._no("Talk is 18+.", 403)
    if len(on) < MIN_ON_TALK:
        return None, None, None, pesu._no("This group's chat opens when 2 people in it are on Talk.", 403)
    return me.group, me, on, None


def _group_row(g, me, on, last, unread, blocked):
    names = {m.account_id: n for m, n in on}
    return {"id": g.id, "name": g.name, "icon": g.icon, "colour": g.colour, "owner": g.owner_id == me.account_id,
            "on_talk": len(on), "members": PeopleMember.objects.filter(group=g).count(),
            "last": message_dict(last, me.account_id, names, blocked, ({}, {})) if last else None, "unread": unread,
            "at_ms": _ms(last.created_at if last else me.joined_at), "muted": me.talk_muted}


@require_http_methods(["GET"])
@pesu.pesu_api(seen=False)
def groups(request):
    """The Groups pill: my People groups with 2+ members on Talk."""
    account = request.pesu_account
    if account is None:
        return JsonResponse({"groups": []})
    blocked = pesu._blocked_ids(request.pesu)
    out = []
    for me in PeopleMember.objects.filter(account=account).select_related("group"):
        on = _on_talk(me.group)
        if len(on) < MIN_ON_TALK or not any(m.account_id == account.id for m, _ in on):
            continue
        qs = PesuGroupMessage.objects.filter(group=me.group)
        last = qs.select_related("sender").order_by("-id").first()
        unread = qs.filter(id__gt=me.talk_read).exclude(sender=request.pesu).count()
        out.append(_group_row(me.group, me, on, last, unread, blocked))
    out.sort(key=lambda g: -g["at_ms"])
    return JsonResponse({"groups": out})


@require_http_methods(["GET"])
@pesu.pesu_api(seen=pesu.not_notification)
def thread(request, group_id):
    """A group chat's messages (?before= older, ?after= newer), its members and read marks. Reading the newest page
    marks it read and tells the others (Seen by N)."""
    g, me, on, refused = _gate(request, group_id)
    if refused:
        return refused
    blocked = pesu._blocked_ids(request.pesu)
    qs = PesuGroupMessage.objects.filter(group=g).select_related("sender")
    after, before = pesu._int(request.GET.get("after")), pesu._int(request.GET.get("before"))
    from_id = pesu._int(request.GET.get("from_id"))
    limit = min(pesu._int(request.GET.get("limit")) or pesu.PAGE, 100)
    if from_id is not None:
        rows, more = pesu.from_page(qs, from_id)
    elif after is not None:
        rows, more = list(qs.filter(id__gt=after).order_by("id")[:500]), False
    else:
        if before is not None:
            qs = qs.filter(id__lt=before)
        chunk = list(qs.order_by("-id")[:limit + 1])
        rows, more = list(reversed(chunk[:limit])), len(chunk) > limit
    if before is None:
        top = rows[-1].id if rows and after is None else (PesuGroupMessage.objects.filter(group=g).aggregate(m=Max("id"))["m"] or 0)
        if top > me.talk_read:
            PeopleMember.objects.filter(pk=me.pk).update(talk_read=top)
            me.talk_read = top
            live.publish(room(g.id), {"kind": "pesu", "group": g.id, "what": "seen", "account": me.account_id, "upto": top},
                         timeout=live.FAST)
    all_rows = _members(g)
    on_ids = {m.account_id for m, _ in on}
    names = {m.account_id: n for m, n in all_rows}
    codes = dict(PesuUser.objects.filter(account_id__in=on_ids).values_list("account_id", "code"))
    members = [{"account": m.account_id, "name": n, "owner": m.account_id == g.owner_id, "me": m.account_id == me.account_id,
                "on_talk": m.account_id in on_ids, "code": codes.get(m.account_id, "") if m.account_id in on_ids else "",
                "read": m.talk_read if m.account_id in on_ids else 0} for m, n in all_rows]
    blocked_codes = list(PesuUser.objects.filter(id__in=blocked).values_list("code", flat=True))
    ctx = talk_extras.context(PesuGroupMessage, rows, group=g)
    last = PesuGroupMessage.objects.filter(group=g).select_related("sender").order_by("-id").first()
    unread = 0
    return JsonResponse({"group": _group_row(g, me, on, last, unread, blocked), "members": members,
                         "me": me.account_id, "blocked_codes": blocked_codes,
                         "messages": [message_dict(m, me.account_id, names, blocked, ctx) for m in rows],
                         "has_more": more})


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def send(request, group_id):
    """{text?, media?: {kind, result}} — to everyone in the group on Talk."""
    g, me, on, refused = _gate(request, group_id)
    if refused:
        return refused
    msg, refused = post(g, me, on, request.pesu, json_body(request) or {})
    if refused:
        return refused
    names = {m.account_id: n for m, n in on}
    return JsonResponse({"message": message_dict(msg, me.account_id, names)})


def post(g, me, on, user, body, copied=None):
    """Store a message from [user] in group [g] and tell the others. (message, refusal). [copied]: a forwarded
    message's words and upload — an ordinary new message."""
    if copied is not None:
        copied = dict(copied)
        text, fields, reply_id = copied.pop("text", ""), (copied if copied.get("media_url") else None), None
    else:
        text = str(body.get("text") or "").strip()[:pesu.MAX_TEXT]
        fields = None
        if body.get("media") is not None:
            m = body.get("media") if isinstance(body.get("media"), dict) else {}
            fields = pesu.media_fields(m.get("result"), user, str(m.get("kind") or ""), gif=m.get("gif") is True)
            if fields is None:
                return None, pesu._no("That didn't upload properly. Please try again.", 400)
        reply_id = pesu._int(body.get("reply_to"))
        if reply_id is not None and not PesuGroupMessage.objects.filter(group=g, id=reply_id).exists():
            reply_id = None
    if not text and not fields:
        return None, pesu._no("Type a message.", 400)
    minute = timezone.now() - timedelta(minutes=1)
    sent = (PesuMessage.objects.filter(sender=user, created_at__gte=minute).count()
            + PesuGroupMessage.objects.filter(sender=user, created_at__gte=minute).count())
    if sent >= pesu.SEND_PER_MINUTE:
        return None, pesu._no("Slow down a little, then try again.", 429)
    msg = PesuGroupMessage.objects.create(group=g, sender=user, text=text, reply_id=reply_id, **(fields or {}))
    PeopleMember.objects.filter(pk=me.pk).update(talk_read=msg.id)
    names = {m.account_id: n for m, n in on}
    live.publish(room(g.id), {"kind": "pesu", "group": g.id, "what": "message", "msg": message_dict(msg, None, names)},
                 timeout=live.FAST)
    _push(g, on, me.account_id)
    return msg, None


def _push(g, on, sender_account, only=None, extra=None):
    """A silent push to the others' phones (not muted): they fetch and show the notification themselves. [only]:
    just this account (a reaction tells the message's writer)."""
    if not fcm.is_configured():
        return
    from .models import AppDevice
    ids = [m.account_id for m, _ in on if m.account_id != sender_account and not m.talk_muted
           and (only is None or m.account_id == only)]
    tokens = list(AppDevice.objects.filter(account_id__in=ids, is_active=True).exclude(fcm_token="")
                  .exclude(fcm_token__isnull=True).values_list("fcm_token", flat=True).distinct())
    if not tokens:
        return
    try:
        data = {"type": "pesu", "group": str(g.id), "what": "reacted" if extra else "message"}
        data.update({k: str(v) for k, v in (extra or {}).items()})
        fcm.send_silent(tokens, data, priority="high")
    except Exception as e:  # noqa: BLE001
        logger.info("Talk group push not sent: %s", e)


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def message_change(request, group_id, message_id, action):
    """My message: /edit {text} or /delete — and the group's Owner can delete anyone's. Gone for everyone, for good."""
    if action not in ("edit", "delete", "react"):
        return pesu._no("Not found.", 404)
    g, me, on, refused = _gate(request, group_id)
    if refused:
        return refused
    if action == "react":
        return _react(request.pesu, g, me, on, message_id, json_body(request) or {})
    msg = PesuGroupMessage.objects.filter(group=g, id=message_id).select_related("sender").first()
    if msg is None:
        return pesu._no("That message isn't there any more.", 404)
    mine = msg.sender_id == request.pesu.id
    if action == "delete":
        if not mine and g.owner_id != me.account_id:
            return pesu._no("You can only delete your own messages.", 403)
        qs = PesuGroupMessage.objects.filter(pk=msg.pk)
        pesu.delete_media(qs)
        qs.delete()
        talk_extras.mark_reply_gone(PesuGroupMessage, message_id, group=g)
        live.publish(room(g.id), {"kind": "pesu", "group": g.id, "what": "deleted", "id": message_id}, timeout=live.FAST)
        return JsonResponse({"deleted": message_id})
    if not mine:
        return pesu._no("You can only change your own messages.", 403)
    text = str((json_body(request) or {}).get("text") or "").strip()[:pesu.MAX_TEXT]
    if not text and not msg.media_url:
        return pesu._no("Type a message.", 400)
    names = {m.account_id: n for m, n in on}
    if text != msg.text:
        msg.text, msg.edited_at = text, timezone.now()
        msg.save(update_fields=["text", "edited_at"])
        live.publish(room(g.id), {"kind": "pesu", "group": g.id, "what": "edited", "msg": message_dict(msg, None, names)},
                     timeout=live.FAST)
    return JsonResponse({"message": message_dict(msg, me.account_id, names)})


def _react(user, g, me, on, message_id, body):
    """{emoji}: my reaction to a group message (same emoji again or none = taken away). Everyone sees it at once; the
    message's writer gets a quiet notification unless they muted the group."""
    msg = PesuGroupMessage.objects.filter(group=g, id=message_id).select_related("sender").first()
    if msg is None:
        return pesu._no("That message isn't there any more.", 404)
    raw = body.get("emoji")
    emoji = talk_extras.clean_emoji(raw) if raw else None
    if raw and emoji is None:
        return pesu._no("Pick an emoji.", 400)
    current = PesuGroupReaction.objects.filter(message=msg, user=user).first()
    added = False
    if emoji is None or (current is not None and current.emoji == emoji):
        if current is not None:
            current.delete()
    elif current is not None:
        current.emoji, current.created_at = emoji, timezone.now()
        current.save(update_fields=["emoji", "created_at"])
        added = True
    else:
        PesuGroupReaction.objects.create(message=msg, user=user, emoji=emoji)
        added = True
    reactions = talk_extras.reactions_for(PesuGroupMessage, [msg.id]).get(msg.id, [])
    live.publish(room(g.id), {"kind": "pesu", "group": g.id, "what": "reacted", "id": msg.id, "reactions": reactions},
                 timeout=live.FAST)
    author = msg.sender.account_id
    if added and author and author != me.account_id:
        _push(g, on, me.account_id, only=author, extra={"id": msg.id, "emoji": emoji})
    return JsonResponse({"id": msg.id, "reactions": reactions})


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def mute(request, group_id):
    g, me, on, refused = _gate(request, group_id)
    if refused:
        return refused
    on_ = bool((json_body(request) or {}).get("on"))
    PeopleMember.objects.filter(pk=me.pk).update(talk_muted=on_)
    return JsonResponse({"muted": on_})


def snapshot(group, limit=pesu.SNAPSHOT):
    rows = list(PesuGroupMessage.objects.filter(group=group).select_related("sender").order_by("-id")[:limit])
    reactions = talk_extras.reactions_for(PesuGroupMessage, [m.id for m in rows])
    return [{"id": m.id, "from": m.sender.code, "text": m.text, "kind": m.media_kind, "url": m.media_url,
             "public_id": m.media_public_id, "at": m.created_at.isoformat(), "reply_to": m.reply_id,
             "gif": m.media_gif, "reactions": reactions.get(m.id, [])} for m in reversed(rows)]


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api(allow_banned=True)
def report(request, group_id):
    """{message?: the message reported, reason, note?, block?} — the admin gets this group chat's last messages."""
    g, me, on, refused = _gate(request, group_id)
    if refused:
        return refused
    body = json_body(request) or {}
    reason = str(body.get("reason") or "other")
    if reason not in pesu.REASONS:
        reason = "other"
    msg = PesuGroupMessage.objects.filter(group=g, id=pesu._int(body.get("message"))).select_related("sender").first()
    who = msg.sender if msg is not None else None
    if not PesuReport.objects.filter(group=g, by=request.pesu, status="open").exists():
        rep = PesuReport.objects.create(group=g, by=request.pesu, who=who, by_code=request.pesu.code,
                                        who_code=who.code if who else "", reason=reason,
                                        note=(f"Group chat “{g.name}”. " + str(body.get("note") or "").strip())[:1000],
                                        snapshot=snapshot(g))
        live.publish("admin", {"kind": "report", "id": rep.id, "reason": rep.get_reason_display()})
    if body.get("block") and who is not None and who.id != request.pesu.id:
        PesuBlock.objects.get_or_create(by=request.pesu, who=who)
    return JsonResponse({"ok": True})


def rooms_for(account):
    """The group chat rooms [account]'s Live ticket hears and may send typing to."""
    if account is None:
        return []
    out = []
    for me in PeopleMember.objects.filter(account=account).select_related("group"):
        on = _on_talk(me.group)
        if len(on) >= MIN_ON_TALK and any(m.account_id == account.id for m, _ in on):
            out.append(room(me.group_id))
    return out[:30]


def cleanup(now, days):
    """Talk's retention: group messages older than [days] go (with their uploads)."""
    if not days:
        return 0, 0
    old = PesuGroupMessage.objects.filter(created_at__lt=now - timedelta(days=days))
    gone = pesu.delete_media(old)
    return gone, old.delete()[0]


def unread_total(account, user):
    """Unread group messages (for the Talk tile's count)."""
    n = 0
    for me in PeopleMember.objects.filter(account=account):
        n += PesuGroupMessage.objects.filter(group_id=me.group_id, id__gt=me.talk_read).exclude(sender=user).count()
    return n


def group_by(request_group_id):
    return PeopleGroup.objects.filter(pk=request_group_id).first()
