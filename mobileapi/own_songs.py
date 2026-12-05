"""Own Songs (2026-12-05): the admin's own MP3s, streamed by every SyncUp phone in Music → Online.

- The admin uploads them in Media → Cloudinary → Own Songs. The browser reads each MP3's tags (title, artist, album,
  cover, lyrics…), asks this server to sign the upload, sends the file to Cloudinary exactly as it is (never
  re-encoded), and reports Cloudinary's answer here — its signature is checked, so only real uploads into the songs
  folder are listed. The cover goes up beside it as a small picture for the phones' song lists.
- Phones list the songs (`songs`, no sign-in) and play each through its link here (`songs/<id>/play`), which sends
  them on to Cloudinary.
- Listening counts (user, 2026-12-05: "which songs perform"): the phones report each play (`songs/played`) — a play
  is 30 s listened (or the whole song if it's shorter), replays from the copy the phone keeps and offline plays too
  (those are sent when the phone is back online, with when they were heard). A report carries only the song,
  whether it's the first play on that phone (→ listeners) and whether it reached the end (→ finished): no account,
  no phone ID, nothing about the caller kept. Play's Data safety: App activity → App interactions (declared already).
- Two sets (user, 5 Dec 2026): Released and Demos, both for everyone. At Cloudinary each set is its own folder
  (songs/released, songs/demos) and tag, so they're told apart there too; the public id (and so the link) never
  changes. Move (the admin page) moves a song at Cloudinary and here; a song moved or deleted on Cloudinary's
  website is caught up with when the admin opens Own Songs ([sync_sets]).
- Replace (user, 5 Dec 2026): a new MP3 over a song's MP3 (a new mix: same song, link, set and listening numbers;
  its tags read again) or a new cover. Both go up over the same public id; the phones see the new cover's address
  and the MP3's new `version`, and replace the copy they keep when they're online.
"""
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import cloud_api, cloud_sync
from .auth import json_body
from .models import OwnSong, OwnSongDay
from .views import _client_ip, _rate_limited

logger = logging.getLogger(__name__)

SONG_TAG = "syncup_song"
LYRICS_KINDS = ("timed", "plain")
SETS = ("released", "demos")
SYNC_EVERY = 60  # seconds between catch-ups with Cloudinary (its Admin API allows a few hundred calls an hour)


def songs_folder():
    """<CLOUDINARY_FOLDER>/songs — every MP3's public id is right under it (its link never changes); the sets are
    the folders songs/released and songs/demos at Cloudinary, the covers songs/covers."""
    return f"{cloud_api.base_folder()}/songs"


def covers_folder():
    return f"{songs_folder()}/covers"


def set_folder(song_set):
    return f"{songs_folder()}/{song_set}"


def set_tags(song_set):
    return f"{SONG_TAG},{SONG_TAG}_{song_set}"


def _set(value):
    return value if value in SETS else "released"


def _text(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _int(value):
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def song_dict(request, s):
    """One song as phones get it."""
    return {
        "id": s.id,
        "title": s.title,
        "artist": s.artist,
        "album": s.album,
        "genre": s.genre,
        "year": s.year,
        "duration_ms": s.duration_ms,
        "lyrics": s.lyrics,
        "set": s.song_set,
        # Cloudinary's version of the MP3: a phone keeps a played song per version, so a replaced MP3 is fetched again.
        "version": s.version,
        "cover_url": s.cover_url,
        "play_url": request.build_absolute_uri(reverse("app_song_play", args=[s.id])),
        "added_ms": int(s.created_at.timestamp() * 1000) if s.created_at else 0,
    }


# --------------------------------------------------------------------------- phones (everyone, no sign-in)
@require_http_methods(["GET"])
def songs(request):
    """Every own song, newest first."""
    return JsonResponse({"songs": [song_dict(request, s) for s in OwnSong.objects.all()]})


@require_http_methods(["GET", "HEAD"])
def play(request, song_id):
    """The song's link: on to the MP3 at Cloudinary (plays are counted from the phones' reports, [played])."""
    s = OwnSong.objects.filter(pk=song_id).only("id", "url").first()
    if not s:
        return cloud_api._err("not_found", "That song isn't there any more.", 404)
    response = HttpResponseRedirect(s.url)
    response["Cache-Control"] = "no-store"  # always asked again: a song replaced at Cloudinary has a new address
    return response


PLAYED_MAX = 500  # reports in one request (a phone back online sends what it kept, in batches of this)
PLAYED_PER_HOUR = 120  # requests per address an hour — phones on one mobile network share an address
PLAYED_OLDEST = timedelta(days=60)
PLAYED_KINDS = ("play", "finish")


def _heard_on(at, now):
    """The day a play was heard (the server's time zone), from the phone's clock — today when that's missing or off."""
    try:
        when = datetime.fromtimestamp(int(at) / 1000, tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        when = now
    if when > now + timedelta(minutes=10) or when < now - PLAYED_OLDEST:
        when = now
    return timezone.localtime(when).date()


@csrf_exempt
@require_http_methods(["POST"])
def played(request):
    """Phones report listening. {"plays": [{"song": 12, "kind": "play" | "finish", "first": true, "at": <ms>}, …]}
    "play" = 30 s listened (or the whole song if shorter); "first" = the first play on that phone; "finish" = a
    counted play that reached the end; "at" = when (offline plays come later). Reports for songs that are gone, or
    that don't make sense, are skipped — the phone forgets every report once this answers 200."""
    if _rate_limited(f"own_songs_played:{_client_ip(request)}", PLAYED_PER_HOUR, 3600):
        return cloud_api._err("rate_limited", "Too many reports — try again later.", 429)
    body = json_body(request) or {}
    items = body.get("plays")
    if not isinstance(items, list) or len(items) > PLAYED_MAX:
        return cloud_api._err("bad_request", f"Send up to {PLAYED_MAX} plays.", 400)
    items = [it for it in items if isinstance(it, dict) and it.get("kind") in PLAYED_KINDS]
    known = set(OwnSong.objects.filter(pk__in={_int(it.get("song")) for it in items}).values_list("pk", flat=True))
    now = timezone.now()
    counts = defaultdict(lambda: [0, 0, 0])  # (song, day) → plays, listeners, finished
    for it in items:
        song_id = _int(it.get("song"))
        if song_id not in known:
            continue
        c = counts[(song_id, _heard_on(it.get("at"), now))]
        if it["kind"] == "play":
            c[0] += 1
            c[1] += 1 if it.get("first") is True else 0
        else:
            c[2] += 1
    with transaction.atomic():
        for (song_id, day), (plays, listeners, finished) in counts.items():
            add = {"plays": F("plays") + plays, "listeners": F("listeners") + listeners, "finished": F("finished") + finished}
            OwnSong.objects.filter(pk=song_id).update(**add)
            row, _ = OwnSongDay.objects.get_or_create(song_id=song_id, day=day)
            OwnSongDay.objects.filter(pk=row.pk).update(**add)
    return JsonResponse({"ok": True, "counted": sum(c[0] + c[2] for c in counts.values())})  # reports used


def week_plays():
    """Each song's plays in the last 7 days (today and the 6 before): {song id: plays}."""
    since = timezone.localdate() - timedelta(days=6)
    rows = OwnSongDay.objects.filter(day__gte=since).values("song").annotate(n=Sum("plays")).values_list("song", "n")
    return {song: n or 0 for song, n in rows}


# --------------------------------------------------------------------------- admin console (Cloud gallery)
def console_dict(request, s, week=None):
    """A song for the admin page: with its listening (plays, last 7 days, listeners, finished) and file."""
    if week is None:
        week = week_plays()
    return {
        **song_dict(request, s),
        "plays": s.plays,
        "week": week.get(s.id, 0),
        "listeners": s.listeners,
        "finished": s.finished,
        "bytes": s.bytes,
        "file_name": s.file_name,
        "url": s.url,
        "public_id": s.public_id,
    }


@require_http_methods(["GET"])
@cloud_api._console
def console_list(request):
    """The gallery's Own Songs scope: every song with its plays, and the totals (all, and per set) — after catching
    up with Cloudinary."""
    checked = sync_sets()
    qs = OwnSong.objects.all()
    week = week_plays()
    totals = qs.aggregate(bytes=Sum("bytes"), plays=Sum("plays"))
    sets = {}
    for name in SETS:
        t = qs.filter(song_set=name).aggregate(bytes=Sum("bytes"), plays=Sum("plays"))
        sets[name] = {"songs": qs.filter(song_set=name).count(), "bytes": t["bytes"] or 0, "plays": t["plays"] or 0}
    return JsonResponse({
        "songs": [console_dict(request, s, week) for s in qs],
        "folder": songs_folder(),
        "folders": {name: set_folder(name) for name in SETS},
        "bytes": totals["bytes"] or 0,
        "plays": totals["plays"] or 0,
        "week": sum(week.values()),
        "sets": sets,
        "checked": checked,
    })


# --------------------------------------------------------------------------- the sets at Cloudinary
NEW_SONGS_KEPT = timedelta(minutes=5)  # Cloudinary's search can take a moment to have a new upload


def _move_at_cloudinary(s, song_set):
    """The song's MP3 into its set's folder and tags at Cloudinary (Admin API; the public id stays)."""
    cloud_sync.cloudinary_post(f"resources/video/upload/{s.public_id}",
                               {"asset_folder": set_folder(song_set), "tags": set_tags(song_set)})


def apply_sets(found, complete, now=None):
    """Bring the list in line with Cloudinary: a song whose MP3 is now in the other set's folder changes set (its
    tags follow); one whose MP3 is gone leaves the list. Returns how many changed."""
    now = now or timezone.now()
    folders = {set_folder(name): name for name in SETS}
    by_pid = {str(r.get("public_id") or ""): r for r in found if isinstance(r, dict) and r.get("resource_type") == "video"}
    changed = 0
    for s in OwnSong.objects.all():
        r = by_pid.get(s.public_id)
        if r is None:
            if complete and s.created_at and s.created_at < now - NEW_SONGS_KEPT:
                s.delete()  # deleted on Cloudinary's website
                changed += 1
            continue
        moved_to = folders.get(cloud_sync._folder_of(r))
        if moved_to and moved_to != s.song_set:
            OwnSong.objects.filter(pk=s.pk).update(song_set=moved_to)
            changed += 1
            try:
                _move_at_cloudinary(s, moved_to)  # its set tag, to match the folder it was moved to
            except Exception as e:  # noqa: BLE001 — the folder is what counts
                logger.warning("Couldn't retag song %s at Cloudinary: %s", s.pk, e)
    return changed


def sync_sets():
    """Catch up with Cloudinary, at most once a minute: "checked", "recent", "unreachable" or "off"."""
    if not cloud_api.configured():
        return "off"
    if not cache.add("own_songs_sync", 1, SYNC_EVERY):
        return "recent"
    try:
        found, complete = cloud_sync.search_folder(songs_folder())
        apply_sets(found, complete)
    except Exception as e:  # noqa: BLE001 — never fail the list over this check
        logger.warning("Couldn't check Own Songs with Cloudinary: %s", e)
        return "unreachable"
    return "checked"


@require_http_methods(["POST"])
@cloud_api._console
def console_move(request):
    """Move a song to the other set, at Cloudinary first (its folder and tag), then here. {"id": 12, "set": "demos"}"""
    body = json_body(request) or {}
    s = OwnSong.objects.filter(pk=_int(body.get("id"))).first()
    if not s:
        return cloud_api._err("not_found", "That song isn't there any more.", 404)
    song_set = body.get("set")
    if song_set not in SETS:
        return cloud_api._err("bad_set", "Move it to Released or Demos.", 400)
    if song_set != s.song_set:
        try:
            _move_at_cloudinary(s, song_set)
        except Exception as e:  # noqa: BLE001
            logger.warning("Couldn't move song %s at Cloudinary: %s", s.pk, e)
            return cloud_api._err("cloudinary", "Couldn't move it at Cloudinary just now. Please try again.", 502)
        s.song_set = song_set
        s.save(update_fields=["song_set"])
    return JsonResponse({"ok": True, "song": console_dict(request, s)})


def _signed_upload(resource_type, pid_folder, name, asset_folder=None, tags=SONG_TAG):
    key, secret = cloud_api.keys()
    pid = cloud_api.new_public_id(pid_folder, name, resource_type)
    params = {"public_id": pid, "timestamp": str(int(time.time())), "tags": tags}
    if cloud_api.folder_mode() == "dynamic":
        params["asset_folder"] = asset_folder or pid_folder
    return {
        "url": f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/{resource_type}/upload",
        "resource_type": resource_type, "public_id": pid,
        "params": {**params, "signature": cloud_api.sign(params, secret), "api_key": key},
    }


def _signed_destroy(resource_type, public_id):
    key, secret = cloud_api.keys()
    params = {"public_id": public_id, "timestamp": str(int(time.time())), "invalidate": "true"}
    return {"url": f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/{resource_type}/destroy",
            "params": {**params, "signature": cloud_api.sign(params, secret), "api_key": key}}


@require_http_methods(["POST"])
@cloud_api._console
def console_sign(request):
    """The browser's signed request — it then talks to Cloudinary itself (the secret never leaves the server).
    {"action": "upload", "kind": "audio" | "cover", "name": "song.mp3", "set": "released" | "demos"} or
    {"action": "destroy", "id": 12} (the song's MP3 and cover) or
    {"action": "replace", "id": 12, "kind": "audio" | "cover", "name": "new.jpg"} (over the song's own; then
    songs/replace)."""
    body = json_body(request) or {}
    action = body.get("action")
    if action == "upload":
        kind = body.get("kind")
        if kind == "audio":
            song_set = _set(body.get("set"))
            return JsonResponse(_signed_upload("video", songs_folder(), body.get("name") or "song",
                                               asset_folder=set_folder(song_set), tags=set_tags(song_set)))
        if kind == "cover":
            return JsonResponse(_signed_upload("image", covers_folder(), body.get("name") or "cover"))
        return cloud_api._err("bad_kind", "Upload a song or its cover.", 400)
    if action == "replace":
        s = OwnSong.objects.filter(pk=_int(body.get("id"))).first()
        if not s:
            return cloud_api._err("not_found", "That song isn't there any more.", 404)
        kind = body.get("kind")
        if kind == "audio":
            return JsonResponse(cloud_api.signed_replace("video", s.public_id, set_tags(s.song_set), set_folder(s.song_set)))
        if kind == "cover":
            if s.cover_public_id:
                return JsonResponse(cloud_api.signed_replace("image", s.cover_public_id, SONG_TAG, covers_folder()))
            return JsonResponse(_signed_upload("image", covers_folder(), body.get("name") or "cover"))  # its first
        return cloud_api._err("bad_kind", "Replace the song or its cover.", 400)
    if action == "destroy":
        s = OwnSong.objects.filter(pk=_int(body.get("id"))).first()
        if not s:
            return cloud_api._err("not_found", "That song isn't there any more.", 404)
        out = [_signed_destroy("video", s.public_id)]
        if s.cover_public_id:
            out.append(_signed_destroy("image", s.cover_public_id))
        return JsonResponse({"destroy": out})
    return cloud_api._err("bad_action", "Unknown action.", 400)


def _checked(result, resource_type, folder):
    """A Cloudinary upload result for this kind of file in this folder, really signed by Cloudinary; else None."""
    r = result if isinstance(result, dict) else {}
    pid, version = str(r.get("public_id") or ""), r.get("version")
    if r.get("resource_type") != resource_type or not pid.startswith(folder + "/") or "/" in pid[len(folder) + 1:]:
        return None
    if not cloud_api.response_signature_ok(pid, version, r.get("signature"), cloud_api.keys()[1]):
        return None
    return r


@require_http_methods(["POST"])
@cloud_api._console
def console_add(request):
    """The browser uploaded a song (and its cover): list it for the phones.
    {"audio": <Cloudinary's answer>, "cover": <its answer or null>, "file_name": "song.mp3", "set": "released" | "demos",
     "tags": {"title", "artist", "album", "genre", "year", "duration_ms", "lyrics": "timed" | "plain" | ""}}"""
    body = json_body(request) or {}
    audio = _checked(body.get("audio"), "video", songs_folder())
    if audio is None:
        return cloud_api._err("bad_result", "That isn't a song uploaded to the songs folder.", 400)
    cover = None
    if body.get("cover"):
        cover = _checked(body.get("cover"), "image", covers_folder())
        if cover is None:
            return cloud_api._err("bad_cover", "That isn't a cover uploaded to the covers folder.", 400)
    tags = body.get("tags") if isinstance(body.get("tags"), dict) else {}
    file_name = _text(os.path.basename(str(body.get("file_name") or "").replace("\\", "/")), 255)
    title = _text(tags.get("title"), 255) or os.path.splitext(file_name)[0] or "Untitled"
    duration_ms = _int(tags.get("duration_ms")) or int(float(audio.get("duration") or 0) * 1000)
    lyrics = tags.get("lyrics") if tags.get("lyrics") in LYRICS_KINDS else ""
    s, _ = OwnSong.objects.update_or_create(
        public_id=audio["public_id"],
        defaults={
            "version": str(audio.get("version") or "")[:20],
            "url": str(audio.get("secure_url") or audio.get("url") or "")[:1000],
            "bytes": _int(audio.get("bytes")),
            "cover_public_id": cover["public_id"] if cover else "",
            "cover_url": str(cover.get("secure_url") or cover.get("url") or "")[:1000] if cover else "",
            "title": title,
            "artist": _text(tags.get("artist"), 255),
            "album": _text(tags.get("album"), 255),
            "genre": _text(tags.get("genre"), 100),
            "year": _text(tags.get("year"), 10),
            "duration_ms": duration_ms,
            "lyrics": lyrics,
            "file_name": file_name,
            "song_set": _set(body.get("set")),
        },
    )
    return JsonResponse({"ok": True, "song": console_dict(request, s)})


@require_http_methods(["POST"])
@cloud_api._console
def console_replace(request):
    """The browser put a new MP3 and/or cover over a song's own (signed by console_sign "replace"). The song stays the
    same — its id, link, set and listening numbers. {"id": 12, "audio": <Cloudinary's answer> | null,
    "cover": <answer> | null, "file_name": "new.mp3", "tags": {...} (the new MP3's, as for console_add)}"""
    body = json_body(request) or {}
    s = OwnSong.objects.filter(pk=_int(body.get("id"))).first()
    if not s:
        return cloud_api._err("not_found", "That song isn't there any more.", 404)
    if not body.get("audio") and not body.get("cover"):
        return cloud_api._err("bad_request", "Nothing was replaced.", 400)
    if body.get("audio"):
        audio = _checked(body.get("audio"), "video", songs_folder())
        if audio is None or audio["public_id"] != s.public_id:
            return cloud_api._err("bad_result", "That isn't this song's MP3.", 400)
        tags = body.get("tags") if isinstance(body.get("tags"), dict) else {}
        s.version = str(audio.get("version") or "")[:20]
        s.url = str(audio.get("secure_url") or audio.get("url") or s.url)[:1000]
        s.bytes = _int(audio.get("bytes"))
        # What the new file says; what it doesn't say stays as it was (the lyrics are whatever it carries).
        s.title = _text(tags.get("title"), 255) or s.title
        s.artist = _text(tags.get("artist"), 255) or s.artist
        s.album = _text(tags.get("album"), 255) or s.album
        s.genre = _text(tags.get("genre"), 100) or s.genre
        s.year = _text(tags.get("year"), 10) or s.year
        s.duration_ms = _int(tags.get("duration_ms")) or int(float(audio.get("duration") or 0) * 1000) or s.duration_ms
        s.lyrics = tags.get("lyrics") if tags.get("lyrics") in LYRICS_KINDS else ""
        file_name = _text(os.path.basename(str(body.get("file_name") or "").replace("\\", "/")), 255)
        s.file_name = file_name or s.file_name
    if body.get("cover"):
        cover = _checked(body.get("cover"), "image", covers_folder())
        if cover is None or (s.cover_public_id and cover["public_id"] != s.cover_public_id):
            return cloud_api._err("bad_cover", "That isn't this song's cover.", 400)
        s.cover_public_id = cover["public_id"]
        s.cover_url = str(cover.get("secure_url") or cover.get("url") or "")[:1000]
    s.save()
    return JsonResponse({"ok": True, "song": console_dict(request, s)})


@require_http_methods(["POST"])
@cloud_api._console
def console_deleted(request):
    """The browser deleted a song at Cloudinary (or it was gone already): take it off the list. {"id": 12}"""
    body = json_body(request) or {}
    removed = OwnSong.objects.filter(pk=_int(body.get("id"))).delete()[0]
    return JsonResponse({"ok": True, "removed": removed})
