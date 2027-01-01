"""Talk calls (user, 1 Jan 2027 — app release 16): voice and video between two people in a Talk chat, on phones and on
Talk Web. This server only rings and keeps the log; sound and picture go between the two devices (WebRTC).

  POST pesu/chats/<chat>/call {video, client, relay}   ring the other person → {call}
  GET  pesu/calls/now                                  a call ringing me right now (an app that just opened)
  GET  pesu/calls/<token>                              where a call stands (a phone woken by the push)
  POST pesu/calls/<token>/answer | decline | cancel | missed | end | beat   {client}

How a call is made:
* Ringing reaches the other person's open apps and browsers through SyncUp Live ({"kind": "call"}), and their phones
  as a silent push ({"type": "talk_call", "call": token}): no name goes through Firebase, the phone asks who it is.
* The first of their devices to answer has it; the others stop ringing.
* Both devices then meet in the relay room "room:call-<token>" and agree on the connection there (the token is known
  only to the two people).
* `direct`: the two are connected in People, so their devices may connect straight to each other. Otherwise only
  through the call relay: a direct call would show each one's internet address, and Talk is anonymous.
* Who may ring: the chat is open and the other person has written in it, accepted it or started it (a stranger with an
  ID can't make a phone ring), nobody is blocked, and their "Who can call me" allows it.
* When it's over, a line goes into the chat as a message ("📞 Voice call · 3:12"), which new apps show as a call card
  and older ones as words. A call nobody took stays unread for the person called, like a missed call.
"""
import logging
import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm, live
from .auth import json_body
from .models import (AppConfig, PeopleConnection, PesuBlock, PesuChat, PesuMessage, PesuUser, SupportCall, TalkCall,
                     TalkWebLink)

logger = logging.getLogger(__name__)

RING = timedelta(seconds=45)          # how long it rings (the devices stop by themselves too)
RING_LOST = timedelta(seconds=60)     # still "ringing" after this: the caller's phone went away
QUIET = timedelta(seconds=150)        # a call neither side has reported for this long is over (they report each minute)
CALLS_PER_10_MIN = 20                 # one person's calls
UNANSWERED_PER_10_MIN = 5             # …and to someone who isn't answering
FROM = ("", "people", "off")          # Who can call me: everyone I chat with · my People connections · nobody

OVER = ("declined", "missed", "cancelled", "ended", "busy")


def _no(message, status, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def _ms(dt):
    return int(dt.timestamp() * 1000) if dt else 0


def _client(body):
    return str(body.get("client") or "")[:40]


# --------------------------------------------------------------------------- who may ring whom
def in_people(x, y):
    """Both signed in and connected to each other in People."""
    if not x.account_id or not y.account_id:
        return False
    return PeopleConnection.objects.filter(Q(a_id=x.account_id, b_id=y.account_id) | Q(a_id=y.account_id, b_id=x.account_id),
                                           state="open").exists()


def they_know_me(chat, peer):
    """The person called has had a hand in this chat: they started it, accepted it or wrote in it."""
    if chat.a_id == peer.id or chat.b_wrote:
        return True
    if PesuMessage.objects.filter(chat=chat, sender=peer).exists():  # a chat from before b_wrote was kept
        PesuChat.objects.filter(pk=chat.pk).update(b_wrote=True)
        return True
    return False


def too_old(user):
    """None of their phones knows calls yet (SyncUp 15 or older), and they don't use Talk in a browser either."""
    from .pesu import _tokens
    return bool(_tokens(user)) and not _tokens(user, calls=True) and not TalkWebLink.objects.filter(user=user, state="linked").exists()


def refusal(chat, me, direct=None):
    """Why [me] can't ring the other person in [chat] (words to show), or None."""
    from .pesu import reachable
    peer = chat.peer(me)
    if not AppConfig.load().talk_calls_enabled:
        return "Calls are switched off right now."
    if chat.state != "open":
        return "You can call once they accept your request."
    if peer.banned_at or not reachable(peer):
        return "This person can't be called right now."
    if PesuBlock.objects.filter(by=me, who=peer).exists():
        return "Unblock them to call."
    if too_old(peer):
        return "Their SyncUp is an older version. You can call them once they update it."
    if PesuBlock.objects.filter(by=peer, who=me).exists() or peer.calls_from == "off":
        return "They aren't taking calls on Talk."
    if peer.calls_from == "people":
        if not (in_people(me, peer) if direct is None else direct):
            return "They only take calls from their People connections."
    elif not they_know_me(chat, peer):
        return "You can call after they write back to you once."
    return None


def for_thread(chat, me):
    """The chat's call buttons: {ok, why, direct}."""
    direct = in_people(me, chat.peer(me))
    why = refusal(chat, me, direct)
    return {"ok": why is None, "why": why or "", "direct": direct}


# --------------------------------------------------------------------------- shapes and telling both sides
def call_dict(call, me):
    """One side's view of a call."""
    from .pesu import person_dict
    mine = call.caller_id == me.id
    chat = call.chat
    now = timezone.now()
    return {
        "id": call.token, "chat": call.chat_id, "video": call.video, "state": call.state, "mine": mine,
        "peer": person_dict(call.callee if mine else call.caller), "direct": call.direct,
        # Locked on their side (talk_lock): ringing doesn't say who it is.
        "locked": bool(chat.a_locked if chat.a_id == me.id else chat.b_locked),
        "room": f"room:call-{call.token}", "caller_client": call.caller_client, "callee_client": call.callee_client,
        "age_ms": int((now - call.created_at).total_seconds() * 1000), "ring_ms": int(RING.total_seconds() * 1000),
        "talked_ms": int(((call.ended_at or now) - call.answered_at).total_seconds() * 1000) if call.answered_at else 0,
    }


def _tell(call, push=True):
    """The call's new state to both people's open devices; and to the called person's phones, which may be ringing (or
    must start to) with SyncUp closed."""
    live.publish_many([(f"pesu:{u.code}", {"kind": "call", "call": call_dict(call, u)}) for u in (call.caller, call.callee)
                       if not u.banned_at])
    if not push:
        return
    from .pesu import _tokens
    try:
        fcm.send_silent(_tokens(call.callee, calls=True), {"type": "talk_call", "call": call.token, "state": call.state,
                                               "client": call.callee_client},
                        priority="high", ttl=int(RING.total_seconds()))
    except Exception as e:  # noqa: BLE001 — Firebase not set up locally, network trouble…
        logger.info("Call push not sent: %s", e)


# --------------------------------------------------------------------------- the line in the chat
def spoken(seconds):
    """3:12, 1:02:03."""
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def log_text(call):
    kind = "🎥 Video call" if call.video else "📞 Voice call"
    if call.answered_at:
        return f"{kind} · {spoken((call.ended_at - call.answered_at).total_seconds())}"
    return f"{kind} · " + {"declined": "Declined", "busy": "Busy"}.get(call.state, "No answer")


def _log(call):
    """The finished call as a message in the chat, from the caller."""
    from .pesu import message_dict, nudge
    chat = PesuChat.objects.select_related("a", "b").get(pk=call.chat_id)
    last = PesuMessage.objects.filter(chat=chat).order_by("-id").values_list("id", flat=True).first() or 0
    msg = PesuMessage.objects.create(chat=chat, sender=call.caller, text=log_text(call))
    missed = call.state in ("missed", "cancelled", "busy")
    fields = ["a_hidden", "b_hidden", "last_at"]
    for user in (call.caller, call.callee):
        side = chat.side(user)
        # Read, unless they missed it — or have older messages they haven't read.
        if user.id == call.callee_id and (missed or getattr(chat, f"{side}_read") < last):
            continue
        setattr(chat, f"{side}_read", msg.id)
        fields.append(f"{side}_read")
    chat.a_hidden = chat.b_hidden = False
    chat.last_at = msg.created_at
    chat.save(update_fields=fields)
    peer = call.callee
    live.publish_many([
        (None if peer.banned_at else f"pesu:{peer.code}",
         {"kind": "pesu", "chat": chat.id, "what": "message", "msg": message_dict(msg, peer), "quiet": not missed,
          "locked": chat.a_locked if chat.a_id == peer.id else chat.b_locked}),
        (f"pesu:{call.caller.code}", {"kind": "pesu", "chat": chat.id, "what": "sent", "msg": message_dict(msg, call.caller)}),
    ])
    if missed:
        nudge(peer, chat, "message", live_too=False)
    return msg


def _finish(call, state, push=True):
    """Close [call] (locked by the caller of this) with its line in the chat."""
    call.state, call.ended_at = state, timezone.now()
    call.save(update_fields=["state", "ended_at"])
    _tell(call, push=push)
    _log(call)


def settle(user=None, now=None):
    """Calls left open by phones that went away: a ring nobody stopped is missed, a call nobody reports is over."""
    now = now or timezone.now()
    qs = TalkCall.objects.select_related("chat", "caller", "callee")
    if user is not None:
        qs = qs.filter(Q(caller=user) | Q(callee=user))
    n = 0
    for call in qs.filter(Q(state="ringing", created_at__lt=now - RING_LOST) | Q(state="answered", beat_at__lt=now - QUIET))[:200]:
        with transaction.atomic():
            fresh = TalkCall.objects.select_for_update().filter(pk=call.pk, state=call.state).first()
            if fresh is None:
                continue
            call.state, call.ended_at = ("missed", now) if call.state == "ringing" else ("ended", call.beat_at)
            call.save(update_fields=["state", "ended_at"])
        _tell(call, push=False)
        _log(call)
        n += 1
    return n


def cleanup(now=None):
    """Nightly: close what was left open, and drop old rows (the chat's own line stays as long as its messages do)."""
    now = now or timezone.now()
    return {"talk_calls_closed": settle(now=now),
            "talk_calls": TalkCall.objects.filter(state__in=OVER, created_at__lt=now - timedelta(days=7)).delete()[0]}


# --------------------------------------------------------------------------- the API (wired up with pesu.pesu_api below)
def _start(request, chat_id):
    from .pesu import _my_chat
    me = request.pesu
    chat = _my_chat(request, chat_id)
    peer = chat.peer(me)
    body = json_body(request) or {}
    settle(me)
    settle(peer)
    direct = in_people(me, peer)
    why = refusal(chat, me, direct)
    if why:
        return _no(why, 403)
    # They're ringing me at this very moment: this is the answer to it.
    theirs = TalkCall.objects.filter(chat=chat, caller=peer, state="ringing", created_at__gte=timezone.now() - RING).first()
    if theirs is not None:
        return _answer(me, theirs.token, body)
    if not live.configured():
        return _no("Calls need SyncUp Live, which isn't set up.", 503)
    if not direct and body.get("relay") is not True:
        return _no("Calls with people outside your People connections go through SyncUp's call relay, and it isn't "
                   "switched on yet.", 503, relay=True)
    recent = TalkCall.objects.filter(caller=me, created_at__gte=timezone.now() - timedelta(minutes=10))
    if recent.count() >= CALLS_PER_10_MIN:
        return _no("You've made a lot of calls. Wait a few minutes.", 429)
    if recent.filter(callee=peer, answered_at__isnull=True).count() >= UNANSWERED_PER_10_MIN:
        return _no("They aren't answering. Try again in a few minutes, or leave a message.", 429)
    # My own ring that's still going (another of my devices, or this one came back): it makes way for the new one.
    for old in TalkCall.objects.select_related("chat", "caller", "callee").filter(caller=me, state="ringing"):
        _finish(old, "cancelled")
    # A call between the two of us that the server still thinks is on (a phone or browser that closed in the middle):
    # ringing again means it's over.
    for old in TalkCall.objects.select_related("chat", "caller", "callee").filter(chat=chat, state="answered"):
        _finish(old, "ended")
    call = TalkCall.objects.create(token=secrets.token_urlsafe(18), chat=chat, caller=me, callee=peer, direct=direct,
                                   video=body.get("video") is True, caller_client=_client(body))
    if (TalkCall.objects.filter(Q(caller=peer) | Q(callee=peer), state="answered").exists()
            or (peer.account_id and SupportCall.objects.filter(account_id=peer.account_id, state="answered").exists())):
        _finish(call, "busy", push=False)
    else:
        if chat.b_id == me.id:  # calling someone says they may call back
            PesuChat.objects.filter(pk=chat.pk).update(b_wrote=True)
        _tell(call)
    return JsonResponse({"call": call_dict(call, me)})


def _mine(me, token):
    call = TalkCall.objects.select_related("chat", "chat__a", "chat__b", "caller", "callee").filter(
        Q(caller=me) | Q(callee=me), token=token).first()
    if call is None:
        raise Http404
    return call


def _answer(me, token, body):
    client = _client(body)
    with transaction.atomic():
        TalkCall.objects.select_for_update().filter(token=token).first()  # one answer wins
        call = _mine(me, token)
        if call.callee_id != me.id:
            return _no("This is your own call.", 400)
        if call.state == "answered" and call.callee_client == client:
            return JsonResponse({"call": call_dict(call, me)})
        if call.state == "answered":
            return _no("Answered on another device.", 409, call=call_dict(call, me))
        if call.state != "ringing" or timezone.now() - call.created_at > RING_LOST:
            return _no("The call has ended.", 410, call=call_dict(call, me))
        now = timezone.now()
        call.state, call.answered_at, call.beat_at, call.callee_client = "answered", now, now, client
        call.save(update_fields=["state", "answered_at", "beat_at", "callee_client"])
    _tell(call)
    return JsonResponse({"call": call_dict(call, me)})


def _act(request, token, action):
    me = request.pesu
    body = json_body(request) or {}
    if action == "answer":
        return _answer(me, token, body)
    call = _mine(me, token)
    mine = call.caller_id == me.id
    if action == "beat":
        if call.state == "answered":
            TalkCall.objects.filter(pk=call.pk, state="answered").update(beat_at=timezone.now())
        return JsonResponse({"call": call_dict(call, me)})
    # What each side may make of it: the caller stops ringing (cancel, or missed when it rang out), the person called
    # declines; either ends a call that was answered.
    new = {("cancel", True): "cancelled", ("missed", True): "missed", ("decline", False): "declined"}.get((action, mine))
    if action not in ("end", "cancel", "missed", "decline"):
        raise Http404
    with transaction.atomic():
        locked = TalkCall.objects.select_for_update().filter(pk=call.pk).first()
        state = locked.state if locked else "ended"
        if state == "answered" and action in ("end", "cancel", "missed"):
            # A phone that only rang can't end the call another device of that person took.
            if not mine and (locked.callee_client or "") != _client(body):
                new = None
            else:
                new = "ended"
        elif state == "ringing":
            new = new or ("cancelled" if mine else "declined")
        else:
            new = None
        if new is not None:
            call.answered_at = locked.answered_at
            call.state, call.ended_at = new, timezone.now()
            call.save(update_fields=["state", "ended_at"])
    if new is None:
        return JsonResponse({"call": call_dict(_mine(me, token), me)})
    _tell(call)
    _log(call)
    return JsonResponse({"call": call_dict(call, me)})


def _now(request):
    """A call ringing me: for an app or a browser that opened while it rings."""
    me = request.pesu
    call = TalkCall.objects.select_related("chat", "chat__a", "chat__b", "caller", "callee").filter(
        callee=me, state="ringing", created_at__gte=timezone.now() - RING).order_by("-id").first()
    return JsonResponse({"call": call_dict(call, me) if call else None})


def _one(request, token):
    return JsonResponse({"call": call_dict(_mine(request.pesu, token), request.pesu)})


def _wire():
    from .pesu import pesu_api
    start = csrf_exempt(require_http_methods(["POST"])(pesu_api()(_start)))
    act = csrf_exempt(require_http_methods(["POST"])(
        pesu_api(seen=lambda r: not r.path.endswith(("/beat", "/missed")))(_act)))
    now = require_http_methods(["GET"])(pesu_api(seen=False)(_now))
    one = require_http_methods(["GET"])(pesu_api(seen=False)(_one))
    return start, act, now, one


start, act, now, one = _wire()
