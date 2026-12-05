"""Own Songs (2026-12-05): the admin's own MP3s, streamed by every SyncUp phone in Music → Online.

- The admin uploads them in Media → Cloudinary → Own Songs. The browser reads each MP3's tags (title, artist, album,
  cover, lyrics…), asks this server to sign the upload, sends the file to Cloudinary exactly as it is (never
  re-encoded), and reports Cloudinary's answer here — its signature is checked, so only real uploads into the songs
  folder are listed. The cover goes up beside it as a small picture for the phones' song lists.
- Phones list the songs (`songs`, no sign-in) and play each through its link here (`songs/<id>/play`), which sends
  them on to Cloudinary. A request for a song from its start adds 1 to its plays. That's the whole count: phones
  send nothing about listening, and nothing about who asked is kept (Play's Data safety form is unchanged).
  A phone replaying a song it already keeps doesn't ask again, so replays aren't counted.
"""
import os
import time

from django.db.models import F, Sum
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from . import cloud_api
from .auth import json_body
from .models import OwnSong

SONG_TAG = "syncup_song"
LYRICS_KINDS = ("timed", "plain")


def songs_folder():
    """<CLOUDINARY_FOLDER>/songs — the MP3s; their covers in songs/covers."""
    return f"{cloud_api.base_folder()}/songs"


def covers_folder():
    return f"{songs_folder()}/covers"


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
        "cover_url": s.cover_url,
        "play_url": request.build_absolute_uri(reverse("app_song_play", args=[s.id])),
        "added_ms": int(s.created_at.timestamp() * 1000) if s.created_at else 0,
    }


# --------------------------------------------------------------------------- phones (everyone, no sign-in)
@require_http_methods(["GET"])
def songs(request):
    """Every own song, newest first."""
    return JsonResponse({"songs": [song_dict(request, s) for s in OwnSong.objects.all()]})


def from_start(request):
    """The request is for the song from its first byte: no Range, or one starting at 0. A seek further on (or the
    rest of a song the phone half-kept) asks from later on, and isn't another play."""
    r = request.headers.get("Range", "").replace(" ", "").lower()
    return not r or r.startswith("bytes=0-")


@require_http_methods(["GET", "HEAD"])
def play(request, song_id):
    """The song's link: on to the MP3 at Cloudinary, counting a play when it's asked for from the start."""
    s = OwnSong.objects.filter(pk=song_id).only("id", "url").first()
    if not s:
        return cloud_api._err("not_found", "That song isn't there any more.", 404)
    if request.method == "GET" and from_start(request):
        OwnSong.objects.filter(pk=s.pk).update(plays=F("plays") + 1)
    response = HttpResponseRedirect(s.url)
    response["Cache-Control"] = "no-store"  # every play comes back here, or it isn't counted
    return response


# --------------------------------------------------------------------------- admin console (Cloud gallery)
def console_dict(request, s):
    return {
        **song_dict(request, s),
        "plays": s.plays,
        "bytes": s.bytes,
        "file_name": s.file_name,
        "url": s.url,
        "public_id": s.public_id,
    }


@require_http_methods(["GET"])
@cloud_api._console
def console_list(request):
    """The gallery's Own Songs scope: every song with its plays, and the totals."""
    qs = OwnSong.objects.all()
    totals = qs.aggregate(bytes=Sum("bytes"), plays=Sum("plays"))
    return JsonResponse({
        "songs": [console_dict(request, s) for s in qs],
        "folder": songs_folder(),
        "bytes": totals["bytes"] or 0,
        "plays": totals["plays"] or 0,
    })


def _signed_upload(resource_type, folder, name):
    key, secret = cloud_api.keys()
    pid = cloud_api.new_public_id(folder, name, resource_type)
    params = {"public_id": pid, "timestamp": str(int(time.time())), "tags": SONG_TAG}
    if cloud_api.folder_mode() == "dynamic":
        params["asset_folder"] = folder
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
    {"action": "upload", "kind": "audio" | "cover", "name": "song.mp3"} or {"action": "destroy", "id": 12}
    (the song's MP3 and cover)."""
    body = json_body(request) or {}
    action = body.get("action")
    if action == "upload":
        kind = body.get("kind")
        if kind == "audio":
            return JsonResponse(_signed_upload("video", songs_folder(), body.get("name") or "song"))
        if kind == "cover":
            return JsonResponse(_signed_upload("image", covers_folder(), body.get("name") or "cover"))
        return cloud_api._err("bad_kind", "Upload a song or its cover.", 400)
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
    {"audio": <Cloudinary's answer>, "cover": <its answer or null>, "file_name": "song.mp3",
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
        },
    )
    return JsonResponse({"ok": True, "song": console_dict(request, s)})


@require_http_methods(["POST"])
@cloud_api._console
def console_deleted(request):
    """The browser deleted a song at Cloudinary (or it was gone already): take it off the list. {"id": 12}"""
    body = json_body(request) or {}
    removed = OwnSong.objects.filter(pk=_int(body.get("id"))).delete()[0]
    return JsonResponse({"ok": True, "removed": removed})
