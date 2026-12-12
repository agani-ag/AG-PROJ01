"""Token auth helpers for the mobile API (hand-rolled Bearer, no DRF)."""
import json
from functools import wraps

from django.http import JsonResponse
from django.utils import timezone

from .models import AppAuthToken


def json_body(request):
    """Parse a JSON request body; returns None on invalid JSON."""
    try:
        return json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return None


def _extract_bearer(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header.startswith("Bearer "):
        return header[7:].strip()
    return None


def app_token_required(view):
    """Require a valid `Authorization: Bearer <key>`; sets request.account/auth_token."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        key = _extract_bearer(request)
        if not key:
            return JsonResponse({"success": False, "message": "Authentication required"}, status=401)
        token = AppAuthToken.objects.select_related("account").filter(key=key).first()
        if not token or not token.is_valid or not token.account.is_active:
            return JsonResponse({"success": False, "message": "Invalid or expired token"}, status=401)
        # Throttle the last_used_at write: at most once/minute to avoid a DB write per request.
        now = timezone.now()
        if token.last_used_at is None or (now - token.last_used_at).total_seconds() > 60:
            token.last_used_at = now
            token.save(update_fields=["last_used_at"])
        request.account = token.account
        request.auth_token = token
        return view(request, *args, **kwargs)

    return wrapper

def app_token_or_talk_web(view):
    """[app_token_required], or a browser linked to Talk (talk_web.py, X-Talk-Web) whose Talk ID is an account's: it
    acts as that account, but ONLY on the views wearing this (the chat with admin = "SyncUp Support" in Talk on the
    web; user, 12 Dec 2026). Every other account view still needs the sign-in token."""
    token_view = app_token_required(view)

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        web = request.headers.get("X-Talk-Web")
        if _extract_bearer(request) or not web:
            return token_view(request, *args, **kwargs)
        from . import talk_web
        link = talk_web.active_link(web)
        if link is None:
            return JsonResponse({"success": False, "error": "This browser was logged out of Talk.", "web_logged_out": True},
                                status=401)
        account = link.user.account if link.user.account_id else None
        if account is None or not account.is_active:
            return JsonResponse({"success": False, "error": "Sign in on your phone to use this."}, status=403)
        talk_web.touch(link)
        request.account = account
        request.auth_token = None
        request.talk_web = link
        return view(request, *args, **kwargs)

    return wrapper
