"""Locked chats in Talk (user, 12 Dec 2026).

A person hides one or more 1:1 chats in a secret place, opened with Talk's own PIN — apart from SyncUp's App lock —
or, on the phone, the fingerprint (kept on that phone). Locked chats stay in the chat list the server sends, marked
"locked"; the phone keeps them out of sight until opened (pull down on the list, or the PIN typed in Talk's search),
the browser shows a "Locked chats" entry that asks for the PIN. Their notices say only "1 new message" — no name, no
words (pesu.nudge sends "locked").

Forgot the PIN: resetting it unlocks every locked chat (nothing is deleted).

  POST pesu/lock/pin    {pin, old_pin?}  set (4–6 digits) or change (the old one first)
  POST pesu/lock/check  {pin}            right or wrong; 5 wrong tries, then 10 minutes' wait
  POST pesu/lock/reset                   forget the PIN; every locked chat back in the list
  POST pesu/chats/<id>/lock {locked}     lock / unlock one chat (a PIN must be set to lock)
"""
import re

from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import pesu
from .auth import json_body
from .models import PesuChat, PesuUser

PIN = re.compile(r"^\d{4,6}$")
TRIES, WAIT = 5, 600


def _tries_key(user):
    return f"talk-lock-tries:{user.id}"


def right_pin(user, pin):
    """Checks [pin], counting wrong tries; (ok, refusal response or None)."""
    key = _tries_key(user)
    wrong = cache.get(key, 0)
    if wrong >= TRIES:
        return False, pesu._no("Too many wrong tries. Try again in 10 minutes.", 429, wait=True)
    if user.lock_pin and check_password(str(pin or ""), user.lock_pin):
        cache.delete(key)
        return True, None
    cache.set(key, wrong + 1, WAIT)
    left = TRIES - wrong - 1
    return False, pesu._no("Wrong PIN." + (f" {left} tr{'y' if left == 1 else 'ies'} left." if left else ""), 403, left=left)


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api(web=False)
def set_pin(request):
    me_, body = request.pesu, json_body(request) or {}
    pin = str(body.get("pin") or "")
    if not PIN.match(pin):
        return pesu._no("Use 4 to 6 numbers.", 400)
    if me_.lock_pin:
        ok, refused = right_pin(me_, body.get("old_pin"))
        if not ok:
            return refused
    me_.lock_pin = make_password(pin)
    me_.save(update_fields=["lock_pin"])
    return JsonResponse({"ok": True, "me": pesu.me_dict(me_)})


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def check(request):
    me_ = request.pesu
    if not me_.lock_pin:
        return pesu._no("Set a chat lock PIN on your phone first: Talk settings, then Locked chats.", 400, no_pin=True)
    ok, refused = right_pin(me_, (json_body(request) or {}).get("pin"))
    return JsonResponse({"ok": True}) if ok else refused


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api(web=False)
def reset(request):
    """Forgot the PIN: it goes, and every chat I locked comes back to my list."""
    me_ = request.pesu
    PesuChat.objects.filter(a=me_, a_locked=True).update(a_locked=False)
    PesuChat.objects.filter(b=me_, b_locked=True).update(b_locked=False)
    PesuUser.objects.filter(pk=me_.pk).update(lock_pin="")
    me_.lock_pin = ""
    cache.delete(_tries_key(me_))
    return JsonResponse({"ok": True, "me": pesu.me_dict(me_)})


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def lock_chat(request, chat_id):
    me_ = request.pesu
    chat = pesu._my_chat(request, chat_id)
    on = bool((json_body(request) or {}).get("locked"))
    if on and not me_.lock_pin:
        return pesu._no("Set a chat lock PIN first: Talk settings, then Locked chats.", 400, no_pin=True)
    side = chat.side(me_)
    setattr(chat, f"{side}_locked", on)
    chat.save(update_fields=[f"{side}_locked"])
    return JsonResponse({"ok": True, "locked": on})
