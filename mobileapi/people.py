"""People (user, 3 Dec 2026; mockup AG-PROJ04 docs/mockup/syncup-people.html) — the app's Settings → People.

  * Connections: one person to one person. [a] uses [b]'s code (SYNC-…, a QR or a link) or taps "Connect" on a group
    member; [b] accepts. Each side's label ("Husband") is private to them.
  * Groups (Family, Friends, Trip): an Owner and Members only, up to PEOPLE_MAX_MEMBERS people, up to
    PEOPLE_MAX_GROUPS groups each, an icon and a colour. Only the Owner invites (the group's code, or their
    connections) or removes; an Owner who leaves hands over first or deletes the group. Everything is a HARD delete.
  * Sharing: a Calendar / To-do list or a Shopping list shared with groups and / or connections moves into a SHARED
    SPACE (models.SharedSpace): one copy, synced through browser/sync like the owner's own items (see
    [space_sync] / [route_own_changes]). Roles: busy (calendars: the times only), view, edit; one member's own role
    inside a group's share; "Ask to see". When the last share goes, the items move back to the owner.
  * Assigning: a to-do or reminder given to a connection or anyone in a group you're in. Auto-accept is on by
    default (each person's switch, with "Ask me first" per person); accepted, it is a to-do in their own To-do
    ("as-<id>") and its In progress / Done come back to the giver.
  * Split ledgers: one per group and one between two connections, in paise (₹ only).

Everything here needs sign-in. Changes reach the people they touch at once over SyncUp Live ({"kind": "people"} /
{"kind": "sync"} in acct:<id>) and by a silent push ({"type": "people"|"sync"}); the phone fetches people/state and
shows its own notification (no names or titles go through Firebase).
"""
import logging
from collections import defaultdict
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm, live
from .auth import app_token_required, json_body
from .models import (PEOPLE_MAX_GROUPS, PEOPLE_MAX_MEMBERS, AppAccount, AppConfig, AppDevice, LedgerEntry,
                     PeopleAsk, PeopleAssignment, PeopleConnection, PeopleGroup, PeopleInvite, PeopleMember,
                     PeopleProfile, PesuGroupMessage, PesuUser, SharedSpace, SpaceItem, SpaceShare, SyncItem, age_on)

logger = logging.getLogger(__name__)

ICONS = {"home", "ball", "plane", "brief", "heart", "star", "people", "school", "music", "food"}
COLOURS = {"orange", "rose", "violet", "blue", "sky", "green", "slate", "amber", "pink", "indigo"}
ROLE_RANK = {"none": 0, "busy": 1, "dates": 1, "view": 2, "all": 2, "edit": 3, "owner": 4}
# A space's kind → the item kinds in it. Calendar / To-do and Shopping lists have a list item plus its children;
# Cycle (user, 3 Dec 2026) is the whole diary: its days (with "settings") and its stock.
SPACE_KINDS = {"tasklist": ("tasklist", "task"), "shoplist": ("shoplist", "shopitem"), "cycle": ("cycleday", "cyclestock")}
CHILD_OF = {"task": "tasklist", "shopitem": "shoplist"}
LIST_OF = {"tasklist": "tasklist", "shoplist": "shoplist", "task": "tasklist", "shopitem": "shoplist",
           "cycleday": "cycle", "cyclestock": "cycle"}
WHAT_OF = {"tasklist": "calendar", "shoplist": "shopping", "cycle": "wellbeing"}
CYCLE_KEY = "cycle"
# Roles each kind of space can have: calendars add Busy only; Cycle is read-only, for connections only —
# "dates" (period days and predictions) or "all" (flow, symptoms, notes and stock too).
ROLES_OF = {"tasklist": {"busy", "view", "edit"}, "shoplist": {"view", "edit"}, "cycle": {"dates", "all"}}
MAX_SPACE_ITEMS = 5000
MAX_SPACES = 100                 # lists one person shares
CONNECTS_PER_DAY = 30
MAX_LEDGER_ENTRIES = 2000
MAX_PAISE = 10_000_000_00        # ₹1 crore per line
BUSY_FIELDS = ("list", "day", "time", "end_time", "start", "repeat", "done", "done_count", "done_ms")


def _no(message, status=400, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _ms(dt):
    return int(dt.timestamp() * 1000) if dt else 0


def _clean_code(raw):
    import re
    s = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    if s.startswith("SYNC") and len(s) == 12:
        s = s[4:]
    return s if len(s) == 8 else ""


def profile_of(account):
    p = PeopleProfile.objects.filter(account=account).first()
    if p is not None:
        return p
    try:
        with transaction.atomic():
            return PeopleProfile.objects.create(account=account)
    except IntegrityError:
        return PeopleProfile.objects.get(account=account)


def _names(ids):
    return dict(AppAccount.objects.filter(id__in=set(ids)).values_list("id", "name"))


def _my_group_ids(account_id):
    return set(PeopleMember.objects.filter(account_id=account_id).values_list("group_id", flat=True))


def _connection_between(x_id, y_id):
    return PeopleConnection.objects.filter(Q(a_id=x_id, b_id=y_id) | Q(a_id=y_id, b_id=x_id)).first()


def _connected_ids(account_id):
    rows = PeopleConnection.objects.filter(Q(a_id=account_id) | Q(b_id=account_id), state="open").values_list("a_id", "b_id")
    return {b if a == account_id else a for a, b in rows}


def _group_mates(account_id):
    """Everyone in a group with [account_id] (not them): {account_id: [group ids]}."""
    mine = _my_group_ids(account_id)
    out = defaultdict(list)
    for gid, aid in PeopleMember.objects.filter(group_id__in=mine).exclude(account_id=account_id).values_list("group_id", "account_id"):
        out[aid].append(gid)
    return out


# --------------------------------------------------------------------------- telling people
def _devices(account_ids, except_device=""):
    qs = (AppDevice.objects.filter(account_id__in=account_ids, is_active=True).exclude(fcm_token="")
          .exclude(fcm_token__isnull=True))
    if except_device:
        qs = qs.exclude(device_id=except_device)
    return list(qs.values_list("fcm_token", flat=True).distinct())


def _publish_accounts(account_ids, data):
    rooms = [(f"acct:{a}", data) for a in sorted(set(account_ids))]
    for i in range(0, len(rooms), 10):  # the relay takes 10 rooms a call
        live.publish_many(rooms[i:i + 10])


def tell(account_ids, what="changed", **extra):
    """People changed for these accounts: their open apps fetch people/state now; the rest get a silent push (and
    show a notification themselves for requests and to-dos given to them)."""
    ids = [a for a in set(account_ids) if a]
    if not ids:
        return
    data = {"kind": "people", "what": what, **{k: v for k, v in extra.items() if v is not None}}
    _publish_accounts(ids, data)
    if not fcm.is_configured():
        return
    try:
        tokens = _devices(ids)
        if tokens:
            fcm.send_silent(tokens, {"type": "people", "what": what,
                                     **{k: str(v) for k, v in extra.items() if v is not None}}, priority="high")
    except Exception:  # noqa: BLE001 — never fail a request over a push
        logger.exception("People push failed")


def ping_sync(account_ids, what, except_device=""):
    """A shared list changed: the phones of everyone it's shared with fetch it (Live now, a silent push for the
    rest). No notification — shared-list edits only show a dot (user, 3 Dec 2026)."""
    ids = [a for a in set(account_ids) if a]
    if not ids:
        return
    _publish_accounts(ids, {"kind": "sync", "what": what})
    if not fcm.is_configured():
        return
    try:
        tokens = _devices(ids, except_device)
        if tokens:
            fcm.send_silent(tokens, {"type": "sync", "what": what})
    except Exception:  # noqa: BLE001
        logger.exception("Shared list ping failed")


# --------------------------------------------------------------------------- Talk (group chats only read People)
def talk_ok_ids(account_ids):
    """The accounts that can be in a Talk group chat: opened Talk and agreed to its rules, 18+ by date of birth, not
    suspended — and Talk switched on."""
    ids = set(account_ids)
    if not ids or not AppConfig.load().pesu_enabled:
        return set()
    today = timezone.localdate()
    out = set()
    # Agreed: opened Talk and agreed (adult_at), or agreed to the Talk rules on the sign-up page (11 Dec 2026).
    rows = (PesuUser.objects.filter(Q(adult_at__isnull=False) | Q(account__talk_rules_at__isnull=False),
                                    account_id__in=ids, banned_at__isnull=True)
            .select_related("account").only("account_id", "account__date_of_birth"))
    for u in rows:
        dob = u.account.date_of_birth
        if dob and age_on(dob, today) >= 18:
            out.add(u.account_id)
    return out


# --------------------------------------------------------------------------- shared spaces: who sees what
def role_in(space, account_id, my_groups=None, shares=None):
    """[account_id]'s role in [space]: owner, edit, view, busy or none."""
    if space.owner_id == account_id:
        return "owner"
    shares = list(space.shares.all()) if shares is None else shares
    groups = _my_group_ids(account_id) if my_groups is None else my_groups
    best = "none"
    for s in shares:
        if s.account_id == account_id and s.via_id is None and ROLE_RANK[s.role] > ROLE_RANK[best]:
            best = s.role
    for s in shares:
        if s.group_id and s.group_id in groups:
            own = next((o for o in shares if o.account_id == account_id and o.via_id == s.group_id), None)
            r = own.role if own is not None else s.role
            if ROLE_RANK[r] > ROLE_RANK[best]:
                best = r
    return best


def audience(space, shares=None):
    """{account_id: role} for everyone who sees [space] (the owner too)."""
    shares = list(space.shares.all()) if shares is None else shares
    out = {space.owner_id: "owner"}
    group_ids = [s.group_id for s in shares if s.group_id]
    members = defaultdict(set)
    for gid, aid in PeopleMember.objects.filter(group_id__in=group_ids).values_list("group_id", "account_id"):
        members[aid].add(gid)
    candidates = set(members) | {s.account_id for s in shares if s.account_id and s.via_id is None}
    for aid in candidates:
        if aid == space.owner_id:
            continue
        r = role_in(space, aid, members.get(aid, set()), shares)
        if r != "none":
            out[aid] = r
    return out


def visible_spaces(account):
    """(space, my role) for every space I own (shared with someone) or can see."""
    groups = _my_group_ids(account.id)
    qs = (SharedSpace.objects.filter(Q(owner=account) | Q(shares__account=account, shares__via__isnull=True)
                                     | Q(shares__group_id__in=groups))
          .distinct().select_related("owner").prefetch_related("shares"))
    out = []
    for sp in qs:
        shares = list(sp.shares.all())
        r = role_in(sp, account.id, groups, shares)
        if r != "none":
            out.append((sp, r, shares))
    return out


def _space_dict(sp, role, shares, me_id, names=None):
    names = names or {}
    d = {"id": sp.id, "kind": sp.kind, "list": sp.list_key, "name": sp.name, "owner": sp.owner_id,
         "owner_name": sp.owner.name, "mine": sp.owner_id == me_id, "role": role,
         "groups": sorted({s.group_id for s in shares if s.group_id})}
    if sp.owner_id == me_id:
        d["shares"] = [{"group": s.group_id, "account": s.account_id, "via": s.via_id, "role": s.role} for s in shares]
        d["audience"] = [{"account": a, "name": names.get(a, ""), "role": r}
                         for a, r in sorted(audience(sp, shares).items()) if a != me_id]
    return d


def _busy(data):
    """What a "Busy only" person gets of a to-do: its times, never its title or notes."""
    out = {k: data[k] for k in BUSY_FIELDS if k in data}
    out["title"], out["busy"] = "", True
    return out


def _dates_only(i):
    """What a Cycle "Dates only" person gets of a day: whether it was a period day (no flow level, symptoms or notes); of
    the settings, only what the predictions need."""
    d = i.data or {}
    if i.key == "settings":
        return {k: d[k] for k in ("hint", "period") if k in d}
    # Light (2) for a real period day, nothing for spotting — Cycle's predictions only need the period days.
    return {"flow": 2 if (_int(d.get("flow")) or 0) >= 2 else 0}


def _item_out(i, role, names):
    data = i.data
    if role == "busy" and i.kind == "task" and not i.deleted:
        data = _busy(data or {})
    if role == "dates" and i.kind == "cycleday" and not i.deleted:
        data = _dates_only(i)
    return {"kind": i.kind, "key": i.key, "data": data, "updated_ms": i.updated_ms, "deleted": i.deleted,
            "by": names.get(i.by_id, "") if i.by_id else "", "by_id": i.by_id}


def space_sync(account, cursors, wanted):
    """browser/sync's "spaces" part: every space this phone's feature ([wanted] kinds) sees, with what changed
    since the phone's cursor for it (all of it the first time)."""
    from django.utils.dateparse import parse_datetime
    out = []
    rows = [(sp, r, sh) for sp, r, sh in visible_spaces(account) if set(SPACE_KINDS[sp.kind]) & wanted]
    by_ids = set()
    per = []
    for sp, role, shares in rows:
        raw = cursors.get(str(sp.id)) if isinstance(cursors, dict) else None
        try:
            since = parse_datetime(str(raw)) if raw else None
        except ValueError:
            since = None
        qs = SpaceItem.objects.filter(space=sp)
        qs = qs.filter(changed_at__gt=since) if since else qs.filter(deleted=False)
        if role == "dates":
            qs = qs.exclude(kind="cyclestock")  # stock is part of "Everything"
        items = list(qs.order_by("changed_at")[:MAX_SPACE_ITEMS])
        by_ids |= {i.by_id for i in items if i.by_id}
        last = SpaceItem.objects.filter(space=sp).order_by("-changed_at").values_list("changed_at", flat=True).first()
        per.append((sp, role, shares, items, (last or sp.created_at).isoformat(), since is None))
    names = _names(by_ids)
    for sp, role, shares, items, cursor, full in per:
        d = _space_dict(sp, role, shares, account.id)
        d.update({"cursor": cursor, "full": full, "changes": [_item_out(i, role, names) for i in items]})
        out.append(d)
    return out


def _list_ref(kind, data):
    return str((data or {}).get("list") or "") if kind in CHILD_OF else None


def route_own_changes(account, device_id, changes):
    """Before browser/sync stores the phone's own changes: those that belong in one of this account's own shared
    lists go into its space instead (any phone of the owner, an older app too). Returns (the rest, spaces touched)."""
    kinds = {LIST_OF[c.get("kind")] for c in changes if isinstance(c, dict) and c.get("kind") in LIST_OF}
    if not kinds:
        return changes, set()
    spaces = {(sp.kind, sp.list_key): sp for sp in SharedSpace.objects.filter(owner=account, kind__in=kinds)}
    if not spaces:
        return changes, set()
    by_id = {sp.id: sp for sp in spaces.values()}
    rest, touched = [], set()
    for ch in changes:
        if not isinstance(ch, dict) or ch.get("kind") not in LIST_OF or ch.get("space"):
            rest.append(ch)
            continue
        kind, key = ch["kind"], str(ch.get("key") or "")[:128]
        data = ch.get("data") if isinstance(ch.get("data"), dict) else None
        if LIST_OF[kind] == "cycle":
            target = spaces.get(("cycle", CYCLE_KEY))
        elif kind in SPACE_KINDS:
            target = spaces.get((kind, key))
        elif data is not None and not ch.get("deleted"):
            target = spaces.get((CHILD_OF[kind], _list_ref(kind, data)))
        else:  # a deleted child: in a space when that space has it
            target = None
            hit = SpaceItem.objects.filter(space__in=by_id.values(), kind=kind, key=key).select_related("space").first()
            if hit is not None:
                target = hit.space
        if target is None:
            rest.append(ch)
            # Moved out of a shared list into one that isn't: it leaves the space (a tombstone a moment older, so
            # the owner's phones keep the moved copy whichever they apply first).
            if kind in CHILD_OF and data is not None and not ch.get("deleted"):
                for old in SpaceItem.objects.filter(space__in=by_id.values(), kind=kind, key=key, deleted=False):
                    old.data, old.deleted, old.by = {}, True, account
                    old.updated_ms = max(old.updated_ms, (_int(ch.get("updated_ms")) or 0) - 1)
                    old.save()
                    touched.add(old.space_id)
            continue
        _, err = write_space_item(target, account, device_id, ch, "owner")
        if err is None:
            touched.add(target.id)
    return rest, touched


def write_space_item(space, account, device_id, ch, role):
    """One change into a space. (item or None, refusal reason or None)."""
    kind = ch.get("kind")
    key = str(ch.get("key") or "").strip()[:128]
    if kind not in SPACE_KINDS[space.kind] or not key:
        return None, "not in this list"
    if role not in ("owner", "edit"):
        return None, "view only"
    deleted = bool(ch.get("deleted"))
    data = ch.get("data") if isinstance(ch.get("data"), dict) else {}
    if space.kind == "cycle":
        pass  # the whole diary: any day, the settings, any stock
    elif kind == space.kind:
        if key != space.list_key:
            return None, "not this list"
        if deleted:
            return None, "stop sharing before deleting a shared list"
    elif not deleted and _list_ref(kind, data) != space.list_key:
        return None, "not in this list"
    try:
        updated_ms = int(ch.get("updated_ms") or 0)
    except (TypeError, ValueError):
        updated_ms = 0
    item = SpaceItem.objects.filter(space=space, kind=kind, key=key).first()
    if item is not None and item.updated_ms > updated_ms:
        return item, None  # the server already has a newer change
    if item is None or item.deleted:
        if not deleted and SpaceItem.objects.filter(space=space, deleted=False).count() >= MAX_SPACE_ITEMS:
            return None, "this shared list is full"
    if item is None:
        if deleted:
            return None, None
        item = SpaceItem(space=space, kind=kind, key=key)
    item.data = {} if deleted else data
    item.updated_ms, item.deleted, item.by, item.device_id = updated_ms, deleted, account, device_id[:255]
    if kind == space.kind and not deleted:
        space.name = str(data.get("name") or space.name)[:80]
        SharedSpace.objects.filter(pk=space.pk).update(name=space.name)
    item.save()
    # The owner's own copy (from before it was shared, or an older phone) goes: the space holds it now.
    SyncItem.objects.filter(account_id=space.owner_id, kind=kind, key=key).delete()
    return item, None


def move_into_space(space, list_data=None):
    """The owner's own synced items that belong in [space] move into it now (on sharing — and again on every change
    of who it's shared with, for anything uploaded meanwhile): same keys, so the owner's phones just see them move.
    [list_data]: the list's own item (name, colour) when the server never had it (an unchanged starting list)."""
    kinds = SPACE_KINDS[space.kind]
    rows = SyncItem.objects.filter(account_id=space.owner_id, kind__in=kinds)
    moved = []
    for i in rows:
        if space.kind == "cycle":
            belongs = True
        elif i.kind == space.kind:
            belongs = i.key == space.list_key
        else:
            belongs = not i.deleted and _list_ref(i.kind, i.data) == space.list_key
        if not belongs:
            continue
        old = SpaceItem.objects.filter(space=space, kind=i.kind, key=i.key).first()
        if old is None or old.updated_ms < i.updated_ms:
            SpaceItem.objects.update_or_create(space=space, kind=i.kind, key=i.key, defaults={
                "data": i.data, "updated_ms": i.updated_ms, "deleted": i.deleted, "by_id": space.owner_id,
                "device_id": i.device_id})
        moved.append(i.pk)
    SyncItem.objects.filter(pk__in=moved).delete()
    if space.kind != "cycle" and isinstance(list_data, dict) and             not SpaceItem.objects.filter(space=space, kind=space.kind, key=space.list_key).exists():
        SpaceItem.objects.create(space=space, kind=space.kind, key=space.list_key, data=list_data, updated_ms=1,
                                 by_id=space.owner_id)
    return len(moved)


def apply_space_changes(account, device_id, changes):
    """The phone's changes to lists others shared with it ("space": id). Returns (rejected, spaces touched)."""
    rejected, touched = [], set()
    wanted = {_int(c.get("space")) for c in changes if isinstance(c, dict) and c.get("space")}
    wanted.discard(None)
    if not wanted:
        return rejected, touched
    groups = _my_group_ids(account.id)
    spaces = {sp.id: sp for sp in SharedSpace.objects.filter(id__in=wanted).prefetch_related("shares")}
    for ch in changes:
        if not isinstance(ch, dict) or not ch.get("space"):
            continue
        sp = spaces.get(_int(ch.get("space")))
        if sp is None:
            rejected.append({"kind": ch.get("kind"), "key": ch.get("key"), "space": ch.get("space"), "reason": "not shared any more"})
            continue
        role = role_in(sp, account.id, groups, list(sp.shares.all()))
        _, err = write_space_item(sp, account, device_id, ch, role)
        if err:
            rejected.append({"kind": ch.get("kind"), "key": ch.get("key"), "space": sp.id, "reason": err})
        else:
            touched.add(sp.id)
    return rejected, touched


def spaces_changed(space_ids, device_id):
    """Tell everyone who sees these spaces (but the phone that changed them) to fetch."""
    for sp in SharedSpace.objects.filter(id__in=space_ids).prefetch_related("shares"):
        ping_sync(list(audience(sp)), WHAT_OF[sp.kind], except_device=device_id)


def unshare(space):
    """The last share went: the items move back into the owner's own sync (changed now, so the owner's phones fetch
    them), and the space goes — everyone else's copies leave their phones."""
    who = list(audience(space))
    with transaction.atomic():
        for i in SpaceItem.objects.filter(space=space, deleted=False):
            SyncItem.objects.update_or_create(account_id=space.owner_id, kind=i.kind, key=i.key, defaults={
                "data": i.data, "updated_ms": i.updated_ms, "deleted": False, "device_id": i.device_id})
        space.delete()
    ping_sync(who, WHAT_OF[space.kind])


def _tidy_spaces(space_ids):
    """Spaces left with no one to share with (a group deleted, a connection removed) go back to their owners."""
    for sp in SharedSpace.objects.filter(id__in=space_ids).prefetch_related("shares"):
        if len(audience(sp)) <= 1:
            unshare(sp)


# --------------------------------------------------------------------------- assignments (to-dos given)
def assignment_task_data(a, existing=None):
    """The to-do as it sits in the receiver's To-do: the giver's to-do with who gave it; the receiver's own progress
    (done, in progress) is kept when the giver changes it."""
    t = dict(a.task or {})
    t["list"] = "personal"
    t["from"] = {"id": a.by_id, "name": a.by.name, "group": a.group.name if a.group_id else "", "assign": a.id}
    t.pop("assign", None)
    t.pop("contact", None)  # a call / message number never travels
    if existing:
        for k in ("done", "done_ms", "done_count", "progress_ms", "progress_via", "day", "start"):
            if k in existing and (k not in ("day", "start") or existing.get("done_count")):
                t[k] = existing[k]
    return t


def _accept_assignment(a, auto):
    now = timezone.now()
    a.state, a.auto, a.accepted_at = "accepted", auto, now
    a.save(update_fields=["state", "auto", "accepted_at"])
    SyncItem.objects.update_or_create(account_id=a.to_id, kind="task", key=a.key, defaults={
        "data": assignment_task_data(a), "updated_ms": _ms(now), "deleted": False, "device_id": ""})
    ping_sync([a.to_id], "calendar")


def track_assignments(account, changes):
    """browser/sync: the receiver's phone changed a to-do it was given — In progress / Done go back to the giver."""
    givers = set()
    for ch in changes:
        if not isinstance(ch, dict) or ch.get("kind") != "task":
            continue
        key = str(ch.get("key") or "")
        if not key.startswith("as-") or not key[3:].isdigit():
            continue
        a = PeopleAssignment.objects.filter(pk=int(key[3:]), to=account).first()
        if a is None:
            continue
        data = ch.get("data") if isinstance(ch.get("data"), dict) else {}
        if ch.get("deleted"):
            a.state = "declined"
            a.save(update_fields=["state"])
            givers.add(a.by_id)
            continue
        done = bool(data.get("done")) or (_int(data.get("done_count")) or 0) > 0
        done_ms = (_int(data.get("done_ms")) or _ms(timezone.now())) if done else 0
        progress_ms = _int(data.get("progress_ms")) or 0
        via = str(data.get("progress_via") or "")[:10]
        if (done_ms, progress_ms, via) != (a.done_ms, a.progress_ms, a.progress_via):
            a.done_ms, a.progress_ms, a.progress_via = done_ms, progress_ms, via
            a.save(update_fields=["done_ms", "progress_ms", "progress_via"])
            givers.add(a.by_id)
    if givers:
        tell(givers, "progress")


def _assignment_out(a, names):
    return {"id": a.id, "by": a.by_id, "by_name": names.get(a.by_id, ""), "to": a.to_id, "to_name": names.get(a.to_id, ""),
            "group": a.group_id, "group_name": a.group.name if a.group_id else "", "giver_key": a.giver_key,
            "title": str((a.task or {}).get("title") or ""), "task": a.task, "state": a.state, "auto": a.auto,
            "created_ms": _ms(a.created_at), "accepted_ms": _ms(a.accepted_at), "progress_ms": a.progress_ms,
            "progress_via": a.progress_via, "done_ms": a.done_ms}


def can_assign(by_id, to_id):
    """The giver and receiver are connected, or in a group together."""
    if by_id == to_id:
        return False
    return to_id in _connected_ids(by_id) or to_id in _group_mates(by_id)


# --------------------------------------------------------------------------- ledgers
def ledger_of(group=None, connection=None):
    qs = LedgerEntry.objects.filter(group=group) if group is not None else LedgerEntry.objects.filter(connection=connection)
    return list(qs.order_by("-created_at", "-id"))


def pair_balances(entries, me_id):
    """{other account: paise} — above 0 they owe me, below 0 I owe them (each expense: everyone in it owes the payer
    their share; a payment settles between two people)."""
    owes = defaultdict(int)  # (x, y) → x owes y
    for e in entries:
        if e.kind == "payment":
            to = (e.shares or [{}])[0].get("id")
            if to is not None:
                owes[(e.paid_by_id, int(to))] -= e.paise
            continue
        for s in e.shares or []:
            sid = _int(s.get("id"))
            if sid is not None and sid != e.paid_by_id:
                owes[(sid, e.paid_by_id)] += _int(s.get("paise")) or 0
    out = defaultdict(int)
    for (x, y), v in owes.items():
        if y == me_id:
            out[x] += v
        elif x == me_id:
            out[y] -= v
    return {k: v for k, v in out.items() if v}


def equal_split(total, ids):
    """Equal shares to the paisa: the first ones take the leftover paise (like Split bill)."""
    n = len(ids)
    base, extra = divmod(total, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def _entry_out(e):
    return {"id": e.id, "kind": e.kind, "title": e.title, "paise": e.paise, "paid_by": e.paid_by_id,
            "paid_by_name": e.paid_by_name, "shares": e.shares, "by": e.by_id, "at_ms": _ms(e.created_at)}


# --------------------------------------------------------------------------- the state the app shows
def _group_dict(g, me_id, members, names, talk, invited=None):
    mine = g.owner_id == me_id
    d = {"id": g.id, "name": g.name, "icon": g.icon, "colour": g.colour, "owner": g.owner_id, "mine": mine,
         "members": [{"account": aid, "name": names.get(aid, ""), "owner": aid == g.owner_id, "talk": aid in talk,
                      "since_ms": _ms(at)} for aid, at in members],
         "talk_on": sum(1 for aid, _ in members if aid in talk)}
    if mine:
        d["code"] = g.code
        d["invited"] = [{"account": aid, "name": names.get(aid, "")} for aid in (invited or [])]
    return d


def state_for(account):
    me_id = account.id
    prof = profile_of(account)
    conns = list(PeopleConnection.objects.filter(Q(a_id=me_id) | Q(b_id=me_id)))
    memberships = list(PeopleMember.objects.filter(account_id=me_id).select_related("group"))
    groups = [m.group for m in memberships]
    gids = [g.id for g in groups]
    members = defaultdict(list)
    for gid, aid, at in PeopleMember.objects.filter(group_id__in=gids).order_by("joined_at").values_list("group_id", "account_id", "joined_at"):
        members[gid].append((aid, at))
    invited = defaultdict(list)
    for gid, aid in PeopleInvite.objects.filter(group__owner_id=me_id, group_id__in=gids).values_list("group_id", "account_id"):
        invited[gid].append(aid)
    invites_in = list(PeopleInvite.objects.filter(account_id=me_id).select_related("group", "by"))
    asks_in = list(PeopleAsk.objects.filter(to_id=me_id))
    asks_out = list(PeopleAsk.objects.filter(by_id=me_id).values_list("to_id", flat=True))
    spaces = visible_spaces(account)
    given = list(PeopleAssignment.objects.filter(by_id=me_id).select_related("group").order_by("-created_at")[:300])
    waiting = list(PeopleAssignment.objects.filter(to_id=me_id, state="waiting").select_related("group").order_by("created_at"))

    ids = {me_id} | {c.a_id for c in conns} | {c.b_id for c in conns} | {aid for rows in members.values() for aid, _ in rows}
    ids |= {aid for rows in invited.values() for aid in rows} | {i.by_id for i in invites_in if i.by_id}
    ids |= {a.by_id for a in asks_in} | {sp.owner_id for sp, _, _ in spaces}
    ids |= {a.to_id for a in given} | {a.by_id for a in waiting}
    names = _names(ids)
    talk = talk_ok_ids({aid for rows in members.values() for aid, _ in rows} | {me_id})
    my_groups = set(gids)

    def shared_groups_with(aid):
        return [g.name for g in groups if any(m == aid for m, _ in members[g.id])]

    connections, connect_in, connect_out = [], [], []
    for c in conns:
        other = c.other(me_id)
        row = {"id": c.id, "account": other, "name": names.get(other, ""),
               "label": c.a_label if c.a_id == me_id else c.b_label, "since_ms": _ms(c.accepted_at or c.created_at)}
        if c.state == "open":
            connections.append(row)
        elif c.b_id == me_id:
            connect_in.append({**row, "via": c.via, "groups": shared_groups_with(other)})
        else:
            connect_out.append(row)
    connections.sort(key=lambda r: r["name"].lower())

    group_rows = [_group_dict(g, me_id, members[g.id], names, talk, invited.get(g.id)) for g in groups]
    group_rows.sort(key=lambda r: r["name"].lower())
    invites = []
    for inv in invites_in:
        mem_ids = [aid for aid, _ in PeopleMember.objects.filter(group=inv.group).values_list("account_id", "joined_at")]
        known = [names.get(a) or AppAccount.objects.filter(pk=a).values_list("name", flat=True).first() or ""
                 for a in mem_ids if a in _connected_ids(me_id)]
        invites.append({"id": inv.id, "group": {"id": inv.group_id, "name": inv.group.name, "icon": inv.group.icon,
                                                 "colour": inv.group.colour, "members": len(mem_ids)},
                        "by": names.get(inv.by_id, "") if inv.by_id else "", "known": known})

    space_rows = [_space_dict(sp, r, sh, me_id, names) for sp, r, sh in spaces]
    space_rows = [d for d in space_rows if d["mine"] is False or d.get("audience")]

    ledgers = []
    for g in groups:
        bal = pair_balances(ledger_of(group=g), me_id)
        ledgers.append({"group": g.id, "net": sum(bal.values()), "count": LedgerEntry.objects.filter(group=g).count()})
    for c in conns:
        if c.state == "open":
            bal = pair_balances(ledger_of(connection=c), me_id)
            n = LedgerEntry.objects.filter(connection=c).count()
            if n:
                ledgers.append({"connection": c.id, "net": sum(bal.values()), "count": n})

    return {
        "me": {"id": me_id, "name": account.name, "code": prof.code, "auto_accept": prof.auto_accept,
               "ask_first": [a for a in prof.ask_first if isinstance(a, int)], "talk": me_id in talk},
        "limits": {"members": PEOPLE_MAX_MEMBERS, "groups": PEOPLE_MAX_GROUPS},
        "connections": connections,
        "groups": group_rows,
        "requests": {"connect": connect_in, "connect_out": connect_out, "invites": invites,
                     "asks": [{"id": a.id, "account": a.by_id, "name": names.get(a.by_id, "")} for a in asks_in],
                     "asks_out": asks_out},
        "spaces": space_rows,
        "assignments": {"given": [_assignment_out(a, names) for a in given],
                        "waiting": [_assignment_out(a, names) for a in waiting]},
        "ledgers": ledgers,
        "names": {str(k): v for k, v in names.items()},
        "groups_of": {str(aid): [g for g in gs if g in my_groups] for aid, gs in _group_mates(me_id).items()},
        "asks_first_me": _asks_first_me(me_id),
    }


def _asks_first_me(me_id):
    """The people I can give to-dos to who'd make mine wait ("Ask me first" with me in it, or auto-accept off)."""
    ids = _connected_ids(me_id) | set(_group_mates(me_id))
    out = []
    for p in PeopleProfile.objects.filter(account_id__in=ids):
        if not p.auto_accept or me_id in (p.ask_first or []):
            out.append(p.account_id)
    return sorted(out)


def _ok(account, **extra):
    return JsonResponse({"ok": True, **extra, "state": state_for(account)})


# --------------------------------------------------------------------------- endpoints
@require_http_methods(["GET"])
@app_token_required
def state(request):
    return JsonResponse(state_for(request.account))


@require_http_methods(["GET"])
@app_token_required
def code_lookup(request, code):
    """What a SYNC code is, for search and QR: a person ("Connect with …") or a group ("Join …")."""
    c = _clean_code(code)
    me_id = request.account.id
    p = PeopleProfile.objects.filter(code=c).select_related("account").first() if c else None
    if p is not None and p.account.is_active:
        conn = _connection_between(me_id, p.account_id)
        return JsonResponse({"kind": "person", "code": c, "name": p.account.name, "me": p.account_id == me_id,
                             "state": conn.state if conn else ""})
    g = PeopleGroup.objects.filter(code=c).first() if c else None
    if g is not None:
        n = PeopleMember.objects.filter(group=g).count()
        return JsonResponse({"kind": "group", "code": c, "name": g.name, "icon": g.icon, "colour": g.colour,
                             "members": n, "owner_name": g.owner.name,
                             "member": PeopleMember.objects.filter(group=g, account_id=me_id).exists()})
    return JsonResponse({"kind": ""}, status=404)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def connect(request):
    """{code} (someone's SYNC code) or {account} (someone in a group with me) → a connection request."""
    me = request.account
    body = json_body(request) or {}
    other = None
    via = "code"
    if body.get("code"):
        p = PeopleProfile.objects.filter(code=_clean_code(body.get("code"))).select_related("account").first()
        other = p.account if p is not None and p.account.is_active else None
        if other is None:
            g = PeopleGroup.objects.filter(code=_clean_code(body.get("code"))).first()
            if g is not None:
                return _no("That's a group's code — join the group instead.", 400, group=True)
    elif _int(body.get("account")) is not None:
        aid = _int(body.get("account"))
        if aid not in _group_mates(me.id):
            return _no("You can connect with people in your groups, or with their code.", 403)
        other, via = AppAccount.objects.filter(pk=aid, is_active=True).first(), "group"
    if other is None:
        return _no("No one has that code.", 404)
    if other.id == me.id:
        return _no("That's your own code.", 400)
    conn = _connection_between(me.id, other.id)
    if conn is not None:
        if conn.state == "request" and conn.b_id == me.id:  # they asked me already: that's a yes
            conn.state, conn.accepted_at = "open", timezone.now()
            conn.save(update_fields=["state", "accepted_at"])
            tell([other.id], "connected")
        return _ok(me, connection=conn.id)
    day = timezone.now() - timedelta(days=1)
    if PeopleConnection.objects.filter(a=me, created_at__gte=day).count() >= CONNECTS_PER_DAY:
        return _no("You've asked a lot of people today. Please try again tomorrow.", 429)
    conn = PeopleConnection.objects.create(a=me, b=other, via=via)
    tell([other.id], "connect", id=conn.id)
    return _ok(me, connection=conn.id)


def _my_connection(request, conn_id):
    me_id = request.account.id
    return PeopleConnection.objects.filter(Q(a_id=me_id) | Q(b_id=me_id), pk=conn_id).first()


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def connection_answer(request, conn_id):
    conn = _my_connection(request, conn_id)
    if conn is None or conn.state != "request" or conn.b_id != request.account.id:
        return _no("There's no request to answer.", 404)
    if (json_body(request) or {}).get("accept"):
        conn.state, conn.accepted_at = "open", timezone.now()
        conn.save(update_fields=["state", "accepted_at"])
        tell([conn.a_id], "connected")
    else:
        conn.delete()
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def connection_label(request, conn_id):
    conn = _my_connection(request, conn_id)
    if conn is None:
        return _no("Not found.", 404)
    label = str((json_body(request) or {}).get("label") or "").strip()[:30]
    if conn.a_id == request.account.id:
        conn.a_label = label
    else:
        conn.b_label = label
    conn.save(update_fields=["a_label", "b_label"])
    return _ok(request.account)


def drop_connection(conn):
    """A connection goes (hard): its ledger, what each shared with the other directly, Ask to see between them."""
    a, b = conn.a_id, conn.b_id
    spaces = set(SpaceShare.objects.filter(Q(space__owner_id=a, account_id=b) | Q(space__owner_id=b, account_id=a),
                                           via__isnull=True).values_list("space_id", flat=True))
    SpaceShare.objects.filter(Q(space__owner_id=a, account_id=b) | Q(space__owner_id=b, account_id=a), via__isnull=True).delete()
    PeopleAsk.objects.filter(Q(by_id=a, to_id=b) | Q(by_id=b, to_id=a)).delete()
    conn.delete()
    _tidy_spaces(spaces)
    ping_sync([a, b], "calendar")
    ping_sync([a, b], "shopping")


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def connection_remove(request, conn_id):
    conn = _my_connection(request, conn_id)
    if conn is None:
        return _no("Not found.", 404)
    other = conn.other(request.account.id)
    drop_connection(conn)
    tell([other], "changed")
    return _ok(request.account)


# ---- groups
def _member(group_id, account_id):
    return PeopleMember.objects.filter(group_id=group_id, account_id=account_id).select_related("group").first()


def _group_ids_members(group):
    return list(PeopleMember.objects.filter(group=group).values_list("account_id", flat=True))


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_new(request):
    me = request.account
    body = json_body(request) or {}
    name = str(body.get("name") or "").strip()[:40]
    if not name:
        return _no("Give the group a name.")
    if PeopleMember.objects.filter(account=me).count() >= PEOPLE_MAX_GROUPS:
        return _no(f"You're in {PEOPLE_MAX_GROUPS} groups already — the most there can be.", 403)
    icon = body.get("icon") if body.get("icon") in ICONS else "home"
    colour = body.get("colour") if body.get("colour") in COLOURS else "orange"
    with transaction.atomic():
        g = PeopleGroup.objects.create(name=name, icon=icon, colour=colour, owner=me)
        PeopleMember.objects.create(group=g, account=me)
    return _ok(me, group=g.id)


def _owned(request, group_id):
    return PeopleGroup.objects.filter(pk=group_id, owner=request.account).first()


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_edit(request, group_id):
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can change it.", 403)
    body = json_body(request) or {}
    if body.get("name") is not None:
        name = str(body.get("name") or "").strip()[:40]
        if not name:
            return _no("Give the group a name.")
        g.name = name
    if body.get("icon") in ICONS:
        g.icon = body["icon"]
    if body.get("colour") in COLOURS:
        g.colour = body["colour"]
    g.save()
    tell(_group_ids_members(g), "changed")
    return _ok(request.account)


def delete_group(g):
    """For everyone, for good: members, invites, ledger, shares into it and its Talk group chat (with uploads)."""
    from . import pesu
    who = _group_ids_members(g)
    spaces = set(SpaceShare.objects.filter(Q(group=g) | Q(via=g)).values_list("space_id", flat=True))
    pesu.delete_media(PesuGroupMessage.objects.filter(group=g))
    g.delete()
    _tidy_spaces(spaces)
    for what in ("calendar", "shopping"):
        ping_sync(who, what)
    return who


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_delete(request, group_id):
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can delete it.", 403)
    who = delete_group(g)
    tell([a for a in who if a != request.account.id], "changed")
    return _ok(request.account)


def leave_group(group, account_id):
    """[account_id] leaves (or is removed): their lists shared into the group stop being shared there, their own
    roles in it go, and their messages in its Talk chat are deleted for good."""
    from . import pesu
    spaces = set(SpaceShare.objects.filter(group=group, space__owner_id=account_id).values_list("space_id", flat=True))
    SpaceShare.objects.filter(group=group, space__owner_id=account_id).delete()
    SpaceShare.objects.filter(via=group, account_id=account_id).delete()
    talk = PesuUser.objects.filter(account_id=account_id).first()
    if talk is not None:
        msgs = PesuGroupMessage.objects.filter(group=group, sender=talk)
        pesu.delete_media(msgs)
        msgs.delete()
        live.publish(f"pg:{group.id}", {"kind": "pesu", "group": group.id, "what": "left"}, timeout=live.FAST)
    PeopleMember.objects.filter(group=group, account_id=account_id).delete()
    _tidy_spaces(spaces)
    for what in ("calendar", "shopping"):
        ping_sync(_group_ids_members(group) + [account_id], what)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_leave(request, group_id):
    m = _member(group_id, request.account.id)
    if m is None:
        return _no("You're not in this group.", 404)
    if m.group.owner_id == request.account.id:
        return _no("Make someone else the Owner first, or delete the group.", 400, owner=True)
    leave_group(m.group, request.account.id)
    tell(_group_ids_members(m.group), "changed")
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_invite(request, group_id):
    """The Owner invites connections: {accounts: [ids]} — each one waits in their Requests."""
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can invite.", 403)
    ids = [a for a in (_int(x) for x in (json_body(request) or {}).get("accounts") or []) if a is not None]
    conns = _connected_ids(request.account.id)
    have = set(_group_ids_members(g))
    pending = PeopleInvite.objects.filter(group=g).count()
    sent = []
    for aid in ids:
        if aid not in conns or aid in have:
            continue
        if len(have) + pending + len(sent) >= PEOPLE_MAX_MEMBERS:
            return _no(f"A group holds up to {PEOPLE_MAX_MEMBERS} people.", 403)
        _, made = PeopleInvite.objects.get_or_create(group=g, account_id=aid, defaults={"by": request.account})
        if made:
            sent.append(aid)
    for aid in sent:
        inv = PeopleInvite.objects.filter(group=g, account_id=aid).first()
        tell([aid], "invite", id=inv.id if inv else None)
    return _ok(request.account, invited=len(sent))


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_uninvite(request, group_id):
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can do that.", 403)
    aid = _int((json_body(request) or {}).get("account"))
    PeopleInvite.objects.filter(group=g, account_id=aid).delete()
    tell([aid], "changed")
    return _ok(request.account)


def _join(group, account):
    if PeopleMember.objects.filter(group=group, account=account).exists():
        return None
    if PeopleMember.objects.filter(account=account).count() >= PEOPLE_MAX_GROUPS:
        return _no(f"You're in {PEOPLE_MAX_GROUPS} groups already — leave one first.", 403)
    if PeopleMember.objects.filter(group=group).count() >= PEOPLE_MAX_MEMBERS:
        return _no(f"This group is full ({PEOPLE_MAX_MEMBERS} people).", 403)
    others = _group_ids_members(group)
    PeopleMember.objects.get_or_create(group=group, account=account)
    PeopleInvite.objects.filter(group=group, account=account).delete()
    tell(others, "joined")
    for what in ("calendar", "shopping"):
        ping_sync([account.id], what)
    from . import live as _live  # Talk: the new member's ticket hears the group chat's room
    _live.publish(f"acct:{account.id}", {"kind": "live", "what": "rooms"}, timeout=_live.FAST)
    return None


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_join(request):
    """{code}: the group's code (the Owner shared it, a QR or a link)."""
    g = PeopleGroup.objects.filter(code=_clean_code((json_body(request) or {}).get("code"))).first()
    if g is None:
        return _no("No group has that code.", 404)
    refused = _join(g, request.account)
    if refused:
        return refused
    return _ok(request.account, group=g.id)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def invite_answer(request, invite_id):
    inv = PeopleInvite.objects.filter(pk=invite_id, account=request.account).select_related("group").first()
    if inv is None:
        return _no("That invitation isn't there any more.", 404)
    if (json_body(request) or {}).get("accept"):
        refused = _join(inv.group, request.account)
        if refused:
            return refused
        return _ok(request.account, group=inv.group_id)
    inv.delete()
    tell([inv.group.owner_id], "changed")
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_remove(request, group_id):
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can remove people.", 403)
    aid = _int((json_body(request) or {}).get("account"))
    if aid is None or aid == request.account.id or not PeopleMember.objects.filter(group=g, account_id=aid).exists():
        return _no("They're not in this group.", 404)
    leave_group(g, aid)
    tell(_group_ids_members(g) + [aid], "changed")
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def group_owner(request, group_id):
    """Hand the group over: {account} becomes the Owner, I become a Member."""
    g = _owned(request, group_id)
    if g is None:
        return _no("Only the group's Owner can hand it over.", 403)
    aid = _int((json_body(request) or {}).get("account"))
    if aid is None or not PeopleMember.objects.filter(group=g, account_id=aid).exists() or aid == request.account.id:
        return _no("Pick someone in the group.", 400)
    g.owner_id = aid
    g.save(update_fields=["owner"])
    PeopleInvite.objects.filter(group=g).delete()
    tell(_group_ids_members(g), "owner")
    return _ok(request.account)


# ---- Ask to see
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def ask(request):
    aid = _int((json_body(request) or {}).get("account"))
    if aid is None or aid not in _connected_ids(request.account.id):
        return _no("You can ask your connections.", 403)
    a, made = PeopleAsk.objects.get_or_create(by=request.account, to_id=aid)
    if made:
        tell([aid], "ask", id=a.id)
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def ask_answer(request, ask_id):
    """Answered: the lists were shared (people/share) or it was declined — either way it's done."""
    a = PeopleAsk.objects.filter(pk=ask_id, to=request.account).first()
    if a is None:
        return _no("That request isn't there any more.", 404)
    by = a.by_id
    a.delete()
    tell([by], "changed")
    return _ok(request.account)


# ---- sharing
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def share(request):
    """{kind: tasklist|shoplist|cycle, list: its key, name, data: the list's own item, shares: [{group, role} |
    {account, role} | {account, via, role}]} — the whole set (it replaces what was there). An empty set stops
    sharing: the items move back to me. Cycle: connections only, "dates" or "all"."""
    me = request.account
    body = json_body(request) or {}
    kind, key = body.get("kind"), str(body.get("list") or "").strip()[:128]
    if kind not in SPACE_KINDS or not key:
        return _no("Pick a list to share.")
    if kind == "cycle":
        key = CYCLE_KEY
    name = str(body.get("name") or "").strip()[:80]
    rows = body.get("shares") if isinstance(body.get("shares"), list) else []
    groups, conns = _my_group_ids(me.id), _connected_ids(me.id)
    clean, seen = [], set()
    for r in rows[:200]:
        if not isinstance(r, dict):
            continue
        role = r.get("role")
        if role not in ROLES_OF[kind] | {"none"}:
            return _no("That role isn't possible here.")
        gid, aid, via = _int(r.get("group")), _int(r.get("account")), _int(r.get("via"))
        if kind == "cycle" and (gid is not None or via is not None):
            return _no("Cycle can only be shared with a connection.", 403)
        if gid is not None:
            if gid not in groups or role == "none":
                return _no("You can share with groups you're in.", 403)
            if ("g", gid) not in seen:
                seen.add(("g", gid))
                clean.append(SpaceShare(group_id=gid, role=role))
        elif aid is not None and via is None:
            if aid not in conns or role == "none":
                return _no("You can share with your connections.", 403)
            if ("a", aid) not in seen:
                seen.add(("a", aid))
                clean.append(SpaceShare(account_id=aid, role=role))
        elif aid is not None and via is not None:
            if via not in groups or not PeopleMember.objects.filter(group_id=via, account_id=aid).exists():
                return _no("They're not in that group.", 400)
            if ("v", aid, via) not in seen:
                seen.add(("v", aid, via))
                clean.append(SpaceShare(account_id=aid, via_id=via, role=role))
    # A member's own role only counts with their group's share.
    group_set = {s.group_id for s in clean if s.group_id}
    clean = [s for s in clean if s.via_id is None or s.via_id in group_set]
    space = SharedSpace.objects.filter(owner=me, kind=kind, list_key=key).first()
    real = [s for s in clean if s.role != "none"]
    if not real:
        if space is not None:
            unshare(space)
        tell([], "changed")
        return _ok(me, space=None)
    if space is None:
        if SharedSpace.objects.filter(owner=me).count() >= MAX_SPACES:
            return _no(f"You can share up to {MAX_SPACES} lists.", 403)
        space, _ = SharedSpace.objects.get_or_create(owner=me, kind=kind, list_key=key, defaults={"name": name})
    before = set(audience(space))
    with transaction.atomic():
        if name:
            space.name = name
            space.save(update_fields=["name"])
        SpaceShare.objects.filter(space=space).delete()
        for s in clean:
            s.space = space
        SpaceShare.objects.bulk_create(clean)
        move_into_space(space, body.get("data") if isinstance(body.get("data"), dict) else None)
    space = SharedSpace.objects.prefetch_related("shares").get(pk=space.pk)
    after = set(audience(space))
    if len(after) <= 1:
        unshare(space)
        return _ok(me, space=None)
    # Everyone added or taken off fetches the list (or drops it); people in it see who it's shared with.
    ping_sync(before | after, WHAT_OF[kind])
    tell((before | after) - {me.id}, "shared", space=space.id)
    return _ok(me, space=space.id)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def space_leave(request, space_id):
    """Someone a list was shared with leaves it ("they can leave any time too")."""
    me_id = request.account.id
    sp = SharedSpace.objects.filter(pk=space_id).prefetch_related("shares").first()
    if sp is None or sp.owner_id == me_id:
        return _no("Not found.", 404)
    shares = list(sp.shares.all())
    SpaceShare.objects.filter(space=sp, account_id=me_id, via__isnull=True).delete()
    for s in shares:
        if s.group_id and PeopleMember.objects.filter(group_id=s.group_id, account_id=me_id).exists():
            SpaceShare.objects.update_or_create(space=sp, account_id=me_id, via_id=s.group_id, defaults={"role": "none"})
    ping_sync([me_id], WHAT_OF[sp.kind])
    tell([sp.owner_id], "changed")
    sp = SharedSpace.objects.prefetch_related("shares").get(pk=sp.pk)
    if len(audience(sp)) <= 1:
        unshare(sp)
    return _ok(request.account)


# ---- settings
@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def settings_save(request):
    prof = profile_of(request.account)
    body = json_body(request) or {}
    if "auto_accept" in body:
        prof.auto_accept = bool(body.get("auto_accept"))
    if isinstance(body.get("ask_first"), list):
        prof.ask_first = sorted({a for a in (_int(x) for x in body["ask_first"][:200]) if a is not None})
    prof.save()
    return _ok(request.account)


# ---- assigning
def _asks_first(to_account, by_id):
    prof = profile_of(to_account)
    return not prof.auto_accept or by_id in (prof.ask_first or [])


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def assign(request):
    """{to, group?, giver_key, task: the to-do's data} — given straight away (auto-accept) or waiting for them."""
    me = request.account
    body = json_body(request) or {}
    to_id = _int(body.get("to"))
    to = AppAccount.objects.filter(pk=to_id, is_active=True).first() if to_id else None
    if to is None or not can_assign(me.id, to.id):
        return _no("You can give to-dos to your connections and people in your groups.", 403)
    task = body.get("task") if isinstance(body.get("task"), dict) else {}
    if not str(task.get("title") or "").strip():
        return _no("Give the to-do a title.")
    gid = _int(body.get("group"))
    if gid is not None and not (PeopleMember.objects.filter(group_id=gid, account=me).exists()
                                and PeopleMember.objects.filter(group_id=gid, account=to).exists()):
        gid = None
    if PeopleAssignment.objects.filter(by=me, created_at__gte=timezone.now() - timedelta(days=1)).count() >= 200:
        return _no("You've given a lot of to-dos today. Please try again tomorrow.", 429)
    a = PeopleAssignment.objects.create(by=me, to=to, group_id=gid, giver_key=str(body.get("giver_key") or "")[:128],
                                        task={k: v for k, v in task.items() if k not in ("contact", "assign")})
    if _asks_first(to, me.id):
        tell([to.id], "waiting", id=a.id)
    else:
        _accept_assignment(a, auto=True)
        tell([to.id], "assigned", id=a.id)
    return _ok(me, assignment=a.id)


def _given(request, assign_id):
    return PeopleAssignment.objects.filter(pk=assign_id, by=request.account).select_related("by", "group").first()


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def assignment_edit(request, assign_id):
    """The giver changed the to-do (title, time, notes…): their copy follows — keeping their own progress."""
    a = _given(request, assign_id)
    if a is None:
        return _no("Not found.", 404)
    task = (json_body(request) or {}).get("task")
    if not isinstance(task, dict):
        return _no("Nothing to change.")
    a.task = {k: v for k, v in task.items() if k not in ("contact", "assign")}
    a.save(update_fields=["task"])
    if a.state == "accepted":
        item = SyncItem.objects.filter(account_id=a.to_id, kind="task", key=a.key).first()
        if item is not None and not item.deleted:
            item.data = assignment_task_data(a, item.data)
            item.updated_ms = max(item.updated_ms + 1, _ms(timezone.now()))
            item.save()
            ping_sync([a.to_id], "calendar")
    tell([a.to_id], "changed")
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def assignment_cancel(request, assign_id):
    """Take it back: it leaves their To-do."""
    a = _given(request, assign_id)
    if a is None:
        return _no("Not found.", 404)
    item = SyncItem.objects.filter(account_id=a.to_id, kind="task", key=a.key).first()
    if item is not None:
        item.data, item.deleted = {}, True
        item.updated_ms = max(item.updated_ms + 1, _ms(timezone.now()))
        item.save()
        ping_sync([a.to_id], "calendar")
    to = a.to_id
    a.delete()
    tell([to], "changed")
    return _ok(request.account)


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def assignment_answer(request, assign_id):
    """"Ask me first": {accept} — in my To-do, or declined (the giver sees it)."""
    a = PeopleAssignment.objects.filter(pk=assign_id, to=request.account, state="waiting").select_related("by", "group").first()
    if a is None:
        return _no("That to-do isn't waiting any more.", 404)
    if (json_body(request) or {}).get("accept"):
        _accept_assignment(a, auto=False)
    else:
        a.state = "declined"
        a.save(update_fields=["state"])
    tell([a.by_id], "progress")
    return _ok(request.account)


# ---- ledgers
def _ledger_target(request, params):
    """(group, connection, member ids, refusal) for ?group= or ?connection= that I'm in."""
    me_id = request.account.id
    gid, cid = _int(params.get("group")), _int(params.get("connection"))
    if gid is not None:
        if not PeopleMember.objects.filter(group_id=gid, account_id=me_id).exists():
            return None, None, None, _no("You're not in this group.", 404)
        g = PeopleGroup.objects.get(pk=gid)
        return g, None, _group_ids_members(g), None
    if cid is not None:
        c = PeopleConnection.objects.filter(Q(a_id=me_id) | Q(b_id=me_id), pk=cid, state="open").first()
        if c is None:
            return None, None, None, _no("Not found.", 404)
        return None, c, [c.a_id, c.b_id], None
    return None, None, None, _no("Which ledger?")


def _ledger_out(request, group, conn, members):
    me_id = request.account.id
    entries = ledger_of(group=group) if group is not None else ledger_of(connection=conn)
    names = _names(set(members) | {e.paid_by_id for e in entries})
    bal = pair_balances(entries, me_id)
    return {"group": group.id if group else None, "connection": conn.id if conn else None, "me": me_id,
            "members": [{"account": a, "name": names.get(a, "")} for a in members],
            "balances": [{"account": a, "name": names.get(a, "") or next((s.get("name") for e in entries for s in e.shares
                                                                         if _int(s.get("id")) == a), ""), "paise": v}
                         for a, v in sorted(bal.items(), key=lambda kv: -abs(kv[1]))],
            "net": sum(bal.values()),
            "entries": [_entry_out(e) for e in entries[:500]]}


@require_http_methods(["GET"])
@app_token_required
def ledger(request):
    group, conn, members, refused = _ledger_target(request, request.GET)
    if refused:
        return refused
    return JsonResponse(_ledger_out(request, group, conn, members))


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def ledger_add(request):
    """An expense {title, paise, paid_by, split: [ids]} or a payment {kind: "payment", paid_by, to, paise}."""
    body = json_body(request) or {}
    group, conn, members, refused = _ledger_target(request, body)
    if refused:
        return refused
    qs = LedgerEntry.objects.filter(group=group) if group else LedgerEntry.objects.filter(connection=conn)
    if qs.count() >= MAX_LEDGER_ENTRIES:
        return _no("This ledger is full. Delete old lines first.", 403)
    paise = _int(body.get("paise"))
    if paise is None or not 0 < paise <= MAX_PAISE:
        return _no("Type an amount.")
    payer = _int(body.get("paid_by"))
    if payer not in members:
        return _no("Who paid?")
    names = _names(members)
    if body.get("kind") == "payment":
        to = _int(body.get("to"))
        if to not in members or to == payer:
            return _no("Paid to whom?")
        e = LedgerEntry.objects.create(group=group, connection=conn, kind="payment", title="Paid", paise=paise,
                                       paid_by_id=payer, paid_by_name=names.get(payer, ""),
                                       shares=[{"id": to, "name": names.get(to, ""), "paise": paise}], by=request.account)
    else:
        title = str(body.get("title") or "").strip()[:80]
        if not title:
            return _no("What was it for?")
        split = []
        for x in body.get("split") or []:
            x = _int(x)
            if x in members and x not in split:
                split.append(x)
        if not split:
            return _no("Split it between at least one person.")
        parts = equal_split(paise, split)
        e = LedgerEntry.objects.create(group=group, connection=conn, kind="expense", title=title, paise=paise,
                                       paid_by_id=payer, paid_by_name=names.get(payer, ""),
                                       shares=[{"id": x, "name": names.get(x, ""), "paise": p} for x, p in zip(split, parts)],
                                       by=request.account)
    tell([m for m in members if m != request.account.id], "ledger", group=group.id if group else None,
         connection=conn.id if conn else None)
    return JsonResponse({"ok": True, "entry": e.id, "ledger": _ledger_out(request, group, conn, members)})


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def ledger_delete(request, entry_id):
    """The person who added a line, or the group's Owner, deletes it (for good)."""
    me_id = request.account.id
    e = LedgerEntry.objects.filter(pk=entry_id).select_related("group", "connection").first()
    if e is None:
        return _no("Not found.", 404)
    params = {"group": e.group_id} if e.group_id else {"connection": e.connection_id}
    group, conn, members, refused = _ledger_target(request, params)
    if refused:
        return refused
    if e.by_id != me_id and not (group is not None and group.owner_id == me_id):
        return _no("Only the person who added it (or the group's Owner) can delete it.", 403)
    e.delete()
    tell([m for m in members if m != me_id], "ledger", group=group.id if group else None,
         connection=conn.id if conn else None)
    return JsonResponse({"ok": True, "ledger": _ledger_out(request, group, conn, members)})


# ---- deleting an account
@require_http_methods(["GET"])
@app_token_required
def before_delete(request):
    """Settings → Delete account asks first: the groups I own (hand each one over, or it's deleted for everyone)."""
    me_id = request.account.id
    owned = []
    for g in PeopleGroup.objects.filter(owner_id=me_id).order_by("name"):
        mem = [a for a in _group_ids_members(g) if a != me_id]
        names = _names(mem)
        owned.append({"id": g.id, "name": g.name, "icon": g.icon, "colour": g.colour,
                      "members": [{"account": a, "name": names.get(a, "")} for a in mem]})
    return JsonResponse({
        "owned": owned,
        "connections": PeopleConnection.objects.filter(Q(a_id=me_id) | Q(b_id=me_id), state="open").count(),
        "member_of": list(PeopleGroup.objects.filter(members__account_id=me_id).exclude(owner_id=me_id)
                          .values_list("name", flat=True)),
    })


def forget_account(account):
    """The account is being deleted: groups it owns go for everyone (unless handed over already), it leaves the rest
    (its group chat messages with it), its shared lists stop being shared. Then the cascade does the rest."""
    me_id = account.id
    told = set()
    for g in list(PeopleGroup.objects.filter(owner_id=me_id)):
        told |= set(delete_group(g))
    for m in list(PeopleMember.objects.filter(account_id=me_id).select_related("group")):
        others = [a for a in _group_ids_members(m.group) if a != me_id]
        leave_group(m.group, me_id)
        told |= set(others)
    conns = list(PeopleConnection.objects.filter(Q(a_id=me_id) | Q(b_id=me_id)))
    for c in conns:
        told.add(c.other(me_id))
        drop_connection(c)
    # Lists others shared with me directly stop (my own spaces go with the account by cascade).
    spaces = set(SpaceShare.objects.filter(account_id=me_id).values_list("space_id", flat=True))
    SpaceShare.objects.filter(account_id=me_id).delete()
    _tidy_spaces(spaces)
    for sp in SharedSpace.objects.filter(owner_id=me_id).prefetch_related("shares"):
        told |= set(audience(sp))
    told.discard(me_id)
    tell(told, "changed")
    for what in ("calendar", "shopping"):
        ping_sync(told, what)
