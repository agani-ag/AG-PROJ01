"""Pesu — anonymous chat in the app's Nearby section (user, 2 Dec 2026: SyncHub's J6 made native).

Who's who:
  * every person has an anonymous Pesu ID (8 letters/digits, shown ABCD-EFGH) — anyone with it can message them;
  * signed out, the phone holds a secret key for its ID ("X-Talk-Key: <code>.<secret>"; only a hash is kept);
  * signed in, the person IS their account's Pesu user and the sign-in token is enough — the same ID on every
    phone. A phone that had an anonymous ID when it signed in brings it along: it becomes the account's ID, or,
    when the account already has one, its chats move over (merge) and the anonymous ID goes;
  * signed-in people can also find someone by email or phone — that always sends a REQUEST to accept;
  * "New people must send a request first" is each person's own setting (off by default); findable by email /
    phone is on by default.

Safety (Play's rules for chat apps): 18+ and the terms are agreed before an ID is made; block; report a chat (the
admin can read ONLY reported chats — a snapshot is kept with the report); bans stick to the ID and the phone; the
terms and the child-safety standards are public pages. Pictures, videos and voice go up to Cloudinary from the phone
(a signed upload into the sender's own folder, checked like the admin chat's pictures) — never an outside link.

Pushes are silent ({"type": "pesu", "chat": id, "what": ...}): no message text goes through Firebase; the phone
fetches and shows the notification itself.

  GET/POST pesu/me · POST pesu/start · POST pesu/me/delete · POST pesu/media
  GET pesu/chats · POST pesu/chats/start · POST pesu/find · GET pesu/chats/<id>
  POST pesu/chats/<id>/send · accept · decline · hide · report
  POST pesu/block · POST pesu/unblock · GET pesu/blocked
  Extras (11 Dec 2026): send {reply_to?} · POST pesu/chats/<id>/messages/<mid>/react {emoji} · thread ?from_id=
  (talk_more.py: POST pesu/forward · GET pesu/search · GET pesu/chats/<id>/search)
"""
import hmac
import logging
import re
import secrets
import time
from datetime import date, timedelta
from functools import wraps

import requests
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import cloud_api, fcm, live, talk_battery, talk_extras
from .auth import _extract_bearer, json_body
from .identity import normalize_email, normalize_phone
from .models import (AppAccount, AppAuthToken, AppConfig, AppDevice, PesuBlock, PesuChat, PesuMessage,
                     PesuReaction, PesuReport, PesuUser, age_on)

logger = logging.getLogger(__name__)

ADULT = 18
PAGE = 50
MAX_TEXT = 4000
MAX_NAME = 40
PENDING_MESSAGES = 3          # what a request may carry before it's accepted
SEND_PER_MINUTE = 30
NEW_CHATS_PER_DAY = 30
FINDS_PER_DAY = 10
NEW_IDS_PER_PHONE_PER_DAY = 3
SNAPSHOT = 50                 # messages kept with a report
IMAGE_MAX_BYTES = 10 * 1024 * 1024    # Cloudinary free plan: 10 MB pictures,
VIDEO_MAX_BYTES = 100 * 1024 * 1024   # 100 MB videos (voice uploads as video too)
IDLE_DAYS = 180               # cleanup: anonymous IDs not used for this long go
HANDLED_REPORT_DAYS = 365

REASONS = dict(PesuReport.REASONS)


def _no(message, status, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def _int(v):
    return int(v) if str(v or "").isdigit() else None


def clean_code(raw):
    """What someone typed as a Pesu ID → the stored form ("abcd-efgh " → "ABCDEFGH"), or ""."""
    code = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    return code if len(code) == 8 else ""


# --------------------------------------------------------------------------- who's asking
def _account_from_bearer(request):
    """(account, refusal): a Bearer that isn't valid any more is refused, no Bearer = signed out."""
    key = _extract_bearer(request)
    if not key:
        return None, None
    token = AppAuthToken.objects.select_related("account").filter(key=key).first()
    if not token or not token.is_valid or not token.account.is_active:
        return None, _no("Please sign in again.", 401)
    return token.account, None


def _user_from_key(request):
    code, _, secret = request.META.get("HTTP_X_PESU_KEY", "").partition(".")
    code = clean_code(code)
    if not code or not secret:
        return None
    user = PesuUser.objects.filter(code=code, account__isnull=True).first()
    if user and user.key_hash and hmac.compare_digest(user.key_hash, PesuUser.hash_key(secret)):
        return user
    return None


def adult(account):
    """The account's date of birth says 18 or over (none yet = no): its Talk ID is disabled until then — not found,
    not reachable, not usable (user, 3 Dec 2026)."""
    return bool(account and account.date_of_birth and age_on(account.date_of_birth, timezone.localdate()) >= ADULT)


def reachable(user):
    """Others may find, message or start a chat with [user]: not suspended, and an account's ID only while 18+."""
    return user is not None and not user.banned_at and (user.account_id is None or adult(user.account))


def talk_state(user, account=None):
    """Where an account stands in Talk, for the admin's Accounts pages (user, 3 Dec 2026):
    "on" = in Talk (opened it and agreed to the rules, 18+, not suspended) — others can find and message them;
    "suspended"; "no_dob" / "under_18" = opened Talk but it's switched off by their date of birth;
    "" = never opened Talk (every account has an ID, unused until then). [account] saves a query when known."""
    if user is None:
        return ""
    if user.banned_at:
        return "suspended"
    if user.adult_at is None:
        return ""
    if user.account_id is None:
        return "on"
    account = account if account is not None else user.account
    if not account.date_of_birth:
        return "no_dob"
    return "on" if adult(account) else "under_18"


def ensure_for_account(account):
    """Every account has its Talk ID (user, 3 Dec 2026): made with the account — or now, for one from before — so
    people can find it by email or phone. It's disabled until the date of birth says 18+, and its owner agrees to the
    rules the first time they open Talk (adult_at stays empty until then)."""
    if account is None:
        return None
    user = PesuUser.objects.filter(account=account).first()
    if user is not None:
        return user
    for _ in range(5):
        try:
            with transaction.atomic():
                return PesuUser.objects.create(account=account, adult_at=None)
        except Exception:  # noqa: BLE001 — a clash of codes, or another request made it a moment ago
            user = PesuUser.objects.filter(account=account).first()
            if user is not None:
                return user
    return None


def _resolve(request):
    """(user or None, account or None, refusal). Signed in with an anonymous key too → that ID joins the account.
    A linked browser (Talk on the web, talk_web.py) sends X-Talk-Web instead: it is that person's Talk, nothing more
    (request.talk_web is set; pesu_api(web=False) views refuse it)."""
    web = request.META.get("HTTP_X_TALK_WEB", "")
    if web:
        from . import talk_web
        link = talk_web.active_link(web)
        if link is None:
            return None, None, _no("This browser isn't linked to Talk any more.", 401, web_logged_out=True)
        request.talk_web = link
        talk_web.touch(link)
        return link.user, link.user.account, None
    account, refused = _account_from_bearer(request)
    if refused:
        return None, None, refused
    anon = _user_from_key(request)
    if account is None:
        return anon, None, None
    if anon is not None:
        bring_into_account(anon, account)
    user = ensure_for_account(account)
    take_up_if_agreed(user, account)
    return user, account, None


def take_up_if_agreed(user, account):
    """Agreed to the Talk rules on the sign-up page (user, 11 Dec 2026) and 18+ by date of birth: Talk opens straight
    away — no welcome page, no second agreement. Under 18 at sign-up: this happens by itself after the 18th birthday."""
    if (user is not None and user.adult_at is None and account is not None and account.talk_rules_at
            and adult(account)):
        user.adult_at = timezone.now()
        PesuUser.objects.filter(pk=user.pk, adult_at__isnull=True).update(adult_at=user.adult_at)


# The app's notification fetch (TalkNotify) asks for ?before=9000000000000000000: the phone building a notification in
# the pocket, not the person reading.
NOTICE_BEFORE = 9_000_000_000_000_000


def not_notification(request):
    """[seen] for a thread: everything except the app's notification fetch counts as the person using Talk."""
    try:
        return int(request.GET.get("before") or 0) < NOTICE_BEFORE
    except (TypeError, ValueError):
        return True


def pesu_api(need_user=True, allow_banned=False, need_agreed=True, web=True, seen=True):
    """Pesu's gate: the switch, who's asking (request.pesu, request.pesu_account), bans, last seen. Signed in, the
    account's date of birth must say 18+ (else its ID is disabled), and the rules agreed — except [need_agreed] False
    (the list: a request reaches them before they've opened Talk). [web] False: only the phone may do it (a linked
    browser — Talk on the web — is refused).

    [seen]: whether this call moves "Last seen" (True, False, or a function of the request). Calls the phone makes on
    its own in the background — the list and notification fetch when a message arrives, battery reports — don't
    (user, 12 Dec 2026: Talk said "Last seen 4 min ago" for people who hadn't opened SyncUp for an hour). While
    SyncUp is open its heartbeat keeps it fresh (account_views.device_beat → touch_seen)."""

    def deco(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not AppConfig.load().pesu_enabled:
                return _no("Talk is switched off right now.", 403, off=True)
            user, account, refused = _resolve(request)
            if refused:
                return refused
            if not web and getattr(request, "talk_web", None) is not None:
                return _no("Do this in SyncUp on your phone.", 403, phone_only=True)
            if need_user and user is None:
                return _no("Set up Talk first.", 404, setup=True)
            if user is not None and user.banned_at and not allow_banned:
                return _no("Your Talk ID was suspended for breaking the rules.", 403, banned=True)
            if need_user and account is not None and not adult(account):
                if account.date_of_birth is None:
                    return _no("Add your date of birth to use Talk.", 403, dob=True)
                return _no("Talk is only for people aged 18 or over.", 403, under_age=True)
            if need_user and need_agreed and user is not None and user.adult_at is None:
                return _no("Agree to the Talk rules first.", 404, setup=True)
            counts = seen(request) if callable(seen) else seen
            if counts and user is not None and timezone.now() - user.last_seen > timedelta(minutes=1):
                PesuUser.objects.filter(pk=user.pk).update(last_seen=timezone.now())
            request.pesu, request.pesu_account = user, account
            return view(request, *args, **kwargs)

        return wrapper

    return deco


# --------------------------------------------------------------------------- shapes
def touch_seen(device_pk, account_id):
    """SyncUp is open on this phone (its 30 s heartbeat): its Talk ID was seen now — the account's when signed in, the
    phone's own when not. At most one write a minute."""
    now = timezone.now()
    who = Q(account_id=account_id) if account_id else Q(device_id=device_pk, account__isnull=True)
    PesuUser.objects.filter(who, last_seen__lt=now - timedelta(minutes=1)).update(last_seen=now)


def me_dict(user, account=None):
    return {
        "code": user.code, "shown": user.shown_code, "name": user.name, "requests_first": user.requests_first,
        "findable": user.findable, "account": user.account_id is not None, "banned": user.banned_at is not None,
        # Made with the account but the rules not agreed yet; and whether it's switched on (18+ by date of birth).
        "agreed": user.adult_at is not None, "active": reachable(user),
        # Battery sharing (talk_battery): "on" (everyone, by default) or "off".
        "battery_share": "on" if talk_battery.sharing(user) else "off",
        # Locked chats (talk_lock): whether a Talk chat PIN is set.
        "lock_pin": bool(user.lock_pin),
        # Calls (talk_calls): switched on here at all, and who may ring me ("" everyone I chat with, "people", "off").
        "calls": bool(AppConfig.load().talk_calls_enabled and live.configured()), "calls_from": user.calls_from,
    }


def person_dict(user):
    # last_seen_ms: "Last seen …" in a chat when they aren't online (user, 3 Dec 2026); kept to the minute.
    return {"code": user.code, "shown": user.shown_code, "name": user.name, "gone": user.banned_at is not None,
            "last_seen_ms": _ms(user.last_seen) if user.last_seen else 0}


def visible_to(me):
    """The 1:1 messages [me] still has: mine, and the other person's that I haven't deleted on my side."""
    return Q(sender=me) | Q(peer_deleted_at__isnull=True)


def not_cleared(chat, me):
    """The messages after the ones [me] cleared from this chat (Clear chat)."""
    return Q(id__gt=getattr(chat, f"{chat.side(me)}_cleared"))


def message_dict(m, me, ctx=None):
    """[ctx]: talk_extras.context(...) for a page of messages (quotes and reactions in two queries); fetched for
    this one message when missing."""
    originals, reactions = ctx if ctx is not None else talk_extras.context(PesuMessage, [m], chat_id=m.chat_id)
    return {"id": m.id, "mine": m.sender_id == me.id, "text": m.text, "media": talk_extras.media_dict(m),
            "at_ms": _ms(m.created_at), "edited": m.edited_at is not None,
            "reply": talk_extras.quote_dict(m, originals, me.id, lambda u: u.name),
            "reactions": reactions.get(m.id, []),
            # Mine, deleted by the other person on their side: I see "Deleted by …" under it.
            "peer_deleted": m.sender_id == me.id and m.peer_deleted_at is not None}


def _preview(m, me):
    """A chat's last message for the list: no quote or reactions (no extra queries per chat)."""
    d = message_dict(m, me, ({}, {}))
    d["reply"] = None
    return d


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _blocked_ids(user):
    return set(PesuBlock.objects.filter(by=user).values_list("who_id", flat=True))


def chat_dict(chat, me, last=None, unread=0, blocked=None):
    peer = chat.peer(me)
    blocked = _blocked_ids(me) if blocked is None else blocked
    return {
        "id": chat.id, "state": chat.state, "i_asked": chat.a_id == me.id, "via": chat.via,
        "peer": person_dict(peer), "blocked": peer.id in blocked,
        "last": _preview(last, me) if last else None, "unread": unread, "at_ms": _ms(chat.last_at),
        "peer_read": chat.b_read if chat.a_id == me.id else chat.a_read,
        "locked": chat.a_locked if chat.a_id == me.id else chat.b_locked,
    }


# --------------------------------------------------------------------------- pushes (silent; the phone fetches)
def _tokens(user, calls=False):
    """Push tokens of this person's phones. [calls]: only the phones whose SyncUp can ring for a call."""
    qs = AppDevice.objects.filter(is_active=True).exclude(fcm_token="").exclude(fcm_token__isnull=True)
    if user.account_id:
        mine = Q(account_id=user.account_id)
        if user.device_id:
            mine |= Q(pk=user.device_id)
        qs = qs.filter(mine)
    elif user.device_id:
        qs = qs.filter(pk=user.device_id)
    else:
        return []
    if calls:
        from .app_versions import takes_calls
        return list(dict.fromkeys(t for t, version in qs.values_list("fcm_token", "app_version") if takes_calls(version)))
    return list(qs.values_list("fcm_token", flat=True).distinct())


def nudge(user, chat, what, live_too=True, extra=None):
    """Tell [user]'s phones something changed in [chat] ("message", "request", "accepted", "reacted"): at once
    through SyncUp Live to the open ones, and a silent push for the rest. Never fails a request."""
    if user.banned_at:
        return
    # A chat they locked: their phones and browsers say only "1 new message" (talk_lock).
    locked = bool(chat.a_locked if chat.a_id == user.id else chat.b_locked)
    if live_too:
        live.publish(f"pesu:{user.code}", {"kind": "pesu", "chat": chat.id, "what": what, "locked": locked}, timeout=live.FAST)
    try:
        data = {"type": "pesu", "chat": str(chat.id), "what": what}
        if locked:
            data["locked"] = "1"
        data.update({k: str(v) for k, v in (extra or {}).items()})
        fcm.send_silent(_tokens(user), data, priority="high")
    except Exception as e:  # noqa: BLE001 — Firebase not set up locally, network trouble…
        logger.info("Talk push not sent: %s", e)


# --------------------------------------------------------------------------- media (Cloudinary)
def media_folder(user):
    return f"{cloud_api.base_folder()}/pesu/{user.id}"


def _resource_type(kind):
    return {"image": "image", "file": "raw"}.get(kind, "video")


def media_fields(result, user, kind, gif=False):
    """The message's media fields from Cloudinary's upload answer, or None when it isn't a real upload into the
    sender's folder. [gif]: a GIF — a picture, or an MP4 that plays like one (loops, no sound, no buttons)."""
    r = result if isinstance(result, dict) else {}
    if kind not in ("image", "video", "audio", "file"):
        return None
    rt = _resource_type(kind)
    pid, version, url = str(r.get("public_id") or ""), r.get("version"), str(r.get("secure_url") or "")
    if (r.get("resource_type") != rt or not pid.startswith(media_folder(user) + "/")
            or not url.startswith(f"https://res.cloudinary.com/{cloud_api.cloud_name()}/{rt}/upload/")
            or not cloud_api.response_signature_ok(pid, version, r.get("signature"), cloud_api.keys()[1])):
        return None

    def num(k, cast=int):
        try:
            return cast(r.get(k)) if r.get(k) is not None else None
        except (TypeError, ValueError):
            return None

    pictured = kind in ("image", "video")
    return {"media_kind": kind, "media_url": url[:1000], "media_public_id": pid[:255],
            "media_width": num("width") if pictured else None,
            "media_height": num("height") if pictured else None,
            "media_seconds": num("duration", float) if kind in ("video", "audio") else None,
            "media_name": pid.rsplit("/", 1)[-1][:120] if kind == "file" else "",
            "media_bytes": num("bytes"), "media_gif": bool(gif) and kind in ("image", "video")}


def protected_media():
    """Uploads kept as evidence with an open report: never deleted while it's being looked at."""
    ids = set()
    for snap in PesuReport.objects.filter(status="open").values_list("snapshot", flat=True):
        for m in snap or []:
            if isinstance(m, dict) and m.get("public_id"):
                ids.add(m["public_id"])
    return ids


def delete_media(messages_qs):
    """Remove these messages' uploads from Cloudinary (best effort, like the admin chat's pictures)."""
    rows = list(messages_qs.exclude(media_public_id="").values_list("media_kind", "media_public_id"))
    if not rows or not cloud_api.configured():
        return 0
    keep = protected_media() | talk_extras.still_used({pid for _, pid in rows}, messages_qs)
    by_type = {}
    for kind, pid in rows:
        if pid not in keep:
            by_type.setdefault(_resource_type(kind), []).append(pid)
    key, secret = cloud_api.keys()
    gone = 0
    for rt, ids in by_type.items():
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            try:
                r = requests.delete(f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/resources/{rt}/upload",
                                    params=[("public_ids[]", p) for p in chunk], auth=(key, secret), timeout=(5, 20))
                r.raise_for_status()
                gone += len(chunk)
            except Exception as e:  # noqa: BLE001
                logger.warning("Couldn't delete %s Talk upload(s) from Cloudinary: %s", len(chunk), e)
    return gone


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def media(request):
    """A signed Cloudinary upload for one picture / video / voice note into the sender's own folder."""
    body = json_body(request) or {}
    kind = str(body.get("kind") or "")
    if kind not in ("image", "video", "audio", "file"):
        return _no("Choose a picture, a video, a voice note or a file.", 400)
    if not cloud_api.configured():
        return _no("Photos and videos can't be sent right now.", 503)
    folder = media_folder(request.pesu)
    # A file keeps its name at the end of its link (it's what the other person saves it as).
    from .drops import safe_name
    tail = f"/{safe_name(body.get('name'))}" if kind == "file" else ""
    params = {"public_id": f"{folder}/{secrets.token_hex(8)}{tail}", "timestamp": str(int(time.time())),
              "tags": "syncup_pesu"}
    if cloud_api.folder_mode() == "dynamic":
        params["asset_folder"] = folder
    # A GIF (user, 11 Dec 2026): sent as a video, Cloudinary keeps it as a looping MP4 — it plays the same and is
    # far smaller, so it saves space and data. The app shows it like a GIF (loops, no sound, no buttons).
    if kind == "video" and body.get("gif") is True:
        params["format"] = "mp4"
    key, secret = cloud_api.keys()
    return JsonResponse({
        "url": f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/{_resource_type(kind)}/upload",
        "params": {**params, "signature": cloud_api.sign(params, secret), "api_key": key},
        "max_bytes": IMAGE_MAX_BYTES if kind in ("image", "file") else VIDEO_MAX_BYTES,
    })


# --------------------------------------------------------------------------- the person
@csrf_exempt
@require_http_methods(["GET", "POST"])
@pesu_api(need_user=False, allow_banned=True, seen=lambda r: r.method == "POST")
def me(request):
    """GET: this phone's Pesu ID (null = not set up). POST {name?, requests_first?, findable?, battery_share?}: change
    it (battery_share: "on" / "off" — talk_battery)."""
    user = request.pesu
    if request.method == "POST":
        if user is None:
            return _no("Set up Talk first.", 404, setup=True)
        if user.banned_at:
            return _no("Your Talk ID was suspended for breaking the rules.", 403, banned=True)
        body = json_body(request) or {}
        fields = []
        if "name" in body:
            user.name = str(body.get("name") or "").strip()[:MAX_NAME]
            fields.append("name")
        for f in ("requests_first", "findable"):
            if f in body:
                setattr(user, f, bool(body.get(f)))
                fields.append(f)
        if body.get("calls_from") in ("", "people", "off"):
            user.calls_from = body["calls_from"]
            fields.append("calls_from")
        if fields:
            user.save(update_fields=fields)
        if "battery_share" in body:
            v = body.get("battery_share")
            talk_battery.set_share(user, v is True or str(v).lower() in ("on", "true", "1"))
    return JsonResponse({"me": me_dict(user) if user else None, "can_find": request.pesu_account is not None})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(need_user=False, allow_banned=True, web=False)
def start(request):
    """Make this phone's Pesu ID: {terms: true, date_of_birth?, name?, device_id, device_secret}. 18+ only (the
    account's date of birth when signed in; else the one sent, which isn't kept). Signed in → the account's ID
    (made once, then the same everywhere); signed out → a new anonymous ID and its secret key (shown once)."""
    body = json_body(request) or {}
    # 18+ from the date of birth (user, 2 Dec 2026): the account's when signed in (saved there by the app first),
    # else the one the phone sends — kept on the phone only, never stored here.
    account = request.pesu_account
    born = account.date_of_birth if account is not None else None
    if born is None:
        try:
            born = date.fromisoformat(str(body.get("date_of_birth") or ""))
        except ValueError:
            return _no("Add your date of birth first.", 400, dob=True)
        if born > timezone.localdate():
            return _no("Add your date of birth first.", 400, dob=True)
        if account is not None:  # signed in without one yet: it's the account's from now on
            AppAccount.objects.filter(pk=account.pk, date_of_birth__isnull=True).update(date_of_birth=born)
    if age_on(born, timezone.localdate()) < ADULT:
        return _no("Talk is only for people aged 18 or over.", 403, under_age=True)
    if body.get("terms") is not True:
        return _no("Please agree to the Talk rules.", 400)
    device = None
    device_id, device_secret = str(body.get("device_id") or ""), str(body.get("device_secret") or "")
    if device_id:
        d = AppDevice.objects.filter(device_id=device_id).only("id", "device_secret").first()
        if d and d.device_secret and hmac.compare_digest(d.device_secret, device_secret):
            device = d
    if device is not None and PesuUser.objects.filter(device=device, banned_at__isnull=False).exists():
        return _no("Talk isn't available on this phone.", 403, banned=True)
    name = str(body.get("name") or "").strip()[:MAX_NAME]
    if account is not None:
        user = request.pesu
        if user is None:
            user = _create(account=account, device=device, name=name)
        elif user.adult_at is None:  # the ID made with the account: taken up now (18+, rules agreed)
            user.adult_at = timezone.now()
            fields = ["adult_at"]
            if name and not user.name:
                user.name = name
                fields.append("name")
            user.save(update_fields=fields)
        if user.banned_at:
            return _no("Your Talk ID was suspended for breaking the rules.", 403, banned=True)
        return JsonResponse({"me": me_dict(user), "key": None})
    if device is None:
        return _no("Please update SyncUp, then try again.", 400)
    if request.pesu is not None and not request.pesu.banned_at:  # this phone already has one
        return JsonResponse({"me": me_dict(request.pesu), "key": None})
    if PesuUser.objects.filter(device=device, created_at__gte=timezone.now() - timedelta(days=1)).count() \
            >= NEW_IDS_PER_PHONE_PER_DAY:
        return _no("Too many new IDs from this phone today. Please try again tomorrow.", 429)
    secret = secrets.token_urlsafe(24)
    user = _create(account=None, device=device, name=name, secret=secret)
    return JsonResponse({"me": me_dict(user), "key": f"{user.code}.{secret}"})


def _create(account, device, name, secret=None):
    for _ in range(5):  # a clash of random IDs is very unlikely; try again if it happens
        try:
            with transaction.atomic():
                return PesuUser.objects.create(
                    account=account, device=device, name=name, adult_at=timezone.now(),
                    key_hash=PesuUser.hash_key(secret) if secret else "",
                )
        except Exception:  # noqa: BLE001 — IntegrityError on code (or a second phone making the account's ID)
            if account is not None:
                existing = PesuUser.objects.filter(account=account).first()
                if existing:
                    return existing
    raise RuntimeError("Couldn't make a Talk ID")


def bring_into_account(anon, account):
    """A signed-out phone's ID meets its account (the phone signed in). The account has no ID yet → this one
    becomes it. It has one → this ID's chats, blocks and reports move to it and this ID goes."""
    with transaction.atomic():
        anon = PesuUser.objects.select_for_update().filter(pk=anon.pk, account__isnull=True).first()
        if anon is None:
            return
        target = PesuUser.objects.filter(account=account).first()
        if target is not None and target.adult_at is None and not PesuChat.objects.filter(Q(a=target) | Q(b=target)).exists():
            target.delete()  # made with the account but never used: the phone's ID (with its chats) is kept instead
            target = None
        if target is None:
            anon.account, anon.key_hash = account, ""
            anon.save(update_fields=["account", "key_hash"])
            return
        if anon.banned_at and not target.banned_at:
            target.banned_at, target.ban_reason = anon.banned_at, anon.ban_reason
            target.save(update_fields=["banned_at", "ban_reason"])
        for chat in PesuChat.objects.filter(Q(a=anon) | Q(b=anon)):
            peer = chat.b if chat.a_id == anon.id else chat.a
            if peer.id == target.id:  # they talked to each other: nothing to keep
                chat.delete()
                continue
            same = _chat_between(target, peer)
            if same is None:
                if chat.a_id == anon.id:
                    chat.a = target
                else:
                    chat.b = target
                chat.save(update_fields=["a", "b"])
            else:
                PesuMessage.objects.filter(chat=chat).update(chat=same)
                if chat.last_at > same.last_at:
                    same.last_at = chat.last_at
                    same.save(update_fields=["last_at"])
                chat.delete()
        PesuMessage.objects.filter(sender=anon).update(sender=target)
        for b in PesuBlock.objects.filter(by=anon):
            PesuBlock.objects.get_or_create(by=target, who_id=b.who_id)
        for b in PesuBlock.objects.filter(who=anon):
            if b.by_id != target.id:
                PesuBlock.objects.get_or_create(by_id=b.by_id, who=target)
        PesuReport.objects.filter(by=anon).update(by=target)
        PesuReport.objects.filter(who=anon).update(who=target)
        anon.delete()


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True, web=False)
def delete_me(request):
    """Delete this Pesu ID with every chat it is in and their photos, videos and voice notes. Reports keep their
    snapshot (evidence); a ban stays with the phone."""
    delete_user(request.pesu)
    return JsonResponse({"ok": True})


def delete_user(user):
    chats = PesuChat.objects.filter(Q(a=user) | Q(b=user))
    delete_media(PesuMessage.objects.filter(chat__in=chats))
    from .models import PesuGroupMessage  # their messages in People groups' chats go too
    delete_media(PesuGroupMessage.objects.filter(sender=user))
    PesuGroupMessage.objects.filter(sender=user).delete()
    if user.banned_at:  # keep the row (and its phone) banned, without any of its chats
        chats.delete()
        PesuBlock.objects.filter(Q(by=user) | Q(who=user)).delete()
        PesuUser.objects.filter(pk=user.pk).update(account=None, key_hash="", name="")
        return
    user.delete()


def forget_account(account):
    """The account is being deleted: its Pesu ID and uploads go with it."""
    user = PesuUser.objects.filter(account=account).first()
    if user is not None:
        delete_user(user)


# --------------------------------------------------------------------------- chats
def _chat_between(x, y):
    return PesuChat.objects.filter(Q(a=x, b=y) | Q(a=y, b=x)).first()


def _my_chat(request, chat_id):
    me_ = request.pesu
    chat = PesuChat.objects.select_related("a", "b").filter(Q(a=me_) | Q(b=me_), pk=chat_id).first()
    if chat is None:
        raise Http404
    return chat


@require_http_methods(["GET"])
@pesu_api(need_agreed=False, seen=False)
def chats(request):
    """{chats: my chats (with my requests still waiting), requests: requests waiting for me, me}."""
    me_ = request.pesu
    blocked = _blocked_ids(me_)
    qs = (PesuChat.objects.select_related("a", "b")
          .filter(Q(a=me_, a_hidden=False) | Q(b=me_, b_hidden=False, state__in=("open", "request")))
          .annotate(
              # The newest one I still have (not one of theirs I deleted on my side).
              last_id=Max("messages__id", filter=(Q(messages__sender=me_) | Q(messages__peer_deleted_at__isnull=True))
                          & ((Q(a=me_) & Q(messages__id__gt=F("a_cleared"))) | (Q(b=me_) & Q(messages__id__gt=F("b_cleared"))))),
              any_id=Max("messages__id"),
              ua=Count("messages", filter=Q(messages__id__gt=F("a_read")) & ~Q(messages__sender=F("a"))),
              ub=Count("messages", filter=Q(messages__id__gt=F("b_read")) & ~Q(messages__sender=F("b"))),
          ).order_by("-last_at")[:300])
    rows = list(qs)
    lasts = {m.id: m for m in PesuMessage.objects.filter(id__in=[c.last_id for c in rows if c.last_id])}
    reacted = _reacted_lines(me_, rows, lasts)
    out, waiting = [], []
    for c in rows:
        # Opened by the other person without a message yet (New chat goes straight to the chat; user, 12 Dec 2026):
        # nothing to show me until their first message comes.
        if c.b_id == me_.id and not c.any_id:
            continue
        unread = c.ua if c.a_id == me_.id else c.ub
        d = chat_dict(c, me_, lasts.get(c.last_id), unread, blocked)
        d["reacted"] = reacted.get(c.id)
        if c.state == "request" and c.b_id == me_.id:
            if c.a_id not in blocked:
                waiting.append(d)
        else:
            out.append(d)
    group_unread = 0
    if request.pesu_account is not None and me_.adult_at is not None and reachable(me_):
        from . import talk_groups  # Talk → Groups: counted on the Talk tile too
        group_unread = talk_groups.unread_total(request.pesu_account, me_)
    return JsonResponse({"chats": out, "requests": waiting, "me": me_dict(me_),
                         "can_find": request.pesu_account is not None, "group_unread": group_unread})


def _reacted_lines(me_, rows, lasts):
    """{chat id: {"code", "emoji", "text", "at_ms"}} — the other person reacted to one of my messages after the chat's
    last message: the list shows "Kavi reacted ❤️ to …" for a while (no unread count, the chat doesn't move up)."""
    ids = [c.id for c in rows]
    if not ids:
        return {}
    out = {}
    qs = (PesuReaction.objects.filter(message__chat_id__in=ids, message__sender=me_).exclude(user=me_)
          .select_related("user", "message").order_by("-created_at")[:300])
    for r in qs:
        cid = r.message.chat_id
        if cid in out:
            continue
        chat = next((c for c in rows if c.id == cid), None)
        last = lasts.get(getattr(chat, "last_id", None))
        if last is not None and last.created_at > r.created_at:
            continue
        out[cid] = {"code": r.user.code, "emoji": r.emoji, "at_ms": _ms(r.created_at),
                    "text": (r.message.text or "")[:80], "kind": r.message.media_kind}
    return out


def _new_chat(me_, peer, via, force_request=False):
    """The chat with [peer], made if needed (a request when they want one). (chat, refusal)."""
    if peer.id == me_.id:
        return None, _no("That's your own ID.", 400)
    if PesuBlock.objects.filter(by=me_, who=peer).exists():
        return None, _no("You blocked this person. Unblock them first.", 400)
    chat = _chat_between(me_, peer)
    if chat is not None:
        side = chat.side(me_)
        if chat.state == "request" and side == "b":  # they asked me: reaching out to them says yes
            chat.state, chat.b_wrote = "open", True
        setattr(chat, f"{side}_hidden", False)
        chat.save(update_fields=["state", "a_hidden", "b_hidden", "b_wrote"])
        return chat, None
    if PesuChat.objects.filter(a=me_, created_at__gte=timezone.now() - timedelta(days=1)).count() >= NEW_CHATS_PER_DAY:
        return None, _no("You've started a lot of chats today. Please try again tomorrow.", 429)
    state = "request" if (force_request or peer.requests_first) else "open"
    return PesuChat.objects.create(a=me_, b=peer, state=state, via=via), None


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def start_chat(request):
    """{to: a Pesu ID, text?} → the chat (a request when they want new people to ask first)."""
    me_ = request.pesu
    body = json_body(request) or {}
    code = clean_code(body.get("to"))
    peer = PesuUser.objects.filter(code=code, banned_at__isnull=True).select_related("account").first() if code else None
    if not reachable(peer) or PesuBlock.objects.filter(by=peer, who=me_).exists():
        return _no("No one has that Talk ID.", 404)
    chat, refused = _new_chat(me_, peer, "id")
    if refused:
        return refused
    if body.get("text") or body.get("media"):
        _, refused = _post(me_, chat, body)
        if refused:
            return refused
    # No words yet: nobody is told — the chat just opens for me, and my first message tells them.
    chat.refresh_from_db()
    return JsonResponse({"chat": chat_dict(chat, me_)})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def find(request):
    """Signed in: {q: email or phone, text?} → a request to that person, if they can be found."""
    me_ = request.pesu
    if request.pesu_account is None:
        return _no("Sign in to find people by email or phone.", 403)
    tries_key = f"pesu-find:{me_.id}:{timezone.now():%Y%m%d}"
    tries = cache.get(tries_key, 0)
    if tries >= FINDS_PER_DAY:
        return _no("You've looked for a lot of people today. Please try again tomorrow.", 429)
    cache.set(tries_key, tries + 1, 60 * 60 * 24)
    body = json_body(request) or {}
    q = str(body.get("q") or "").strip()
    account = None
    if "@" in q:
        email, _ = normalize_email(q)
        account = AppAccount.objects.filter(email__iexact=email, is_active=True).first() if email else None
    else:
        phone, _ = normalize_phone(q)
        account = AppAccount.objects.filter(phone=phone, is_active=True).first() if phone else None
    peer = ensure_for_account(account) if account is not None and adult(account) else None
    if peer is None or not peer.findable or not reachable(peer) or PesuBlock.objects.filter(by=peer, who=me_).exists():
        return _no("No one with that email or phone number can be found on Talk.", 404)
    chat, refused = _new_chat(me_, peer, "find", force_request=True)
    if refused:
        return refused
    if body.get("text"):
        _, refused = _post(me_, chat, {"text": body.get("text")})
        if refused:
            return refused
    chat.refresh_from_db()
    return JsonResponse({"chat": chat_dict(chat, me_)})


@require_http_methods(["GET"])
@pesu_api(seen=not_notification)
def chat_thread(request, chat_id):
    """A chat's messages, newest page (?before=<id> older, ?after=<id> newer). Reading marks them read — except a
    request I haven't answered (the sender isn't told it was seen)."""
    me_ = request.pesu
    chat = _my_chat(request, chat_id)
    qs = PesuMessage.objects.filter(chat=chat).filter(visible_to(me_)).filter(not_cleared(chat, me_))
    after, before = _int(request.GET.get("after")), _int(request.GET.get("before"))
    from_id = _int(request.GET.get("from_id"))
    limit = min(_int(request.GET.get("limit")) or PAGE, 100)
    if from_id is not None:
        # Jump to a message (a quote tapped, a search result): everything from a little before it to the newest.
        rows, more = from_page(qs, from_id)
    elif after is not None:
        rows, more = list(qs.filter(id__gt=after).order_by("id")[:500]), False
    else:
        if before is not None:
            qs = qs.filter(id__lt=before)
        chunk = list(qs.order_by("-id")[:limit + 1])
        rows, more = list(reversed(chunk[:limit])), len(chunk) > limit
    side = chat.side(me_)
    answering = chat.state == "request" and side == "b"
    if before is None and not answering:
        # Looking at the newest: everything in it is read (a poll with nothing new still counts — e.g. right
        # after accepting a request that was already on screen).
        top = rows[-1].id if rows and after is None else (PesuMessage.objects.filter(chat=chat).aggregate(m=Max("id"))["m"] or 0)
        if top > getattr(chat, f"{side}_read"):
            PesuChat.objects.filter(pk=chat.pk).update(**{f"{side}_read": top})
            setattr(chat, f"{side}_read", top)
            # Their ✓✓ turns at once (SyncUp Live; a request I haven't answered isn't reported — see above).
            peer = chat.peer(me_)
            if not peer.banned_at:
                live.publish(f"pesu:{peer.code}", {"kind": "pesu", "chat": chat.id, "what": "seen", "upto": top},
                             timeout=live.FAST)
    ctx = talk_extras.context(PesuMessage, rows, chat=chat)
    out = chat_dict(chat, me_)
    # Their battery (talk_battery: shown in the chat's header and their info page) — and, opening the chat, a fresh
    # one asked of their phone when it's getting old.
    peer = chat.peer(me_)
    out["peer_battery"] = talk_battery.for_view(me_, peer)
    if before is None and after is None and from_id is None:
        talk_battery.chat_opened(me_, peer)
        from . import talk_calls
        out["call"] = talk_calls.for_thread(chat, me_)  # the call buttons: {ok, why, direct}
    return JsonResponse({"chat": out, "messages": [message_dict(m, me_, ctx) for m in rows], "has_more": more})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(web=False, seen=False)
def battery(request):
    """POST {level, charging}: this phone's battery now — kept only while battery sharing is on (talk_battery)."""
    answer, status = talk_battery.report(request.pesu, json_body(request) or {})
    return JsonResponse(answer, status=status)


FROM_BEFORE = 20       # a jump shows this many older messages above the one it goes to
FROM_MAX = 1500


def from_page(qs, from_id):
    """(rows, has_more): from [FROM_BEFORE] messages before [from_id] up to the newest (at most [FROM_MAX])."""
    before = list(qs.filter(id__lt=from_id).order_by("-id").values_list("id", flat=True)[:FROM_BEFORE + 1])
    start = before[min(len(before), FROM_BEFORE) - 1] if before else from_id
    more = len(before) > FROM_BEFORE
    rows = list(qs.filter(id__gte=start).order_by("id")[:FROM_MAX])
    return rows, more


def _post(me_, chat, body, copied=None):
    """Store a message from [me_] in [chat] and tell the other side. (message, refusal). [copied]: a forwarded
    message's words and upload (talk_extras.copy_fields) — sent as an ordinary new message."""
    if copied is not None:
        copied = dict(copied)
        text, fields, reply_id = copied.pop("text", ""), (copied if copied.get("media_url") else None), None
    else:
        text = str(body.get("text") or "").strip()[:MAX_TEXT]
        fields = None
        if body.get("media") is not None:
            m = body.get("media") if isinstance(body.get("media"), dict) else {}
            fields = media_fields(m.get("result"), me_, str(m.get("kind") or ""), gif=m.get("gif") is True)
            if fields is None:
                return None, _no("That didn't upload properly. Please try again.", 400)
        reply_id = _int(body.get("reply_to"))
        if reply_id is not None and not PesuMessage.objects.filter(chat=chat, id=reply_id).exists():
            reply_id = None  # the original went meanwhile: send it as a plain message
    if not text and not fields:
        return None, _no("Type a message.", 400)
    peer, side = chat.peer(me_), chat.side(me_)
    if chat.state == "declined":
        return None, _no("They didn't accept your request.", 403)
    if chat.state == "request":
        if side == "b":
            chat.state = "open"  # answering a request says yes
        elif PesuMessage.objects.filter(chat=chat).count() >= PENDING_MESSAGES:
            return None, _no("You can send more once they accept your request.", 403)
    if peer.banned_at:
        return None, _no("This person can't get messages any more.", 403)
    if not reachable(peer):
        return None, _no("This person can't get messages right now.", 403)
    if PesuBlock.objects.filter(by=me_, who=peer).exists():
        return None, _no("Unblock them to send a message.", 400)
    if PesuBlock.objects.filter(by=peer, who=me_).exists():
        return None, _no("You can't send messages to this person.", 403)
    if PesuMessage.objects.filter(sender=me_, created_at__gte=timezone.now() - timedelta(minutes=1)).count() \
            >= SEND_PER_MINUTE:
        return None, _no("Slow down a little, then try again.", 429)
    msg = PesuMessage.objects.create(chat=chat, sender=me_, text=text, reply_id=reply_id, **(fields or {}))
    setattr(chat, f"{side}_read", msg.id)
    chat.a_hidden = chat.b_hidden = False
    chat.last_at = msg.created_at
    chat.b_wrote = chat.b_wrote or side == "b"
    chat.save(update_fields=["state", f"{side}_read", "a_hidden", "b_hidden", "last_at", "b_wrote"])
    what = "request" if chat.state == "request" else "message"
    # SyncUp Live (user, 3 Dec 2026: chats quick and real): the message itself to their open phones — it shows at
    # once, no fetch — and to my own other phones; then a silent push for phones that aren't open.
    live.publish_many([
        (None if peer.banned_at else f"pesu:{peer.code}", {"kind": "pesu", "chat": chat.id, "what": what,
                                                          "msg": message_dict(msg, peer),
                                                          "locked": chat.a_locked if chat.a_id == peer.id else chat.b_locked}),
        (f"pesu:{me_.code}", {"kind": "pesu", "chat": chat.id, "what": "sent", "msg": message_dict(msg, me_)}),
    ])
    nudge(peer, chat, what, live_too=False)
    return msg, None


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def send(request, chat_id):
    """{text?, media?: {kind, result: Cloudinary's upload answer}}."""
    chat = _my_chat(request, chat_id)
    msg, refused = _post(request.pesu, chat, json_body(request) or {})
    if refused:
        return refused
    return JsonResponse({"message": message_dict(msg, request.pesu), "chat": chat_dict(chat, request.pesu)})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def message_change(request, chat_id, message_id, action):
    """My own message: POST .../messages/<id>/edit {text} — or /delete: gone for both of us, for good, with its
    photo, video or voice note (user, 3 Dec 2026). Both sides see it at once (SyncUp Live).
    The other person's message: /delete takes it off my side only, and they see "Deleted by …" (user, 11 Dec 2026)."""
    if action not in ("edit", "delete", "react"):
        raise Http404
    me_ = request.pesu
    chat = _my_chat(request, chat_id)
    if action == "react":
        return _react(me_, chat, message_id, json_body(request) or {})
    peer = chat.peer(me_)
    if action == "delete":
        theirs = PesuMessage.objects.filter(chat=chat, id=message_id, sender=peer, peer_deleted_at__isnull=True).first()
        if theirs is not None:
            PesuMessage.objects.filter(pk=theirs.pk).update(peer_deleted_at=timezone.now())
            live.publish_many([
                (None if peer.banned_at else f"pesu:{peer.code}", {"kind": "pesu", "chat": chat.id, "what": "peer_deleted", "id": message_id}),
                (f"pesu:{me_.code}", {"kind": "pesu", "chat": chat.id, "what": "deleted", "id": message_id}),
            ])
            return JsonResponse({"deleted": message_id, "mine": False})
    msg = PesuMessage.objects.filter(chat=chat, id=message_id, sender=me_).first()
    if msg is None:
        return _no("You can only change your own messages.", 404)
    if action == "delete":
        qs = PesuMessage.objects.filter(pk=msg.pk)
        delete_media(qs)
        qs.delete()
        talk_extras.mark_reply_gone(PesuMessage, message_id, chat=chat)
        data = {"kind": "pesu", "chat": chat.id, "what": "deleted", "id": message_id}
        live.publish_many([(None if peer.banned_at else f"pesu:{peer.code}", data), (f"pesu:{me_.code}", data)])
        return JsonResponse({"deleted": message_id})
    text = str((json_body(request) or {}).get("text") or "").strip()[:MAX_TEXT]
    if not text and not msg.media_url:
        return _no("Type a message.", 400)
    if text != msg.text:
        msg.text = text
        msg.edited_at = timezone.now()
        msg.save(update_fields=["text", "edited_at"])
        live.publish_many([
            (None if peer.banned_at else f"pesu:{peer.code}",
             {"kind": "pesu", "chat": chat.id, "what": "edited", "msg": message_dict(msg, peer)}),
            (f"pesu:{me_.code}", {"kind": "pesu", "chat": chat.id, "what": "edited", "msg": message_dict(msg, me_)}),
        ])
    return JsonResponse({"message": message_dict(msg, me_)})


def _react(me_, chat, message_id, body):
    """{emoji}: my reaction to a message in [chat] — the same emoji again (or none) takes it away, another replaces it.
    Both sides see it at once; the message's writer gets a quiet notification (user, 11 Dec 2026)."""
    msg = PesuMessage.objects.filter(chat=chat, id=message_id).select_related("sender").first()
    if msg is None:
        return _no("That message isn't there any more.", 404)
    peer = chat.peer(me_)
    if chat.state == "declined":
        return _no("They didn't accept your request.", 403)
    if PesuBlock.objects.filter(Q(by=me_, who=peer) | Q(by=peer, who=me_)).exists():
        return _no("You can't react in this chat.", 403)
    raw = body.get("emoji")
    emoji = talk_extras.clean_emoji(raw) if raw else None
    if raw and emoji is None:
        return _no("Pick an emoji.", 400)
    current = PesuReaction.objects.filter(message=msg, user=me_).first()
    added = False
    if emoji is None or (current is not None and current.emoji == emoji):
        if current is not None:
            current.delete()
    elif current is not None:
        current.emoji, current.created_at = emoji, timezone.now()
        current.save(update_fields=["emoji", "created_at"])
        added = True
    else:
        PesuReaction.objects.create(message=msg, user=me_, emoji=emoji)
        added = True
    reactions = talk_extras.reactions_for(PesuMessage, [msg.id]).get(msg.id, [])
    data = {"kind": "pesu", "chat": chat.id, "what": "reacted", "id": msg.id, "reactions": reactions}
    live.publish_many([(None if peer.banned_at else f"pesu:{peer.code}", data), (f"pesu:{me_.code}", data)])
    if added and msg.sender_id == peer.id:
        nudge(peer, chat, "reacted", live_too=False, extra={"id": msg.id, "emoji": emoji})
    return JsonResponse({"id": msg.id, "reactions": reactions})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def accept(request, chat_id):
    chat = _my_chat(request, chat_id)
    if chat.state != "request" or chat.b_id != request.pesu.id:
        return _no("There's no request to accept.", 400)
    chat.state, chat.b_wrote = "open", True
    chat.save(update_fields=["state", "b_wrote"])
    nudge(chat.a, chat, "accepted")
    return JsonResponse({"chat": chat_dict(chat, request.pesu)})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api()
def decline(request, chat_id):
    chat = _my_chat(request, chat_id)
    if chat.state != "request" or chat.b_id != request.pesu.id:
        return _no("There's no request to decline.", 400)
    chat.state, chat.b_hidden = "declined", True
    chat.save(update_fields=["state", "b_hidden"])
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True)
def hide(request, chat_id):
    """Delete a chat from my list. Once both sides have deleted it, it's gone with its uploads (unless reported)."""
    chat = _my_chat(request, chat_id)
    side = chat.side(request.pesu)
    setattr(chat, f"{side}_hidden", True)
    chat.save(update_fields=[f"{side}_hidden"])
    if chat.a_hidden and chat.b_hidden and not PesuReport.objects.filter(chat=chat, status="open").exists():
        delete_media(PesuMessage.objects.filter(chat=chat))
        chat.delete()
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True)
def clear(request, chat_id):
    """Clear chat: every message so far goes from my side (the chat stays in my list, empty); the other person keeps
    theirs until they clear or delete it too. The messages both sides cleared go for good, with their uploads (unless
    the chat is reported)."""
    chat = _my_chat(request, chat_id)
    side = chat.side(request.pesu)
    top = PesuMessage.objects.filter(chat=chat).aggregate(m=Max("id"))["m"] or 0
    fields = {f"{side}_cleared": top}
    if top > getattr(chat, f"{side}_read"):
        fields[f"{side}_read"] = top  # nothing left to read
    PesuChat.objects.filter(pk=chat.pk).update(**fields)
    for k, v in fields.items():
        setattr(chat, k, v)
    both = min(chat.a_cleared, chat.b_cleared)
    if both and not PesuReport.objects.filter(chat=chat, status="open").exists():
        gone = PesuMessage.objects.filter(chat=chat, id__lte=both)
        delete_media(gone)
        gone.delete()
    return JsonResponse({"ok": True, "chat": chat_dict(chat, request.pesu)})


def snapshot(chat, limit=SNAPSHOT):
    rows = list(PesuMessage.objects.filter(chat=chat).select_related("sender").order_by("-id")[:limit])
    reactions = talk_extras.reactions_for(PesuMessage, [m.id for m in rows])
    return [{"id": m.id, "from": m.sender.code, "text": m.text, "kind": m.media_kind, "url": m.media_url,
             "public_id": m.media_public_id, "at": m.created_at.isoformat(), "reply_to": m.reply_id,
             "gif": m.media_gif, "reactions": reactions.get(m.id, [])} for m in reversed(rows)]


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True)
def report(request, chat_id):
    """{reason, note?, block?} — the admin gets this chat (and only this chat) to read."""
    me_ = request.pesu
    chat = _my_chat(request, chat_id)
    body = json_body(request) or {}
    reason = str(body.get("reason") or "other")
    if reason not in REASONS:
        reason = "other"
    peer = chat.peer(me_)
    if not PesuReport.objects.filter(chat=chat, by=me_, status="open").exists():
        rep = PesuReport.objects.create(chat=chat, by=me_, who=peer, by_code=me_.code, who_code=peer.code,
                                        reason=reason, note=str(body.get("note") or "").strip()[:1000],
                                        snapshot=snapshot(chat))
        from . import live  # an alert on the admin portal, at once (when the relay is set up)
        live.publish("admin", {"kind": "report", "id": rep.id, "reason": rep.get_reason_display()})
    if body.get("block"):
        PesuBlock.objects.get_or_create(by=me_, who=peer)
    return JsonResponse({"ok": True})


# --------------------------------------------------------------------------- blocks
def _code_user(body):
    code = clean_code((body or {}).get("code"))
    return PesuUser.objects.filter(code=code).first() if code else None


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True)
def block(request):
    who = _code_user(json_body(request))
    if who is None or who.id == request.pesu.id:
        return _no("No one has that Talk ID.", 404)
    PesuBlock.objects.get_or_create(by=request.pesu, who=who)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(allow_banned=True)
def unblock(request):
    who = _code_user(json_body(request))
    if who is not None:
        PesuBlock.objects.filter(by=request.pesu, who=who).delete()
    return JsonResponse({"ok": True})


@require_http_methods(["GET"])
@pesu_api(allow_banned=True)
def blocked(request):
    rows = PesuBlock.objects.filter(by=request.pesu).select_related("who").order_by("-created_at")
    return JsonResponse({"blocked": [person_dict(b.who) for b in rows]})


# --------------------------------------------------------------------------- tidying (cleanup.py)
def message_days():
    """How long Talk keeps messages: the admin's "Chat messages" days (Settings → Data retention; 0 = keep forever),
    the same as the chat with admin (user, 3 Dec 2026)."""
    return AppConfig.load().cleanup_chat_days or 0


def unread_days():
    """How long a message the other person hasn't read is kept (Settings → Data retention → Unread chat messages;
    0 = until it's read; user, 1 Jan 2027)."""
    return AppConfig.load().cleanup_unread_chat_days or 0


def cleanup(now=None):
    now = now or timezone.now()
    stats = {}
    days, unread_for = message_days(), unread_days()
    if days or unread_for:
        # Like the chat with admin: a message the other person hasn't read yet has its own days (0 = kept, however old).
        unread = (Q(sender_id=F("chat__a_id"), id__gt=F("chat__b_read"))
                  | Q(sender_id=F("chat__b_id"), id__gt=F("chat__a_read")))
        from .cleanup import old_messages
        # A request nobody has answered keeps its unread message: without it, it would vanish from their requests.
        rows = PesuMessage.objects.exclude(unread & Q(chat__state="request"))
        old = old_messages(rows, unread, now, days, unread_for)
        stats["pesu_uploads"] = delete_media(old)
        stats["pesu_messages"] = old.delete()[0]
        from . import talk_groups  # People groups' chats keep the same days
        stats["pesu_group_uploads"], stats["pesu_group_messages"] = talk_groups.cleanup(now, days)
    from . import talk_calls
    stats.update(talk_calls.cleanup(now))
    idle = PesuUser.objects.filter(account__isnull=True, banned_at__isnull=True,
                                   last_seen__lt=now - timedelta(days=IDLE_DAYS))
    n = 0
    for user in idle[:500]:
        delete_user(user)
        n += 1
    stats["pesu_idle_ids"] = n
    stats["pesu_reports"] = PesuReport.objects.exclude(status="open").filter(
        handled_at__lt=now - timedelta(days=HANDLED_REPORT_DAYS)).delete()[0]
    return stats


# --------------------------------------------------------------------------- public pages
def _page_context():
    from .views import PRIVACY_FALLBACK_COMPANY, PRIVACY_FALLBACK_EMAIL
    cfg = AppConfig.load()
    return {
        "company_name": cfg.privacy_company_name or PRIVACY_FALLBACK_COMPANY,
        "contact_email": cfg.privacy_contact_email or cfg.support_email or PRIVACY_FALLBACK_EMAIL,
        "message_days": message_days(), "unread_days": unread_days(), "idle_days": IDLE_DAYS,
    }


def terms(request):
    """Pesu's rules — the app links here before an ID is made."""
    return render(request, "mobileapi/pesu_page.html", {**_page_context(), "page": "terms"})


def child_safety(request):
    """SyncUp's child sexual abuse and exploitation (CSAE) standards — the URL Play asks for."""
    return render(request, "mobileapi/pesu_page.html", {**_page_context(), "page": "child"})


# --------------------------------------------------------------------------- Talk on the web: the phone's side
# (talk_web.py) Talk → Linked devices: link a browser by its code (scanned or typed) and Approve; the list, Log out,
# and how long a browser stays linked. Only the phone — never a linked browser — can do these.
def _web_answer(pair):
    answer, status = pair
    return JsonResponse(answer, status=status)


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(web=False)
def web_find(request):
    from . import talk_web
    return _web_answer(talk_web.find(request.pesu, json_body(request) or {}))


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(web=False)
def web_answer(request, link_id):
    from . import talk_web
    return _web_answer(talk_web.answer(request.pesu, link_id, json_body(request) or {}))


@require_http_methods(["GET"])
@pesu_api(web=False)
def web_links(request):
    from . import talk_web
    return _web_answer(talk_web.links(request.pesu))


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(web=False)
def web_logout(request, link_id=None):
    from . import talk_web
    return _web_answer(talk_web.log_out(request.pesu, link_id))


@csrf_exempt
@require_http_methods(["POST"])
@pesu_api(web=False)
def web_settings(request):
    from . import talk_web
    return _web_answer(talk_web.settings_(request.pesu, json_body(request) or {}))
