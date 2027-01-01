"""Calls with SyncUp Support (user, 1 Jan 2027 — app release 16): voice and video in the chat with admin, between a
person and support. Any account can be called, in Talk or not. Support answers and calls from two places: the admin
portal in a browser, and the phone of every support agent (AppAccount.admin_chat_mode).

  person:  POST chat/call {video, client}
  agent:   POST chat/inbox/<account>/call {video, client}
  both:    GET  chat/calls/now                 a call ringing me right now
           GET  chat/calls/<token>             where a call stands
           POST chat/calls/<token>/answer | decline | cancel | missed | end | beat   {client}
  portal:  the same under /mobile/ with the admin's own sign-in, and /mobile/call (the call's window)

It works like Talk calls (talk_calls.py), with the same apps and the same words, and differs in this:
* A call to support rings all of support at once; the first to answer has it. One of them declining only stops their
  own phone — unless as many have declined as there are agents: then the person is told.
* A call from support rings all of the person's phones, and Talk in their browser if they use it.
* The two devices may connect straight to each other (support and the person know each other; the relay's free traffic
  is small); through the call relay when they can't.
* The line in the chat is a message from the one who called, unread for the other side only when they missed it.
"""
import logging
import secrets
from datetime import timedelta
from functools import wraps

from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm, live
from .admin_views import superuser_required
from .app_versions import takes_calls
from .auth import app_token_or_talk_web, app_token_required, json_body
from .models import AppAccount, AppChatMessage, AppConfig, AppDevice, PesuUser, SupportCall, TalkCall
from .talk_calls import (CALLS_PER_10_MIN, OVER, QUIET, RING, RING_LOST, UNANSWERED_PER_10_MIN, _client, _no,
                         log_text)

logger = logging.getLogger(__name__)

NAME = "SyncUp Support"  # what a person sees; who of the team it is stays inside the team, as in the chat


# --------------------------------------------------------------------------- who is asking
class Me:
    """The person (their phones, Talk in their browser) or one of support (an agent's phone, the admin portal)."""

    def __init__(self, account=None, console="", web=False):
        self.account, self.console, self.web = account, console, web

    @property
    def support(self):
        # A browser linked to an agent's own Talk never acts for support.
        return bool(self.console) or bool(self.account and self.account.admin_chat_mode and not self.web)

    @property
    def key(self):
        return f"c{self.console}" if self.console else f"a{self.account.id}"

    def in_support(self, call):
        """Which side of [call] I'm on: True support, False the person; 404 when it isn't mine."""
        if self.account is not None and call.account_id == self.account.id:
            return False
        if self.support:
            return True
        raise Http404

    def has(self, call):
        """The one of support who has this call (made it or answered it)."""
        return bool(self.console and call.console == self.console) or bool(self.account and call.agent_id == self.account.id)


# --------------------------------------------------------------------------- phones that can ring
def ringable(accounts):
    """Push tokens of these accounts' phones that know calls (SyncUp 16 or newer; a TV has no microphone)."""
    rows = (AppDevice.objects.filter(account__in=accounts, is_active=True, is_tv=False).exclude(fcm_token="")
            .exclude(fcm_token__isnull=True).values_list("fcm_token", "app_version"))
    return list(dict.fromkeys(token for token, version in rows if takes_calls(version)))


def agents(but=None):
    qs = AppAccount.objects.filter(admin_chat_mode=True, is_active=True)
    return list(qs.exclude(pk=but.pk) if but is not None else qs)


def talk_web(account):
    """The person's Talk ID when a browser is linked to it: that browser rings too."""
    return PesuUser.objects.filter(account=account, banned_at__isnull=True, web_links__state="linked").distinct().first()


def refusal(account, from_support):
    """Why there can be no call with [account] now (words to show), or None."""
    cfg = AppConfig.load()
    if not cfg.chat_enabled:
        return "Chat is switched off right now."
    if cfg.support_calls == "off":
        return "Calls are switched off right now."
    if not live.configured():
        return "Calls need SyncUp Live, which isn't set up."
    if not from_support:
        return None if cfg.support_calls == "both" else "Support calls you when it's needed. Leave a message here."
    if not account.is_active:
        return "This account is switched off."
    if ringable([account]) or talk_web(account) is not None:
        return None
    if AppDevice.objects.filter(account=account, is_active=True, is_tv=False).exists():
        return "Their SyncUp is an older version. You can call them once they update it."
    return "They aren't signed in to SyncUp on a phone right now."


def for_thread(account, from_support):
    """The chat's call buttons: {ok, why}, or None for no buttons at all."""
    cfg = AppConfig.load()
    if not live.configured() or cfg.support_calls == "off" or (not from_support and cfg.support_calls != "both"):
        return None
    why = refusal(account, from_support)
    return {"ok": why is None, "why": why or "", "direct": True}


# --------------------------------------------------------------------------- shapes and telling both sides
def call_dict(call, support):
    """One side's view of a call, in the same shape as a Talk call's (talk_calls.call_dict)."""
    now = timezone.now()
    a = call.account
    peer = ({"code": f"acct{a.id}", "shown": a.login_label, "name": a.name or a.login_label} if support
            else {"code": "support", "shown": NAME, "name": NAME})
    return {
        "id": call.token, "support": True, "chat": a.id if support else 0, "video": call.video, "state": call.state,
        "mine": call.from_support == support, "peer": {**peer, "gone": False, "last_seen_ms": 0}, "direct": True,
        "locked": False, "room": f"room:call-{call.token}",
        "caller_client": call.caller_client, "callee_client": call.callee_client,
        "age_ms": int((now - call.created_at).total_seconds() * 1000), "ring_ms": int(RING.total_seconds() * 1000),
        "talked_ms": int(((call.ended_at or now) - call.answered_at).total_seconds() * 1000) if call.answered_at else 0,
        # Inside the team: who has it ("Answered by Priya").
        "by": ((call.agent.name if call.agent_id else call.console) or "") if support else "",
    }


def _push(tokens, call, state=None):
    if not tokens:
        return
    try:
        fcm.send_silent(tokens, {"type": "talk_call", "support": "1", "call": call.token, "state": state or call.state,
                                 "client": call.callee_client},
                        priority="high", ttl=int(RING.total_seconds()))
    except Exception as e:  # noqa: BLE001 — Firebase not set up locally, network trouble…
        logger.info("Support call push not sent: %s", e)


def _tell(call, push=True):
    """The call's new state to the person's devices and to all of support; and a push to the phones it rings on."""
    person, support = {"kind": "call", "call": call_dict(call, False)}, {"kind": "call", "call": call_dict(call, True)}
    rooms = [(f"acct:{call.account_id}", person), ("agents", support)]
    web = talk_web(call.account)
    if web is not None:
        rooms.append((f"pesu:{web.code}", person))
    live.publish_many(rooms)
    if push:
        _push(ringable([call.account] if call.from_support else agents(but=call.account)), call)


# --------------------------------------------------------------------------- the line in the chat
def _log(call):
    """The finished call as a message in the chat, from the side that called."""
    from .chat_views import _notify_admin_reply, _notify_agents_new_message
    sender, unread = ("admin", "read_by_user") if call.from_support else ("user", "read_by_admin")
    missed = call.state in ("missed", "cancelled", "busy")
    # Read, unless they missed it — or have older messages they haven't read (✓✓ goes up to the newest read one).
    read = not missed and not AppChatMessage.objects.filter(account_id=call.account_id, sender=sender, **{unread: False}).exists()
    text = log_text(call)
    msg = AppChatMessage.objects.create(account_id=call.account_id, sender=sender, body=text,
                                        author=call.agent if call.from_support else None,
                                        **{"read_by_user": True, "read_by_admin": True, unread: read})
    if missed:
        try:
            (_notify_admin_reply if call.from_support else _notify_agents_new_message)(call.account, text)
        except Exception as e:  # noqa: BLE001
            logger.info("Missed support call push not sent: %s", e)
    return msg


def _calls():
    return SupportCall.objects.select_related("account", "agent")


def _close(call, state, was, push=True, at=None):
    """End [call], which was [was], with its line in the chat. False: someone else just did."""
    at = at or timezone.now()
    if not SupportCall.objects.filter(pk=call.pk, state=was).update(state=state, ended_at=at):
        return False
    call.refresh_from_db()
    _tell(call, push=push)
    _log(call)
    return True


def settle(account=None, now=None):
    """Calls left open by a phone or a browser that went away: a ring nobody stopped is missed, a call nobody reports
    is over."""
    now = now or timezone.now()
    qs = _calls()
    if account is not None:
        qs = qs.filter(account=account)
    n = 0
    for call in qs.filter(Q(state="ringing", created_at__lt=now - RING_LOST) | Q(state="answered", beat_at__lt=now - QUIET))[:200]:
        n += (_close(call, "missed", "ringing", push=False, at=now) if call.state == "ringing"
              else _close(call, "ended", "answered", push=False, at=call.beat_at))
    return n


def cleanup(now=None):
    """Nightly: close what was left open, drop old rows (the chat's own line stays as long as its messages do)."""
    now = now or timezone.now()
    return {"support_calls_closed": settle(now=now),
            "support_calls": SupportCall.objects.filter(state__in=OVER, created_at__lt=now - timedelta(days=7)).delete()[0]}


def on_a_call(account):
    """The person is talking right now: in Talk or with support."""
    return (SupportCall.objects.filter(account=account, state="answered").exists()
            or TalkCall.objects.filter(Q(caller__account=account) | Q(callee__account=account), state="answered").exists())


# --------------------------------------------------------------------------- what the devices ask for
def _start(me, account, body):
    settle(account)
    team = me.support and account.pk != getattr(me.account, "pk", None)
    why = refusal(account, team)
    if why:
        return _no(why, 403)
    # The other side is ringing at this very moment: this is the answer to it.
    theirs = _calls().filter(account=account, from_support=not team, state="ringing",
                             created_at__gte=timezone.now() - RING).first()
    if theirs is not None:
        return _answer(me, theirs, body)
    recent = SupportCall.objects.filter(account=account, from_support=team, created_at__gte=timezone.now() - timedelta(minutes=10))
    if recent.count() >= CALLS_PER_10_MIN:
        return _no("That's a lot of calls. Wait a few minutes.", 429)
    if recent.filter(answered_at__isnull=True).exclude(state="busy").count() >= UNANSWERED_PER_10_MIN:
        return _no("They aren't answering. Try again in a few minutes, or leave a message." if team
                   else "Nobody is free to answer right now. Leave a message and we'll reply.", 429)
    for old in _calls().filter(account=account, state__in=["ringing", "answered"]):
        if team and not me.has(old):
            who = call_dict(old, True)["by"] or "Someone in support"
            return _no(f"{who} is {'calling them' if old.state == 'ringing' else 'on a call with them'} right now.", 409)
        # My own, left behind by a device that went away: it makes way for the new one.
        _close(old, "cancelled" if old.state == "ringing" else "ended", old.state)
    call = SupportCall.objects.create(
        token=secrets.token_urlsafe(18), account=account, from_support=team, video=body.get("video") is True,
        caller_client=_client(body), agent=me.account if team and not me.console else None, console=me.console if team else "")
    if team and on_a_call(account):
        _close(call, "busy", "ringing", push=False)
    else:
        _tell(call)
    return JsonResponse({"call": call_dict(call, team)})


def _mine(me, token):
    """(the call, am I on support's side of it?)"""
    call = _calls().filter(token=token).first()
    if call is None:
        raise Http404
    return call, me.in_support(call)


def _answer(me, call, body):
    support, client = me.in_support(call), _client(body)
    if call.from_support == support:
        return _no("This call was made from your side.", 400)
    now = timezone.now()
    if call.state == "ringing" and now - call.created_at <= RING_LOST:
        who = {"agent": me.account if support and not me.console else None, "console": me.console if support else ""} if support else {}
        # One answer wins: only the first finds it still ringing.
        won = SupportCall.objects.filter(pk=call.pk, state="ringing").update(
            state="answered", answered_at=now, beat_at=now, callee_client=client, **who)
        call = _calls().get(pk=call.pk)
        if won:
            _tell(call)
            return JsonResponse({"call": call_dict(call, support)})
    d = call_dict(call, support)
    if call.state == "answered" and call.callee_client == client:
        return JsonResponse({"call": d})
    if call.state == "answered":
        return _no(f"Answered by {d['by']}." if d["by"] else "Answered on another device.", 409, call=d)
    return _no("The call has ended.", 410, call=d)


def _pass(call, me):
    """One of support said no: their own devices stop, it rings on for the others. Ends the call once as many have said
    no as there are agents (with one agent, that's the first)."""
    passed = list(dict.fromkeys([*call.passed, me.key]))
    SupportCall.objects.filter(pk=call.pk, state="ringing").update(passed=passed)
    call.passed = passed
    if len(passed) >= max(1, sum(1 for a in agents(but=call.account) if ringable([a]))):
        return _close(call, "declined", "ringing")
    gone = {**call_dict(call, True), "state": "declined"}
    if me.console:
        live.publish("admin", {"kind": "call", "call": gone, "for": me.console})
    else:
        live.publish(f"acct:{me.account.id}", {"kind": "call", "call": gone})
        _push(ringable([me.account]), call, state="declined")
    return True


def _act(me, token, action, body):
    if action not in ("answer", "end", "cancel", "missed", "decline", "beat"):
        raise Http404
    call, support = _mine(me, token)
    if action == "answer":
        return _answer(me, call, body)
    mine, client = call.from_support == support, _client(body)
    here = client == (call.caller_client if mine else call.callee_client)  # this device has (or makes) the call
    if action == "beat":
        if call.state == "answered" and here:
            SupportCall.objects.filter(pk=call.pk, state="answered").update(beat_at=timezone.now())
    elif call.state == "answered":
        # A device that only rang can't end the call another one took.
        if here and action != "decline":
            _close(call, "ended", "answered")
    elif call.state == "ringing" and mine:
        if here or not support:  # …and one of support can't stop a colleague's ring
            _close(call, "missed" if action == "missed" else "cancelled", "ringing")
    elif call.state == "ringing" and action != "missed":
        if support:
            _pass(call, me)
        else:
            _close(call, "declined", "ringing")
    return JsonResponse({"call": call_dict(_calls().get(pk=call.pk), support)})


def _now(me):
    """A call ringing me: for an app or a page that opened while it rings."""
    ringing = _calls().filter(state="ringing", created_at__gte=timezone.now() - RING).order_by("-id")
    if me.account is not None:
        call = ringing.filter(account=me.account, from_support=True).first()
        if call is not None:
            return JsonResponse({"call": call_dict(call, False)})
    if me.support:
        for call in ringing.filter(from_support=False):
            if me.key not in call.passed and call.account_id != getattr(me.account, "pk", None):
                return JsonResponse({"call": call_dict(call, True)})
    return JsonResponse({"call": None})


def _one(me, token):
    call, support = _mine(me, token)
    return JsonResponse({"call": call_dict(call, support)})


# --------------------------------------------------------------------------- phones, and Talk in a browser
def _me(request):
    return Me(request.account, web=getattr(request, "talk_web", None) is not None)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def start(request):
    """The person calls support."""
    if request.account.admin_chat_mode:
        return _no("Support agents use the inbox.", 403)
    return _start(_me(request), request.account, json_body(request) or {})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def agent_start(request, account_id):
    """A support agent calls anyone."""
    if not request.account.admin_chat_mode:
        return _no("This is for support agents.", 403)
    account = get_object_or_404(AppAccount, id=account_id)
    if account.pk == request.account.pk:
        return _no("That's you.", 400)
    return _start(_me(request), account, json_body(request) or {})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_or_talk_web
def act(request, token, action):
    return _act(_me(request), token, action, json_body(request) or {})


@require_http_methods(["GET"])
@app_token_or_talk_web
def now(request):
    return _now(_me(request))


@require_http_methods(["GET"])
@app_token_or_talk_web
def one(request, token):
    return _one(_me(request), token)


# --------------------------------------------------------------------------- the admin portal (Django's own sign-in + CSRF)
def _portal(methods):
    def deco(view):
        @require_http_methods(methods)
        @superuser_required
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            return view(Me(console=request.user.get_username()), request, *args, **kwargs)
        return wrapper
    return deco


@_portal(["POST"])
def portal_start(me, request, account_id):
    return _start(me, get_object_or_404(AppAccount, id=account_id), json_body(request) or {})


@_portal(["POST"])
def portal_act(me, request, token, action):
    return _act(me, token, action, json_body(request) or {})


@_portal(["GET"])
def portal_now(me, request):
    return _now(me)


@_portal(["GET"])
def portal_one(me, request, token):
    return _one(me, token)


@_portal(["GET"])
def portal_window(me, request):
    """The call's own window (so the portal stays usable during a call): ?to=<account>&video=1 makes one,
    ?answer=<token> takes one."""
    to = request.GET.get("to") or ""
    account = get_object_or_404(AppAccount, id=int(to)) if to.isdigit() else None
    return render(request, "mobileapi/call_window.html", {"start": {
        "to": account and {"id": account.id, "name": account.name or account.login_label, "label": account.login_label},
        "video": request.GET.get("video") == "1", "answer": (request.GET.get("answer") or "")[:60],
    }})
