"""Share across the internet (user, 2 Dec 2026): a file goes up to Cloudinary from the phone (signed here, checked
here — only a real upload into the drops folder counts), and someone else fetches it with its 6-letter CODE, or the
person's own other device gets it through SyncUp Live. A drop lasts a day; cleanup removes it and its upload.

  POST drops/sign  {name, size, mime}           → a signed upload (image / video / raw by type; Cloudinary's limits)
  POST drops       {result, name, size, mime}   → {code, shown, url, name, size, expires_ms}
  GET  drops/<code>                             → the same (for the person who has the code)

Any SyncUp install (its device id + secret) or a signed-in account can make or fetch drops.
"""
import hmac
import re
import secrets
import time
from datetime import timedelta

import requests
from django.core.cache import cache
from django.db import IntegrityError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import cloud_api
from .auth import _extract_bearer, json_body
from .models import PESU_CODE_ALPHABET, AppAuthToken, AppDevice, ShareDrop

LIFETIME = timedelta(hours=24)
DROPS_PER_DAY = 30
LOOKUPS_PER_HOUR = 60
LIMITS = {"image": 10 * 1024 * 1024, "video": 100 * 1024 * 1024, "raw": 10 * 1024 * 1024}  # Cloudinary free plan


def _no(message, status):
    return JsonResponse({"error": message}, status=status)


def _who(request):
    """(account, device) — either may be None; both None = refused."""
    account = None
    key = _extract_bearer(request)
    if key:
        token = AppAuthToken.objects.select_related("account").filter(key=key).first()
        if token and token.is_valid and token.account.is_active:
            account = token.account
    device = None
    device_id, secret = request.META.get("HTTP_X_DEVICE_ID", ""), request.META.get("HTTP_X_DEVICE_SECRET", "")
    if device_id and secret:
        d = AppDevice.objects.filter(device_id=device_id).only("id", "device_secret").first()
        if d and d.device_secret and hmac.compare_digest(d.device_secret, secret):
            device = d
    return account, device


def resource_type_for(mime, name=""):
    m = (mime or "").lower()
    if m.startswith("image/") and m not in ("image/svg+xml",):
        return "image"
    if m.startswith(("video/", "audio/")):
        return "video"
    return "raw"


def safe_name(name):
    """A file name that's safe in a Cloudinary public id and a URL (keeps the extension)."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "file")).strip("._") or "file"
    return base[-80:]


def folder():
    return f"{cloud_api.base_folder()}/drops"


def clean_code(raw):
    code = re.sub(r"[^A-Za-z0-9]", "", str(raw or "")).upper()
    return code if len(code) == 6 and all(c in PESU_CODE_ALPHABET for c in code) else ""


def drop_dict(d):
    return {"code": d.code, "shown": d.shown_code, "url": d.url, "name": d.name, "size": d.size, "mime": d.mime,
            "expires_ms": int(d.expires_at.timestamp() * 1000)}


@csrf_exempt
@require_http_methods(["POST"])
def sign(request):
    account, device = _who(request)
    if account is None and device is None:
        return _no("Please update SyncUp, then try again.", 401)
    if not cloud_api.configured():
        return _no("Sending files over the internet isn't available right now.", 503)
    body = json_body(request) or {}
    rt = resource_type_for(body.get("mime"), body.get("name"))
    size = int(body.get("size") or 0) if str(body.get("size") or "0").isdigit() else 0
    if size > LIMITS[rt]:
        mb = LIMITS[rt] // (1024 * 1024)
        return _no(f"That's too big to send over the internet (up to {mb} MB for this kind of file).", 413)
    name = safe_name(body.get("name"))
    # Raw files keep their name at the end of the link, so a download is saved under it.
    public_id = f"{folder()}/{secrets.token_hex(8)}" + (f"/{name}" if rt == "raw" else "")
    params = {"public_id": public_id, "timestamp": str(int(time.time())), "tags": "syncup_drop"}
    if cloud_api.folder_mode() == "dynamic":
        params["asset_folder"] = folder()
    key, secret = cloud_api.keys()
    return JsonResponse({
        "url": f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/{rt}/upload",
        "params": {**params, "signature": cloud_api.sign(params, secret), "api_key": key},
        "max_bytes": LIMITS[rt], "resource_type": rt,
    })


def upload_fields(result):
    """(resource_type, public_id, url, bytes) from Cloudinary's answer, or None when it isn't a real drops upload."""
    r = result if isinstance(result, dict) else {}
    rt, pid, version = r.get("resource_type"), str(r.get("public_id") or ""), r.get("version")
    url = str(r.get("secure_url") or "")
    if (rt not in LIMITS or not pid.startswith(folder() + "/")
            or not url.startswith(f"https://res.cloudinary.com/{cloud_api.cloud_name()}/{rt}/upload/")
            or not cloud_api.response_signature_ok(pid, version, r.get("signature"), cloud_api.keys()[1])):
        return None
    try:
        size = int(r.get("bytes") or 0)
    except (TypeError, ValueError):
        size = 0
    return rt, pid, url, size


@csrf_exempt
@require_http_methods(["POST"])
def create(request):
    account, device = _who(request)
    if account is None and device is None:
        return _no("Please update SyncUp, then try again.", 401)
    since = timezone.now() - timedelta(days=1)
    made = ShareDrop.objects.filter(created_at__gte=since)
    made = made.filter(device=device) if device is not None else made.filter(account=account)
    if made.count() >= DROPS_PER_DAY:
        return _no("You've sent a lot of files today. Please try again tomorrow.", 429)
    body = json_body(request) or {}
    fields = upload_fields(body.get("result"))
    if fields is None:
        return _no("That didn't upload properly. Please try again.", 400)
    rt, pid, url, size = fields
    name = str(body.get("name") or "").strip()[:120] or pid.rsplit("/", 1)[-1]
    for _ in range(5):
        try:
            d = ShareDrop.objects.create(resource_type=rt, public_id=pid, url=url[:1000], name=name, size=size,
                                         mime=str(body.get("mime") or "")[:100], account=account, device=device,
                                         expires_at=timezone.now() + LIFETIME)
            return JsonResponse(drop_dict(d))
        except IntegrityError:  # a code clash: very unlikely, try another
            continue
    return _no("Couldn't make a code. Please try again.", 500)


@require_http_methods(["GET"])
def fetch(request, code):
    account, device = _who(request)
    if account is None and device is None:
        return _no("Please update SyncUp, then try again.", 401)
    who = f"drops:{device.id if device else 'a' + str(account.id)}:{int(time.time() // 3600)}"
    n = cache.get(who, 0)
    if n >= LOOKUPS_PER_HOUR:
        return _no("Too many tries. Please wait a little.", 429)
    cache.set(who, n + 1, 3600)
    d = ShareDrop.objects.filter(code=clean_code(code), expires_at__gt=timezone.now()).first()
    if d is None:
        return _no("No file has that code — check it, or it may have expired.", 404)
    ShareDrop.objects.filter(pk=d.pk).update(downloads=d.downloads + 1)
    return JsonResponse(drop_dict(d))


def delete_uploads(drops):
    """Remove these drops' uploads from Cloudinary (best effort, like the chat pictures)."""
    if not cloud_api.configured():
        return 0
    key, secret = cloud_api.keys()
    by_type = {}
    for d in drops:
        by_type.setdefault(d.resource_type, []).append(d.public_id)
    gone = 0
    for rt, ids in by_type.items():
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            try:
                r = requests.delete(f"https://api.cloudinary.com/v1_1/{cloud_api.cloud_name()}/resources/{rt}/upload",
                                    params=[("public_ids[]", p) for p in chunk], auth=(key, secret), timeout=(5, 20))
                r.raise_for_status()
                gone += len(chunk)
            except Exception:  # noqa: BLE001 — never fail a cleanup over this
                pass
    return gone


def cleanup(now=None):
    old = list(ShareDrop.objects.filter(expires_at__lt=now or timezone.now())[:1000])
    uploads = delete_uploads(old)
    ShareDrop.objects.filter(pk__in=[d.pk for d in old]).delete()
    return {"drops": len(old), "drop_uploads": uploads}
