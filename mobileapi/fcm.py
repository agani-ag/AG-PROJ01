"""
Self-contained Firebase Cloud Messaging (v1) sender for the SyncUp app.

The SyncUp Firebase project (`syncup-f470b`) hosts both the existing app and the
new `com.agani.syncup` app, and a service account is per-project — so this reuses
the project's existing credentials (own code, no import of the other app's helper):

    FIREBASE_PROJECT_ID     e.g. "syncup-f470b"
    SERVICE_ACCOUNT_FILE    path to the service-account JSON (abs, or relative to BASE_DIR)
"""
import copy
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import NamedTuple

import requests
from requests.adapters import HTTPAdapter
from django.conf import settings

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"

# Max concurrent FCM HTTP calls per send(). A broadcast fans out across these instead of
# going one token at a time, so the cron endpoint responds fast and stays inside its budget.
MAX_SEND_WORKERS = 16

# OAuth tokens are valid ~1h; cache and reuse across sends in a run, refreshing a little early.
_token_cache = {"token": None, "expires_at": 0.0}

logger = logging.getLogger(__name__)


class FCMError(Exception):
    pass


# Friendly option keys → FCM v1 AndroidConfig. These only affect SYSTEM-rendered notifications
# (app backgrounded); when the app is foregrounded its own builder draws the notification. On
# Android 8+ sound/importance are governed by the app's notification channel, so those act as
# hints. `raw` is a dict deep-merged last as an escape hatch for any AndroidConfig field.
def _deep_merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def _vibrate_timings(text):
    """"0.25,0.25,0.5" → ["0.25s","0.25s","0.5s"] (FCM duration strings); [] if unparseable."""
    out = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(f"{float(part)}s")
        except ValueError:
            return []
    return out


def _light_settings(hex_color, on_ms, off_ms):
    """LED color (hex) + on/off durations → FCM light_settings block."""
    h = str(hex_color).lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    on = (int(on_ms) if on_ms else 1000) / 1000.0
    off = (int(off_ms) if off_ms else 1000) / 1000.0
    return {
        "color": {"red": r, "green": g, "blue": b, "alpha": 1.0},
        "light_on_duration": f"{on}s",
        "light_off_duration": f"{off}s",
    }


def build_android_config(opts):
    """Turn the Push form's option dict into an FCM `android` block, or return None if empty.

    Recognised keys (all optional):
      android-level:  priority ("high"/"normal"), ttl_seconds (int), collapse_tag (str),
                      restrict_package (bool → restricted_package_name), analytics_label (str)
      notification:   sound ("default"/"silent"), color (hex), notification_priority
                      ("min|low|default|high|max"), visibility ("private|public|secret"),
                      sticky (bool), local_only (bool), notification_count (int), ticker (str),
                      event_time (RFC3339 str), vibrate (str), led_color (hex) + led_on_ms/led_off_ms
      raw (dict):     deep-merged last — escape hatch for any other AndroidConfig field.
    """
    opts = {k: v for k, v in (opts or {}).items() if v not in (None, "", [])}
    if not opts:
        return None

    android = {}
    notif = {}

    # ---- android-level ----
    if opts.get("priority"):
        android["priority"] = str(opts["priority"]).upper()  # HIGH | NORMAL
    if opts.get("ttl_seconds") not in (None, ""):
        android["ttl"] = f"{int(opts['ttl_seconds'])}s"
    if opts.get("collapse_tag"):
        android["collapse_key"] = str(opts["collapse_tag"])
        notif["tag"] = str(opts["collapse_tag"])  # also replace the shown notification
    if opts.get("restrict_package"):
        android["restricted_package_name"] = "com.agani.syncup"
    if opts.get("analytics_label"):
        android["fcm_options"] = {"analytics_label": str(opts["analytics_label"])}

    # ---- notification-level ----
    sound = opts.get("sound")
    if sound == "default":
        notif["sound"] = "default"
        notif["default_sound"] = True
    elif sound == "silent":
        notif["default_sound"] = False

    if opts.get("color"):
        notif["color"] = str(opts["color"])
    if opts.get("notification_priority"):
        notif["notification_priority"] = "PRIORITY_" + str(opts["notification_priority"]).upper()
    if opts.get("visibility"):
        notif["visibility"] = str(opts["visibility"]).upper()  # PRIVATE | PUBLIC | SECRET
    if opts.get("channel_id"):
        # Routes the SYSTEM-rendered notification (app backgrounded/killed) to this channel, which
        # must exist in the app. Use a high-importance channel for a heads-up banner.
        notif["channel_id"] = str(opts["channel_id"])
    if opts.get("sticky"):
        notif["sticky"] = True
    if opts.get("local_only"):
        notif["local_only"] = True
    if opts.get("notification_count") not in (None, ""):
        notif["notification_count"] = int(opts["notification_count"])
    if opts.get("ticker"):
        notif["ticker"] = str(opts["ticker"])
    if opts.get("event_time"):
        notif["event_time"] = str(opts["event_time"])  # RFC3339, e.g. 2026-01-01T12:00:00Z
    if opts.get("vibrate"):
        timings = _vibrate_timings(opts["vibrate"])
        if timings:
            notif["default_vibrate_timings"] = False
            notif["vibrate_timings"] = timings
    if opts.get("led_color"):
        notif["light_settings"] = _light_settings(
            opts["led_color"], opts.get("led_on_ms"), opts.get("led_off_ms"),
        )

    if notif:
        android["notification"] = notif
    if isinstance(opts.get("raw"), dict):
        _deep_merge(android, opts["raw"])
    return android or None


def is_configured():
    return bool(
        getattr(settings, "FIREBASE_PROJECT_ID", None)
        and getattr(settings, "SERVICE_ACCOUNT_FILE", None)
    )


def _service_account_path():
    sa_file = getattr(settings, "SERVICE_ACCOUNT_FILE", None)
    if not sa_file:
        raise FCMError("SERVICE_ACCOUNT_FILE is not set")
    if not os.path.isabs(sa_file):
        sa_file = os.path.join(settings.BASE_DIR, sa_file)
    if not os.path.exists(sa_file):
        raise FCMError(f"Service-account file not found: {sa_file}")
    return sa_file


def _access_token():
    now = time.time()
    if _token_cache["token"] and now < _token_cache["expires_at"]:
        return _token_cache["token"]

    # Imported lazily so the app loads even if google-auth isn't installed yet.
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(
        _service_account_path(), scopes=[FCM_SCOPE]
    )
    creds.refresh(Request())
    # Refresh 10 min before the ~1h expiry so a long run never sends with a just-expired token.
    _token_cache["token"] = creds.token
    _token_cache["expires_at"] = now + 50 * 60
    return creds.token


def send(tokens, title, body, data=None, image=None, timeout=15, max_workers=MAX_SEND_WORKERS,
         android=None):
    """Send a notification to each FCM token. Returns (success_count, fail_count).

    `image` (an HTTPS URL) is attached to the notification so Android shows a big-picture
    notification — automatically when the app is backgrounded, and via the app when foregrounded.

    `android` is an optional FCM AndroidConfig block (build it with build_android_config) carrying
    priority/sound/color/collapse/ttl etc.; it only affects system-rendered (backgrounded) pushes.

    Sends fan out across a thread pool (`max_workers`) over one keep-alive HTTPS connection,
    so a broadcast to many devices completes in roughly len(tokens)/max_workers rounds instead
    of one token at a time. `timeout` is per token.
    """
    tokens = [t for t in (tokens or []) if t]
    if not tokens:
        return 0, 0

    project_id = getattr(settings, "FIREBASE_PROJECT_ID", None)
    if not project_id:
        raise FCMError("FIREBASE_PROJECT_ID is not set")

    access_token = _access_token()
    url = _SEND_URL.format(project_id=project_id)
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

    base_notification = {"title": title, "body": body}
    if image:
        base_notification["image"] = image
    str_data = {str(k): str(v) for k, v in data.items()} if data else None

    workers = max(1, min(max_workers, len(tokens)))
    # One pooled Session so the parallel workers reuse keep-alive connections to FCM instead of
    # each doing a fresh TCP+TLS handshake. urllib3's pool is thread-safe.
    session = requests.Session()
    session.mount("https://", HTTPAdapter(pool_connections=workers, pool_maxsize=workers))

    def _post(token):
        """Send to one token. Returns (ok: bool, dead_token or None)."""
        message = {"message": {"token": token, "notification": base_notification}}
        if str_data:
            message["message"]["data"] = str_data
        if android:
            message["message"]["android"] = android
        try:
            resp = session.post(url, headers=headers, data=json.dumps(message), timeout=timeout)
        except requests.RequestException:
            return False, None
        if resp.status_code == 200:
            return True, None
        # A stale/unregistered token → stop sending to it in future.
        dead = resp.status_code == 404 or "UNREGISTERED" in resp.text or "NOT_FOUND" in resp.text
        return False, (token if dead else None)

    success = 0
    fail = 0
    dead_tokens = []
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for ok, dead in pool.map(_post, tokens):
                if ok:
                    success += 1
                else:
                    fail += 1
                if dead:
                    dead_tokens.append(dead)
    finally:
        session.close()

    _deactivate_dead_tokens(dead_tokens)
    return success, fail


def send_silent(tokens, data, timeout=8, priority="normal", ttl=3600):
    """A data-only message (nothing shown on the phone) — e.g. {"type": "sync"} so a user's other
    phones fetch their changed to-dos. Not logged in the Push Log: the user never sees it. priority "high" for
    chat (Pesu): delivered at once even in Doze, so the phone can fetch and show the message. [ttl]: seconds Firebase
    keeps trying a phone that's off (a ringing call is worth nothing a minute later).
    Returns (success_count, fail_count)."""
    tokens = [t for t in (tokens or []) if t]
    if not tokens:
        return 0, 0
    project_id = getattr(settings, "FIREBASE_PROJECT_ID", None)
    if not project_id:
        raise FCMError("FIREBASE_PROJECT_ID is not set")
    url = _SEND_URL.format(project_id=project_id)
    headers = {"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"}
    str_data = {str(k): str(v) for k, v in data.items()}
    success = fail = 0
    dead = []
    with requests.Session() as session:
        for token in tokens:
            message = {"message": {"token": token, "data": str_data, "android": {"priority": priority, "ttl": f"{int(ttl)}s"}}}
            try:
                resp = session.post(url, headers=headers, data=json.dumps(message), timeout=timeout)
            except requests.RequestException:
                fail += 1
                continue
            if resp.status_code == 200:
                success += 1
            else:
                fail += 1
                if resp.status_code == 404 or "UNREGISTERED" in resp.text or "NOT_FOUND" in resp.text:
                    dead.append(token)
    _deactivate_dead_tokens(dead)
    return success, fail


# --------------------------------------------------------------------------- #
# Send + log — the one entry point every sender uses
# --------------------------------------------------------------------------- #
# Pushes the app lists on its Notifications page get a tray tag from their log id, so the app can
# take them off the phone's notification panel once they're read there (the launcher's badge
# number is the app's notifications in the panel). Chat and verification codes aren't listed.
UNLISTED_SOURCES = ("chat", "verification", "test")


def tray_tag(log_id):
    return f"syncup-log-{log_id}"


def with_tray_tag(android, log_id):
    """`android` (an FCM AndroidConfig dict, or None) with the notification shown under the log's tag."""
    tagged = copy.deepcopy(android) if android else {}
    tagged.setdefault("notification", {}).setdefault("tag", tray_tag(log_id))
    return tagged


class PushResult(NamedTuple):
    delivered: int      # devices that accepted the push
    failed: int         # devices FCM rejected
    status: str         # sent / partial / failed / no_devices / not_configured / error
    error: str          # the exception text when status is "error", else ""
    log: object         # the AppNotificationLog row (unsaved when save_log=False)


def push(tokens, title, body, *, source, account=None, partner=None, link=None, device=None, site="",
         data=None, image=None, android=None, timeout=15, log=None, save_log=True, log_body=None, silent=False):
    """Send a push and record it in AppNotificationLog (Mobile App → Push Log).

    Every sender in the project calls this instead of send(), so no push goes unlogged and a
    failure is visible rather than swallowed. Never raises: a Firebase or network failure comes
    back as status "error" with its message, and the caller decides whether to retry.

      log       fill in (and save) this existing unsaved row instead of creating a new one
      save_log  False returns the row unsaved, for callers that send from worker threads and
                bulk-create the rows afterwards, keeping the log writes on the request thread
      log_body  text to store in place of `body`, e.g. to keep one-time codes out of the log
      device    a signed-out phone the push is for (a website push by that phone's page token)
      site      the website that sent it with a page token
      silent    data only (title and body go as data): the app shows it itself, so it can take it off the
                panel once the message is read in the app (chat, 3 Dec 2026)

    A saved log row is written before sending, so the push carries its id as data "log_id": the
    app marks that notification read on its Notifications page when the push is tapped.
    """
    from .models import AppNotificationLog

    tokens = [t for t in (tokens or []) if t]
    delivered = failed = 0
    error = ""
    row = log if log is not None else AppNotificationLog()
    row.source = source
    row.account = account
    row.partner = partner
    row.link = link
    row.device = device
    row.site = (site or "")[:255]
    row.title = (title or "")[:200]
    row.body = body if log_body is None else log_body
    row.data = data or None
    row.image_url = image or None
    row.devices = len(tokens)
    send_data = data
    if save_log:
        try:
            row.save()
            send_data = dict(data or {}, log_id=row.pk)
            if source not in UNLISTED_SOURCES:
                android = with_tray_tag(android, row.pk)
        except Exception:  # noqa: BLE001 — still send; it just won't carry the id
            logger.exception("Could not record push in AppNotificationLog")

    if not is_configured():
        status = "not_configured"
    elif not tokens:
        status = "no_devices"
    else:
        try:
            if silent:
                delivered, failed = send_silent(tokens, dict(send_data or {}, title=title or "", body=body or ""),
                                                timeout=timeout, priority="high")
            else:
                delivered, failed = send(tokens, title, body, data=send_data, image=image,
                                         timeout=timeout, android=android)
            status = "sent" if not failed else ("partial" if delivered else "failed")
        except Exception as e:  # noqa: BLE001 — reported on the log row and to the caller
            status, error = "error", str(e)[:500]

    row.status = status
    row.success_count = delivered
    row.fail_count = failed
    row.error = error or None
    if save_log:
        try:
            row.save()
        except Exception:  # noqa: BLE001 — a logging hiccup must never undo a delivered push
            logger.exception("Could not record push in AppNotificationLog")
    return PushResult(delivered, failed, status, error, row)


# --------------------------------------------------------------------------- #
# Topic broadcasts — one FCM call reaches every install subscribed to the topic
# --------------------------------------------------------------------------- #
# The v6+ app subscribes every install to "all" (while SyncUp updates are on), plus "public" while
# signed out or "users" while signed in. v5 installs never subscribe, so the Push page also sends to
# their tokens directly.
TOPICS = {"everyone": "syncup_all", "signed_out": "syncup_public", "signed_in": "syncup_users"}
AUDIENCE_LABELS = {"everyone": "Everyone", "signed_out": "Signed out", "signed_in": "Signed in"}
UPDATES_CHANNEL = "syncup_updates"  # created by the v6 app ("SyncUp updates")


def send_topic(topic, title, body, data=None, image=None, android=None, timeout=15):
    """Send one message to an FCM topic. Returns True when FCM accepted it (delivery then happens
    to every subscribed install; FCM doesn't report per-device results for topics)."""
    project_id = getattr(settings, "FIREBASE_PROJECT_ID", None)
    if not project_id:
        raise FCMError("FIREBASE_PROJECT_ID is not set")
    notification = {"title": title, "body": body}
    if image:
        notification["image"] = image
    message = {"topic": topic, "notification": notification}
    if data:
        message["data"] = {str(k): str(v) for k, v in data.items()}
    if android:
        message["android"] = android
    resp = requests.post(
        _SEND_URL.format(project_id=project_id),
        headers={"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"},
        data=json.dumps({"message": message}), timeout=timeout,
    )
    if resp.status_code != 200:
        raise FCMError(f"Topic send failed ({resp.status_code}): {resp.text[:200]}")
    return True


def push_audience(audience, title, body, *, source, data=None, image=None, android=None,
                  direct_tokens=None, timeout=15):
    """Broadcast to an audience (everyone / signed_out / signed_in): one topic send for v6+ installs
    plus a direct send to `direct_tokens` (v5 installs). Logged as one row; the per-device counts
    cover only the direct part."""
    from .models import AppNotificationLog

    direct_tokens = [t for t in (direct_tokens or []) if t]
    delivered = failed = 0
    error = ""
    status = "sent"
    # Written first so the push carries its id ("log_id") for the app's Notifications page.
    row = AppNotificationLog(
        source=source, audience=audience, title=(title or "")[:200], body=body,
        data=data or None, image_url=image or None, devices=len(direct_tokens),
    )
    try:
        row.save()
        data = dict(data or {}, log_id=row.pk)
        android = with_tray_tag(android, row.pk)
    except Exception:  # noqa: BLE001
        logger.exception("Could not record push in AppNotificationLog")
    # v6+ installs: tag the message as a broadcast and show it on the app's "SyncUp updates"
    # channel unless the Push form picked a channel. (v5 installs, sent to directly, keep the
    # form's options as they are — they don't have that channel.)
    topic_data = dict(data or {}, audience=audience)
    topic_android = copy.deepcopy(android) if android else {}
    topic_android.setdefault("notification", {}).setdefault("channel_id", UPDATES_CHANNEL)
    if not is_configured():
        status = "not_configured"
    else:
        try:
            send_topic(TOPICS[audience], title, body, data=topic_data, image=image, android=topic_android,
                       timeout=timeout)
            if direct_tokens:
                delivered, failed = send(direct_tokens, title, body, data=data, image=image,
                                         timeout=timeout, android=android)
        except Exception as e:  # noqa: BLE001 — reported on the log row
            status, error = "error", str(e)[:500]
    row.status = status
    row.success_count = delivered
    row.fail_count = failed
    row.error = error or None
    try:
        row.save()
    except Exception:  # noqa: BLE001
        logger.exception("Could not record push in AppNotificationLog")
    return PushResult(delivered, failed, status, error, row)


def _deactivate_dead_tokens(tokens):
    """Mark devices whose FCM token was rejected as unregistered as inactive (best-effort)."""
    if not tokens:
        return
    try:
        from .models import AppDevice
        AppDevice.objects.filter(fcm_token__in=tokens).update(is_active=False)
    except Exception:
        pass
