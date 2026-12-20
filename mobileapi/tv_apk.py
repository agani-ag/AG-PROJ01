"""SyncUp for TVs without the Play Store (user, 20 Dec 2026): a download page on this site.

* Admin → TV app: upload each release's APK — the "signed universal APK" from Play Console (App bundle explorer →
  the release → Downloads), so it carries Google Play's signature and later updates install over it. Every upload is
  checked: it's SyncUp, not a debug build, one whole APK (not a split piece), signed with the same key as before
  (and, when APP_LINK_FINGERPRINTS is set, the Play key). Only one is kept: a new upload replaces the old one
  (user, 20 Dec 2026).
* /tv — a page made for a TV's browser (big button, remote-friendly) and the Downloader app: Download → /tv/SyncUp.apk.
* /tv/latest.json — the current version, for anything that wants to check (nothing uses it yet).

The files live in MEDIA_ROOT/tv_apk (not in git). Nothing about the person downloading is kept — only a count.
"""
import hashlib
import logging
import os
import struct
import zipfile
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db.models import F
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .admin_views import superuser_required
from .app_versions import name_for
from .models import TvApk

logger = logging.getLogger(__name__)

PACKAGE = "com.agani.syncup"
MAX_BYTES = 150 * 1024 * 1024


class ApkProblem(Exception):
    """The file isn't one SyncUp APK we can offer; the message says why, in plain words."""


def folder():
    d = Path(getattr(settings, "TV_APK_DIR", Path(settings.MEDIA_ROOT) / "tv_apk"))
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------- reading an APK
# The manifest inside an APK is Android's binary XML. Only what's needed is read: the <manifest> element's package,
# versionCode, versionName and split, and <application>'s debuggable.
ATTR_IDS = {0x0101021B: "versionCode", 0x0101021C: "versionName", 0x0101000F: "debuggable"}


def _strings(buf, at):
    _, header, _size, count, _styles, flags, start, _ = struct.unpack_from("<HHIIIIII", buf, at)
    utf8 = bool(flags & 0x100)
    out = []
    for i in range(count):
        p = at + start + struct.unpack_from("<I", buf, at + header + 4 * i)[0]
        if utf8:
            n = buf[p]; p += 2 if n & 0x80 else 1  # characters (skipped)
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]; p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack_from("<H", buf, p)[0]; p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p)[0]; p += 2
            out.append(buf[p:p + 2 * n].decode("utf-16-le", "replace"))
    return out


def read_manifest(buf):
    """{package, versionCode, versionName, split, debuggable} from a binary AndroidManifest.xml."""
    if len(buf) < 8 or struct.unpack_from("<H", buf, 0)[0] != 0x0003:
        raise ApkProblem("That file's app description can't be read — it doesn't look like an Android app.")
    strings, ids, found = [], [], {"debuggable": False}
    at = struct.unpack_from("<H", buf, 2)[0]
    while at + 8 <= len(buf):
        kind, header, size = struct.unpack_from("<HHI", buf, at)
        if size < 8:
            break
        if kind == 0x0001:
            strings = _strings(buf, at)
        elif kind == 0x0180:
            ids = list(struct.unpack_from(f"<{(size - header) // 4}I", buf, at + header))
        elif kind == 0x0102:
            name = strings[struct.unpack_from("<I", buf, at + 20)[0]]
            a_start, a_size, a_count = struct.unpack_from("<HHH", buf, at + 24)
            if name in ("manifest", "application"):
                for i in range(a_count):
                    p = at + 16 + a_start + i * a_size
                    _ns, key, raw, _vs, _z, dtype, data = struct.unpack_from("<IIIHBBI", buf, p)
                    attr = ATTR_IDS.get(ids[key]) if key < len(ids) else None
                    attr = attr or (strings[key] if key < len(strings) else "")
                    if dtype == 0x03:
                        value = strings[raw] if raw != 0xFFFFFFFF else strings[data]
                    elif dtype == 0x12:
                        value = data != 0
                    else:
                        value = data if raw == 0xFFFFFFFF else strings[raw]
                    if name == "manifest" and attr in ("package", "versionCode", "versionName", "split"):
                        found[attr] = value
                    elif name == "application" and attr == "debuggable":
                        found["debuggable"] = value is True or value == 1
            if name == "application":
                break
        at += size
    return found


def signing_cert(path):
    """SHA-256 of the APK's signing certificate (APK Signature Scheme v3, else v2), as "AB:CD:…"; None if unsigned."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.seek(max(0, end - 65557))
        tail = f.read()
        eocd = tail.rfind(b"PK\x05\x06")
        if eocd < 0:
            raise ApkProblem("That file isn't a complete APK (it may not have finished downloading).")
        cd = struct.unpack_from("<I", tail, eocd + 16)[0]
        if cd < 32:
            return None
        f.seek(cd - 24)
        size, magic = struct.unpack("<Q16s", f.read(24))
        if magic != b"APK Sig Block 42":
            return None
        f.seek(cd - size - 8)
        block = f.read(size - 16)
    pairs, p = {}, 8
    while p + 12 <= len(block):
        n, pid = struct.unpack_from("<QI", block, p)
        pairs[pid] = block[p + 12:p + 8 + n]
        p += 8 + n
    scheme = pairs.get(0xF05368C0) or pairs.get(0x7109871A)
    if not scheme:
        return None

    def lp(b, at=0):
        n = struct.unpack_from("<I", b, at)[0]
        return b[at + 4:at + 4 + n], at + 4 + n

    signers, _ = lp(scheme)
    signer, _ = lp(signers)
    signed, _ = lp(signer)
    _digests, after = lp(signed)
    certs, _ = lp(signed, after)
    cert, _ = lp(certs)
    return ":".join(f"{b:02X}" for b in hashlib.sha256(cert).digest())


def inspect(path):
    """What an uploaded file is, or ApkProblem. → {version_name, version_code, cert, sha256, size}."""
    try:
        with zipfile.ZipFile(path) as z:
            try:
                manifest = read_manifest(z.read("AndroidManifest.xml"))
            except KeyError:
                raise ApkProblem("That isn't an Android app (no app description inside).")
            if not any(n.startswith("classes") and n.endswith(".dex") for n in z.namelist()):
                raise ApkProblem("That APK has no app code in it — it's one piece of a split app. "
                                 "Download the signed universal APK from Play Console instead.")
    except zipfile.BadZipFile:
        raise ApkProblem("That isn't an APK file (or it didn't upload completely).")
    except (struct.error, IndexError, UnicodeDecodeError):
        raise ApkProblem("That file's app description can't be read — it doesn't look like an Android app.")
    if manifest.get("package") != PACKAGE:
        raise ApkProblem(f"That's a different app ({manifest.get('package') or 'unknown'}), not SyncUp.")
    if manifest.get("split"):
        raise ApkProblem("That's one piece of a split app. Download the signed universal APK from Play Console.")
    if manifest.get("debuggable"):
        raise ApkProblem("That's a debug (test) build. Upload the signed universal APK of a Play release.")
    code = manifest.get("versionCode")
    if not isinstance(code, int) or code <= 0:
        raise ApkProblem("That APK has no version number.")
    cert = signing_cert(path)
    if not cert:
        raise ApkProblem("That APK isn't signed the way Android needs. Use the signed universal APK from Play Console.")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return {"version_name": str(manifest.get("versionName") or name_for(code) or code)[:20], "version_code": code,
            "cert": cert, "sha256": h.hexdigest(), "size": os.path.getsize(path)}


def play_key(cert):
    """True / False: the Play signing key (APP_LINK_FINGERPRINTS); None when that setting is empty."""
    keys = [k.upper() for k in getattr(settings, "APP_LINK_FINGERPRINTS", []) if k]
    return (cert.upper() in keys) if keys else None


def current():
    return TvApk.objects.filter(is_current=True).first()


# --------------------------------------------------------------------------- admin → TV app
@superuser_required
def page(request):
    now = current()
    if now:
        now.play = play_key(now.cert)
        now.missing = not (folder() / now.file_name).exists()
    return render(request, "mobileapi/tv_apk.html", {"now": now, "public_url": request.build_absolute_uri("/tv")})


@superuser_required
@require_POST
def upload(request):
    f = request.FILES.get("apk")
    if not f:
        messages.error(request, "Choose the APK file first.")
        return redirect("mobile_tv_apk")
    if f.size > MAX_BYTES:
        messages.error(request, f"That file is too big (over {MAX_BYTES // 1048576} MB).")
        return redirect("mobile_tv_apk")
    d = folder()
    tmp = d / f"upload-{os.getpid()}-{id(f)}.part"
    with open(tmp, "wb") as out:
        for chunk in f.chunks():
            out.write(chunk)
    try:
        info = inspect(tmp)
        before = current()
        if TvApk.objects.filter(sha256=info["sha256"]).exists():
            raise ApkProblem("That exact file is already uploaded.")
        # A different key: TVs that have the current one couldn't install it over (they'd have to uninstall first).
        if before and before.cert != info["cert"] and request.POST.get("other_key") != "yes":
            raise ApkProblem("That APK is signed with a different key from the current one, so TVs that already have "
                             "SyncUp couldn't update to it. Check it's the signed universal APK from Play Console — "
                             "or tick “It's signed with a different key on purpose” to upload it anyway.")
        if before and info["version_code"] < before.version_code and request.POST.get("older") != "yes":
            raise ApkProblem(f"That's version {info['version_name']}, older than the current "
                             f"{before.version_name}. Tick “It's an older version on purpose” to upload it anyway.")
        name = f"SyncUp-{info['version_code']}-{info['sha256'][:8]}.apk"
        os.replace(tmp, d / name)
        apk = TvApk.objects.create(file_name=name, version_name=info["version_name"], version_code=info["version_code"],
                                   size=info["size"], sha256=info["sha256"], cert=info["cert"],
                                   note=str(request.POST.get("note") or "").strip()[:200])
        replace_old(apk)
        key = play_key(info["cert"])
        messages.success(request, f"SyncUp {apk.version_name} is now on the TV page."
                         + ("" if key is None else " Signed with the Play key." if key else
                            " Note: it isn't signed with the Play key, so a TV can't later switch to the Play version "
                            "without uninstalling."))
    except ApkProblem as e:
        messages.error(request, str(e))
    finally:
        if tmp.exists():
            tmp.unlink()
    return redirect("mobile_tv_apk")


def replace_old(apk):
    """[apk] is the one on the TV page now; the one before it (file and all) is gone."""
    for old in TvApk.objects.exclude(pk=apk.pk):
        remove(old)
    TvApk.objects.filter(pk=apk.pk).update(is_current=True)


def remove(apk):
    try:
        (folder() / apk.file_name).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:  # in use right now (a download on Windows): the row still goes; the file is left behind
        logger.warning("TV APK file not removed: %s", e)
    apk.delete()


@superuser_required
@require_POST
def delete(request, apk_id):
    remove(get_object_or_404(TvApk, pk=apk_id))
    messages.success(request, "Removed. The TV page has nothing to download until you upload one.")
    return redirect("mobile_tv_apk")


# --------------------------------------------------------------------------- the public page
@require_GET
def install_page(request):
    apk = current()
    if apk and not (folder() / apk.file_name).exists():
        apk = None
    return render(request, "mobileapi/tv_install.html", {
        "apk": apk, "short": request.get_host() + "/tv",
        "play_url": f"https://play.google.com/store/apps/details?id={PACKAGE}",
    })


@require_http_methods(["GET", "HEAD"])
def download(request):
    """The current APK. Counted (a number only); a HEAD (download apps checking the size) isn't."""
    apk = current()
    path = folder() / apk.file_name if apk else None
    if not path or not path.exists():
        raise Http404("SyncUp for TV isn't available to download right now.")
    if request.method == "GET":
        TvApk.objects.filter(pk=apk.pk).update(downloads=F("downloads") + 1)
    r = FileResponse(open(path, "rb"), as_attachment=True, filename=f"SyncUp-{apk.version_name}.apk",
                     content_type="application/vnd.android.package-archive")
    r["Cache-Control"] = "no-store"
    return r


@require_GET
def latest(request):
    apk = current()
    if not apk:
        return JsonResponse({"available": False})
    return JsonResponse({"available": True, "version_name": apk.version_name, "version_code": apk.version_code,
                         "size": apk.size, "sha256": apk.sha256, "url": request.build_absolute_uri("/tv/SyncUp.apk")})
