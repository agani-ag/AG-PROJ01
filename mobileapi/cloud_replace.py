"""Replace in the admin's Cloud gallery (Media → Cloudinary), every scope (user, 5 Dec 2026): a new file goes up OVER an
existing one — the same public id, so the same name and link; its folder and tags are kept. The server asks
Cloudinary for the file's folder and tags (they're not in the gallery's lists), then signs the upload; the browser
sends the file to Cloudinary itself. A person's Cloud file is then re-listed with its own name
(cloud_api.console_uploaded); Own Songs have their own Replace (own_songs.console_replace).
"""
import logging
from urllib.parse import quote

import requests
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from . import cloud_api, cloud_sync
from .auth import json_body
from .models import OwnSong

logger = logging.getLogger(__name__)


@require_http_methods(["POST"])
@cloud_api._console
def console_replace_sign(request):
    """{"public_id": ..., "resource_type": "image" | "video" | "raw", "name": "new.png", "mime": "image/png"} →
    {"url", "resource_type", "public_id", "params"} for the browser's upload."""
    body = json_body(request) or {}
    rtype, pid = body.get("resource_type"), str(body.get("public_id") or "")
    if rtype not in cloud_api.RESOURCE_TYPES or not pid:
        return cloud_api._err("bad_request", "Which file?", 400)
    if OwnSong.objects.filter(public_id=pid).exists() or OwnSong.objects.filter(cover_public_id=pid).exists():
        return cloud_api._err("own_song", "That's one of your songs: use Replace in Own Songs.", 400)
    if not cloud_api.same_kind(rtype, pid, body.get("name"), body.get("mime")):
        return cloud_api.other_kind_error(rtype)
    try:
        r = cloud_sync.cloudinary_get(f"resources/{rtype}/upload/{quote(pid, safe='/')}")
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return cloud_api._err("not_found", "That file isn't at Cloudinary any more.", 404)
        logger.warning("Couldn't look up %s at Cloudinary: %s", pid, e)
        return cloud_api._err("cloudinary", "Couldn't reach Cloudinary just now. Please try again.", 502)
    except Exception as e:  # noqa: BLE001
        logger.warning("Couldn't look up %s at Cloudinary: %s", pid, e)
        return cloud_api._err("cloudinary", "Couldn't reach Cloudinary just now. Please try again.", 502)
    tags = ",".join(str(t) for t in (r.get("tags") or []))
    folder = r.get("asset_folder") or (pid.rsplit("/", 1)[0] if "/" in pid else "")
    return JsonResponse(cloud_api.signed_replace(rtype, pid, tags, folder))
