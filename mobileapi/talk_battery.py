"""Talk: share your real battery level with the people you talk to (user, 12 Dec 2026 — app release 15).

* Off until the person turns it on (PesuUser.battery_share = ""). On, they pick who: "people" = their People
  connections (signed in only), or "chats" = anyone with a Talk chat with them.
* Fair swap: you see someone's battery only while you share yours too.
* Only the level (0–100) and charging are kept — nothing else about the phone.
* A level older than [FRESH] isn't shown at all (too old to mean anything).
* Shown in a 1:1 chat's header and the person's info page (the app); the chat list and group chats show none.
* While SyncUp is open the phone sends changes (at most about once a minute) and the people who can see it get them
  at once over SyncUp Live. When it's closed, a 30-minute check sends it, and opening someone's chat asks their phone
  for a fresh one with a silent push — at most once every [PING_EVERY].
"""
import logging
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import fcm, live
from .models import PeopleConnection, PesuChat, PesuUser

logger = logging.getLogger(__name__)

SHARES = ("", "people", "chats")
FRESH = timedelta(hours=2)
PING_EVERY = timedelta(minutes=10)
STALE_AFTER = timedelta(minutes=10)   # opening the chat asks for a new one when it's older than this


def _ms(dt):
    return int(dt.timestamp() * 1000)


def connected(x, y):
    """[x] and [y] are People connections (both signed in, connected one to one)."""
    if not x.account_id or not y.account_id:
        return False
    a, b = x.account_id, y.account_id
    return PeopleConnection.objects.filter(state="open").filter(Q(a_id=a, b_id=b) | Q(a_id=b, b_id=a)).exists()


def chatting(x, y):
    """[x] and [y] have a Talk chat that's open (a request not yet accepted doesn't count)."""
    return PesuChat.objects.filter(state="open").filter(Q(a=x, b=y) | Q(a=y, b=x)).exists()


def in_circle(viewer, owner):
    """[viewer] is among the people [owner] shares their battery with (whatever [viewer] shares)."""
    if not owner.battery_share or owner.banned_at or viewer.id == owner.id:
        return False
    if owner.battery_share == "people":
        return connected(viewer, owner)
    return chatting(viewer, owner)


def level_dict(owner):
    return {"level": owner.battery_level, "charging": owner.battery_charging, "at_ms": _ms(owner.battery_at)}


def for_view(viewer, owner):
    """What [viewer]'s app shows about [owner]'s battery: the level ({level, charging, at_ms}); {"hint": true} when
    [owner] shares with them but [viewer] doesn't share (the fair-swap invite); None — nothing at all."""
    if not in_circle(viewer, owner):
        return None
    if not viewer.battery_share:
        return {"hint": True}
    if owner.battery_level is None or owner.battery_at is None or timezone.now() - owner.battery_at > FRESH:
        return None
    return level_dict(owner)


def set_share(user, share):
    """Battery sharing on ("people" / "chats") or off (""): off forgets the level at once."""
    share = share if share in SHARES else ""
    if share == "people" and not user.account_id:
        share = "chats"  # People connections need a sign-in
    user.battery_share = share
    fields = ["battery_share"]
    if not share:
        user.battery_level, user.battery_charging, user.battery_at = None, False, None
        fields += ["battery_level", "battery_charging", "battery_at"]
    user.save(update_fields=fields)


def _viewers(user):
    """(chat, peer) for the open chats whose other person may see [user]'s battery (they share too)."""
    chats = PesuChat.objects.select_related("a", "b").filter(state="open").filter(Q(a=user) | Q(b=user))
    out = []
    for c in chats[:300]:
        peer = c.peer(user)
        if peer.battery_share and not peer.banned_at and in_circle(peer, user):
            out.append((c, peer))
    return out


def _tokens(user):
    from .pesu import _tokens as pesu_tokens
    return pesu_tokens(user)


def report(user, body):
    """{level: 0–100, charging}: [user]'s phone's battery now (pesu.battery; only kept while sharing is on). The
    people who can see it get the change at once over SyncUp Live. → (answer dict, http status)."""
    if not user.battery_share:
        return {"ok": True, "kept": False}, 200
    try:
        level = int(body.get("level"))
    except (TypeError, ValueError):
        return {"error": "level is 0–100."}, 400
    if not 0 <= level <= 100:
        return {"error": "level is 0–100."}, 400
    charging = body.get("charging") is True
    changed = level != user.battery_level or charging != user.battery_charging
    user.battery_level, user.battery_charging, user.battery_at = level, charging, timezone.now()
    user.save(update_fields=["battery_level", "battery_charging", "battery_at"])
    if changed:
        d = level_dict(user)
        try:
            live.publish_many([(f"pesu:{peer.code}", {"kind": "pesu", "chat": c.id, "what": "battery", "battery": d})
                               for c, peer in _viewers(user)])
        except Exception as e:  # noqa: BLE001 — Live is optional; the chat fetches it when opened
            logger.info("Battery not sent live: %s", e)
    return {"ok": True, "kept": True}, 200


def chat_opened(viewer, owner):
    """[viewer] opened their chat with [owner]: if [owner]'s battery is getting old, ask their phone for a fresh one
    (a silent push; at most one every PING_EVERY). Never fails the request."""
    try:
        if not viewer.battery_share or not in_circle(viewer, owner):
            return
        now = timezone.now()
        if owner.battery_at and now - owner.battery_at < STALE_AFTER:
            return
        if owner.battery_ping_at and now - owner.battery_ping_at < PING_EVERY:
            return
        if not PesuUser.objects.filter(pk=owner.pk).filter(
                Q(battery_ping_at__isnull=True) | Q(battery_ping_at__lt=now - PING_EVERY)).update(battery_ping_at=now):
            return  # another request just did it
        fcm.send_silent(_tokens(owner), {"type": "battery"}, priority="high")
    except Exception as e:  # noqa: BLE001 — Firebase not set up locally, network trouble…
        logger.info("Battery ping not sent: %s", e)
