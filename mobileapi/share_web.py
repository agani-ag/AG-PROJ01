"""/share (user, 1 Jan 2027 — app release 16): files of any size straight between a computer's browser and a phone with
SyncUp (or another browser). "Mobile will send the files and in the web /share can pick the files."

  GET  share, share/, share/<code>/     the page (static/share: p2p.js, share.js); a code in the address joins it
  GET  share/save-worker.js             the page's helper that saves big files as ordinary downloads (its address decides
                                        what it may do: /share/ only)
  POST share/api/ticket                 a ticket for the relay, only for "room:p2p-*" rooms
  GET  share/api/drop/<code>            a file the app put up "with a code" (drops.py): its name, size and link

Nothing of these files comes here: the two devices meet in the relay room "room:p2p-<CODE>", the side that showed the
code allows the other, and the files go between the two (WebRTC). This server only gives out the tickets.
"""
import re
import secrets

from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import live
from .drops import clean_code
from .models import ShareDrop
from .talk_web import _ip, _limited

TTL = 15 * 60              # a page that stays open gets a new one by itself
TICKETS_PER_HOUR = 120     # per internet address (an office shares one)
LOOKUPS_PER_HOUR = 60


@require_GET
def page(request, code=""):
    """The page. A phone that opens it from the computer's QR gets "Open in SyncUp" too."""
    clean = clean_code(code)
    android = "Android" in request.META.get("HTTP_USER_AGENT", "")
    return render(request, "share/share.html", {
        "code": clean, "bad": bool(code) and not clean, "on": live.configured(),
        "app_url": f"syncup://p2p/{clean}" if clean and android else "",
        "play_url": "https://play.google.com/store/apps/details?id=com.agani.syncup"})


@require_GET
def save_worker(request):
    with open(finders.find("share/save-worker.js"), "rb") as f:
        return HttpResponse(f.read(), content_type="text/javascript; charset=utf-8", headers={"Cache-Control": "no-cache"})


@csrf_exempt
@require_POST
def ticket(request):
    if not live.configured():
        return JsonResponse({"error": "Sharing isn't available right now."}, status=503)
    if _limited(f"share:ticket:{_ip(request)}", TICKETS_PER_HOUR, 3600):
        return JsonResponse({"error": "Too many tries. Please wait a little."}, status=429)
    signed, claims = live.make_ticket("web:" + secrets.token_hex(8), [], ["room:p2p-*"], ["room:p2p-*"], ttl=TTL)
    return JsonResponse({"url": settings.LIVE_URL, "ticket": signed, "exp": claims["exp"]})


def _download(d):
    """Cloudinary's link that saves the file instead of showing it."""
    return re.sub(r"/(image|video)/upload/", r"/\1/upload/fl_attachment/", d.url, count=1)


@require_GET
def drop(request, code):
    if _limited(f"share:drop:{_ip(request)}", LOOKUPS_PER_HOUR, 3600):
        return JsonResponse({"error": "Too many tries. Please wait a little."}, status=429)
    d = ShareDrop.objects.filter(code=clean_code(code), expires_at__gt=timezone.now()).first()
    if d is None:
        return JsonResponse({"error": "Nobody is waiting with that code. Check it, and keep the other screen open."}, status=404)
    ShareDrop.objects.filter(pk=d.pk).update(downloads=d.downloads + 1)
    return JsonResponse({"name": d.name, "size": d.size, "url": _download(d)})
