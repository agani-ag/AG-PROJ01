"""
Browser sync (/app/v1/browser/sync) — a signed-in user's own Normal-section data across devices.

One request does both directions (a single short request, fine on PythonAnywhere):

  POST browser/sync
  {
    "device_id": "...",
    "since": "<cursor from the last response, or empty for a full download>",
    "changes": [ {"kind": "bookmark|history|shortcut|setting|task|tasklist|water|steps|habit|habitlog|sleep|mood|shoplist|shopitem|chanlist",
                  "key": "<stable id>", "data": {...}, "updated_ms": 1727..., "deleted": false}, ... ],
    "kinds": ["task", "tasklist"],   # optional: only these kinds come back (each app feature keeps
                                     # its own cursor — Calendar, Wellbeing and Shopping sync on their own)
    "spaces": {"<space id>": "<cursor>"},  # optional (People): shared lists I see, each with its own cursor;
                                     # a change to one carries "space": id (see people.py)
    "tabs": {"device_name": "Pixel 8", "tabs": [{"title": "...", "url": "..."}],   # optional
             "state": {"enabled": true, "types": ["bookmarks", "history", ...]}}
  }
  → {"cursor": "...", "changes": [...items changed on the server since `since`...],
     "other_devices": [{"device_id", "device_name", "updated_at", "tabs": [...]}], "limits": {...}}

The latest change wins (by the phone's `updated_ms`); deletions travel as tombstones. History is
kept 90 days, bookmarks up to 5,000. Work and Incognito never reach this endpoint (the app only
sends Normal data), and the admin sees counts only.

Tools → Calendar sends its to-dos (`task`) and lists (`tasklist`). Tools → Wellbeing: drinks
(`water`), step totals per day and phone (`steps`), habits and their days (`habit`, `habitlog`),
nights (`sleep`), mood check-ins (`mood`), and Cycle's period days and stock (`cycleday`, `cyclestock`) — each
tool's settings ride in its own kind under the key "settings". Cycle is health data: the admin sees a count only. Tools → Shopping: lists (`shoplist`) and the things on them (`shopitem`). Tools → Channels:
the channel lists the person saved (`chanlist`), so they come back after signing out and in. When a phone
changes to-dos, wellbeing items (not steps) or shopping lists, the account's other phones get a silent
"sync" push, so their reminders, Home rows and open lists follow at once.

Tools → Forest lives only on the phone (worked out from the date and time), so it is not synced: the
old `tree` / `calmlog` kinds are not accepted any more (such uploads are skipped and never sent back),
and rows already stored are left as they are.
"""
import logging

from datetime import timedelta

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import fcm
from .auth import app_token_required, json_body
from .models import AppDevice, SyncItem
from .views import _bad

HISTORY_DAYS = 90
MAX_BOOKMARKS = 5000
MAX_CHANGES_PER_CALL = 1000
OTHER_DEVICE_DAYS = 30
WELLBEING_KINDS = {"water", "steps", "habit", "habitlog", "sleep", "mood", "cycleday", "cyclestock"}
SHOPPING_KINDS = {"shoplist", "shopitem"}
CHANNEL_KINDS = {"chanlist"}
CLIENT_KINDS = {"bookmark", "history", "shortcut", "setting", "task", "tasklist"} | WELLBEING_KINDS | SHOPPING_KINDS | CHANNEL_KINDS
# Live items per account, so one runaway phone can't fill the database.
MAX_LIVE = {"task": 5000, "tasklist": 100,
            "water": 20000, "steps": 3000, "habit": 200, "habitlog": 20000, "sleep": 3000, "mood": 10000,
            "cycleday": 10000, "cyclestock": 50,
            "shoplist": 200, "shopitem": 5000, "chanlist": 200}
# Drinks and step totals older than this are dropped (habits, nights and moods are kept).
WELLBEING_DAYS = 400
# Changes to these kinds ping the account's other phones (their reminders must follow), with the
# "what" the app syncs. Step totals change all day long, so they never ping.
PING_KINDS = {"task": "calendar", "tasklist": "calendar",
              "water": "wellbeing", "habit": "wellbeing", "habitlog": "wellbeing", "sleep": "wellbeing", "mood": "wellbeing",
              "cycleday": "wellbeing", "cyclestock": "wellbeing",
              "shoplist": "shopping", "shopitem": "shopping"}

logger = logging.getLogger(__name__)


def _item_dict(i):
    return {
        "kind": i.kind, "key": i.key, "data": i.data,
        "updated_ms": i.updated_ms, "deleted": i.deleted,
    }


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def browser_sync(request):
    data = json_body(request)
    if data is None:
        return _bad("Invalid JSON")
    account = request.account
    device_id = (data.get("device_id") or "").strip()[:255]
    changes = data.get("changes") or []
    if not isinstance(changes, list):
        return _bad("changes must be a list")
    if len(changes) > MAX_CHANGES_PER_CALL:
        return _bad(f"Send at most {MAX_CHANGES_PER_CALL} changes per call")

    now = timezone.now()
    try:
        since = parse_datetime(str(data.get("since") or "")) if data.get("since") else None
    except ValueError:
        since = None  # well formed but not a real time: a full download, as for an empty cursor
    history_cutoff_ms = int((now - timedelta(days=HISTORY_DAYS)).timestamp() * 1000)
    wellbeing_cutoff_ms = int((now - timedelta(days=WELLBEING_DAYS)).timestamp() * 1000)
    rejected = []
    asked = data.get("kinds")
    wanted = CLIENT_KINDS & {str(k) for k in asked} if isinstance(asked, list) and asked else CLIENT_KINDS
    applied_kinds = set()

    # Shared lists (People, 3 Dec 2026): changes to a list someone shared with me carry its "space"; my own
    # changes that belong in a list I share go into its space (people.route_own_changes) — the rest are mine alone.
    from . import people  # here, not at the top: people → live → admin_views → admin_insights → this module
    space_changes = [c for c in changes if isinstance(c, dict) and c.get("space")]
    own_changes = [c for c in changes if not (isinstance(c, dict) and c.get("space"))]
    with transaction.atomic():
        own_changes, touched = people.route_own_changes(account, device_id, own_changes)
        refused, touched_others = people.apply_space_changes(account, device_id, space_changes)
        rejected.extend(refused)
        touched |= touched_others
        # ---- apply the phone's changes (latest change wins)
        bookmark_count = SyncItem.objects.filter(account=account, kind="bookmark", deleted=False).count()
        live = {}  # kind → live count, read once when a capped kind first shows up
        for ch in own_changes:
            if not isinstance(ch, dict):
                continue
            kind = ch.get("kind")
            key = str(ch.get("key") or "").strip()[:128]
            if kind not in CLIENT_KINDS or not key:
                continue
            try:
                updated_ms = int(ch.get("updated_ms") or 0)
            except (TypeError, ValueError):
                updated_ms = 0
            deleted = bool(ch.get("deleted"))
            if kind == "history" and not deleted and updated_ms < history_cutoff_ms:
                continue  # older than the history window — not kept
            item = SyncItem.objects.filter(account=account, kind=kind, key=key).first()
            if item and item.updated_ms > updated_ms:
                continue  # the server already has a newer change
            if kind == "bookmark" and not deleted and (item is None or item.deleted):
                if bookmark_count >= MAX_BOOKMARKS:
                    rejected.append({"kind": kind, "key": key, "reason": "bookmark limit reached"})
                    continue
                bookmark_count += 1
            if kind == "bookmark" and deleted and item and not item.deleted:
                bookmark_count -= 1
            if kind in MAX_LIVE:
                if kind not in live:
                    live[kind] = SyncItem.objects.filter(account=account, kind=kind, deleted=False).count()
                if not deleted and (item is None or item.deleted):
                    if live[kind] >= MAX_LIVE[kind]:
                        rejected.append({"kind": kind, "key": key, "reason": f"{kind} limit reached"})
                        continue
                    live[kind] += 1
                elif deleted and item and not item.deleted:
                    live[kind] -= 1
            payload = ch.get("data") if isinstance(ch.get("data"), dict) else {}
            if item is None:
                SyncItem.objects.create(
                    account=account, kind=kind, key=key, data={} if deleted else payload,
                    updated_ms=updated_ms, deleted=deleted, device_id=device_id,
                )
            else:
                item.data = {} if deleted else payload
                item.updated_ms = updated_ms
                item.deleted = deleted
                item.device_id = device_id
                item.save()
            applied_kinds.add(kind)

        # ---- this device's open Normal tabs (one row per device, replaced each time)
        tabs = data.get("tabs")
        if device_id and isinstance(tabs, dict):
            clean = [
                {"title": str(t.get("title") or "")[:200], "url": str(t.get("url") or "")[:1000]}
                for t in (tabs.get("tabs") or [])[:100] if isinstance(t, dict) and t.get("url")
            ]
            # The phone's Sync switches (Settings → Sync), for the admin's per-device view.
            raw_state = tabs.get("state") if isinstance(tabs.get("state"), dict) else {}
            state = {
                "enabled": bool(raw_state.get("enabled", True)),
                "types": [str(t)[:20] for t in (raw_state.get("types") or [])][:20],
            }
            SyncItem.objects.update_or_create(
                account=account, kind="tabs", key=device_id,
                defaults={
                    "data": {"device_name": str(tabs.get("device_name") or "")[:80], "tabs": clean, "state": state},
                    "updated_ms": int(now.timestamp() * 1000), "deleted": False, "device_id": device_id,
                },
            )

        if device_id:
            AppDevice.objects.filter(device_id=device_id).update(last_seen=now)

        # ---- trim history past the window (tombstones older than the window are dropped too)
        SyncItem.objects.filter(account=account, kind="history", updated_ms__lt=history_cutoff_ms).delete()
        SyncItem.objects.filter(account=account, kind__in=["water", "steps"], updated_ms__lt=wellbeing_cutoff_ms)             .exclude(key="settings").delete()

    # To-dos given to me (People → assigning): In progress / Done go back to whoever gave them.
    people.track_assignments(account, own_changes)
    if touched:
        people.spaces_changed(touched, device_id)

    # ---- what changed on the server since the phone's cursor
    qs = SyncItem.objects.filter(account=account, kind__in=wanted)
    if since:
        qs = qs.filter(changed_at__gt=since)
    else:
        qs = qs.filter(deleted=False)  # first download: live items only
    out = [_item_dict(i) for i in qs.order_by("changed_at")]
    cursor_row = SyncItem.objects.filter(account=account).order_by("-changed_at").first()
    cursor = (cursor_row.changed_at if cursor_row else now).isoformat()

    recent = now - timedelta(days=OTHER_DEVICE_DAYS)
    others = [
        {
            "device_id": t.key,
            "device_name": (t.data or {}).get("device_name") or "Another device",
            "updated_at": t.changed_at.isoformat(),
            "tabs": (t.data or {}).get("tabs") or [],
        }
        for t in SyncItem.objects.filter(account=account, kind="tabs", changed_at__gte=recent)
        .exclude(key=device_id).order_by("-changed_at")
    ]
    for what in sorted({PING_KINDS[k] for k in applied_kinds if k in PING_KINDS}):
        _ping_other_phones(account, device_id, what)
    # Lists shared with me, and my own shared lists: each with its own cursor (only for phones that know spaces).
    spaces = None
    if isinstance(data.get("spaces"), dict):
        spaces = people.space_sync(account, data["spaces"], wanted)
    return JsonResponse({
        "success": True,
        "cursor": cursor,
        "changes": out,
        "spaces": spaces,
        "other_devices": others,
        "rejected": rejected,
        "limits": {"history_days": HISTORY_DAYS, "max_bookmarks": MAX_BOOKMARKS},
    })


def _ping_other_phones(account, device_id, what):
    """A silent push to the account's other signed-in phones: "sync now". Best-effort — a phone
    that misses it syncs when it's next opened."""
    if not fcm.is_configured():
        return
    tokens = list(
        AppDevice.objects.filter(account=account, is_active=True).exclude(device_id=device_id)
        .exclude(fcm_token="").values_list("fcm_token", flat=True)
    )
    if not tokens:
        return
    try:
        fcm.send_silent(tokens, {"type": "sync", "what": what})
    except Exception:  # noqa: BLE001 — never fail the sync over a ping
        logger.exception("Sync ping failed")


@csrf_exempt
@require_http_methods(["POST"])
@app_token_required
def browser_sync_delete(request):
    """Settings → Delete synced data: erases everything synced for this account (this phone keeps
    its local copy)."""
    n = SyncItem.objects.filter(account=request.account).delete()[0]
    return JsonResponse({"success": True, "deleted": n})
