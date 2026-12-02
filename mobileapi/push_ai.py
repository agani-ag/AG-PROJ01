"""Push and Reminders pages → "Write with AI" (user, 2 Dec 2026): the admin says what the notification is about; OpenAI suggests three
titles + messages; one click fills the form. Admins only.

Kept small and cheap (user: "use a small model, fewer tokens"): OPENAI_MODEL (default gpt-6-luna), a short prompt,
no reasoning ("reasoning_effort": "none"), at most 400 output tokens. The key stays on this server
(settings.OPENAI_API_KEY from .env); PythonAnywhere's allowlist has api.openai.com. A notification with a big
picture gets a much shorter message: Android shows about one line under the picture.
"""
import json
import logging
import random
import re

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from syncup.views.auth import superuser_required

logger = logging.getLogger(__name__)

URL = "https://api.openai.com/v1/chat/completions"
TONES = {"friendly": "friendly and warm", "exciting": "exciting and upbeat", "festive": "festive and celebratory",
         "professional": "clear and professional", "urgent": "urgent but polite"}
LANGUAGES = {"english": "English", "tamil": "Tamil (Tamil script)",
             "tanglish": "Tamil written in English letters (Tanglish)", "hindi": "Hindi (Devanagari)"}
PER_10_MIN = 30  # suggestions an admin can ask for in 10 minutes

# "Random" on the push page (user, 2 Dec 2026): good messages for users with nothing typed — a different idea each
# press. Only features every user has (Cloud is per account, so it's left out), each described here so the AI can't
# promise more than SyncUp does.
FEATURE_TIPS = [
    ("SyncUp Share", "send photos and files to a phone nearby, with no internet needed"),
    ("Music", "play the songs saved on their phone, with a live wave when they tap the cover"),
    ("Radio Party", "play the same music in sync on friends' phones nearby"),
    ("Group", "link up to 8 phones nearby for music, videos, walkie-talkie and sharing"),
    ("Calendar & To-do", "plan their day and get a reminder at the right time"),
    ("Water", "track the water they drink, with gentle reminders"),
    ("Forest", "watch their own little forest grow a tree for every day of the month"),
    ("Shopping list", "keep a shopping list in sync and split the bill"),
    ("Decide", "flip a coin, spin a wheel or ask yes or no when they can't choose"),
    ("Walkie Talkie", "talk to phones nearby, like a walkie-talkie"),
    ("Ad blocker", "browse with fewer ads, with one switch in SyncUp's browser"),
    ("Incognito", "browse privately; everything is wiped when they close it"),
    ("Sensors", "use their phone as a magnifier, colour picker, network speed test and more"),
]


def random_theme(now=None):
    """(label shown to the admin, what to write about) — one idea picked at random."""
    now = timezone.localtime(now) if now else timezone.localtime()
    h = now.hour
    part = "morning" if 5 <= h < 12 else "afternoon" if h < 17 else "evening" if h < 22 else "night"
    day, month = now.strftime("%A"), now.strftime("%B")
    feature, does = random.choice(FEATURE_TIPS)
    themes = [
        ("Greeting", f"a warm good {part} greeting to SyncUp users (it is {day} {part})"),
        ("Thought for the day", "a short positive thought or bit of motivation for the day"),
        ("Wellness nudge", "a gentle wellness nudge: drink some water, stretch or take a short break"),
        (f"Tip: {feature}", f"a tip inviting users to try SyncUp's {feature}, which lets them {does}. "
                            "Describe it only like that."),
        (f"{day} feeling", f"a cheerful message that suits a {day}"
                           + (", with the weekend here or close" if day in ("Friday", "Saturday", "Sunday") else "")),
        ("Thank you", "a short, sincere thank-you to users for using SyncUp"),
        (f"{month} mood", f"a light seasonal message for {month}, without naming any festival or date"),
    ]
    return random.choice(themes)


def configured():
    return bool(getattr(settings, "OPENAI_API_KEY", ""))


def limits(with_image):
    """(title, message) lengths that show in full: under a big picture Android shows about one line."""
    return (40, 60) if with_image else (50, 140)


def prompt(about, tone, language, emojis, with_image, draft_title="", draft_body="", kind="push"):
    t, m = limits(with_image)
    what = "reminder notifications (sent at a set time)" if kind == "reminder" else "push notifications"
    rules = (
        f"Write 3 different {what} for SyncUp, an Android app. Tone: {TONES.get(tone, TONES['friendly'])}. "
        f"Language: {LANGUAGES.get(language, 'English')}. Title at most {t} characters, message at most {m} characters"
        + (" (the notification shows a big picture, so keep the message to one short line)" if with_image else "")
        + ". " + ("One fitting emoji at most per title or message. " if emojis else "No emojis. ")
        + "No hashtags, no links, no quotes. Never invent prices, dates or offers not given. "
        'Reply only with JSON: {"options":[{"title":"","message":""}]}'
    )
    user = f"About: {about}"
    if draft_title or draft_body:
        user += f"\nCurrent draft: {draft_title} — {draft_body}"
    return [{"role": "system", "content": rules}, {"role": "user", "content": user}]


def ask_openai(messages):
    """The model's text. Tries the small, cheap way first (JSON mode, no reasoning, short); if this model doesn't
    take one of those options (HTTP 400), asks once more with just the model and the messages."""
    headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}
    model = getattr(settings, "OPENAI_MODEL", "") or "gpt-6-luna"
    lean = {"model": model, "messages": messages, "response_format": {"type": "json_object"},
            "reasoning_effort": "none", "max_completion_tokens": 400}
    r = requests.post(URL, json=lean, headers=headers, timeout=(5, 30))
    if r.status_code == 400:
        logger.info("OpenAI refused the lean request (%s); asking plainly", r.text[:200])
        r = requests.post(URL, json={"model": model, "messages": messages}, headers=headers, timeout=(5, 30))
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"] or ""


def parse_options(text):
    """Up to 3 {"title", "message"} from the model's reply (JSON, maybe inside a code fence)."""
    m = re.search(r"\{.*\}", text or "", re.S)
    data = json.loads(m.group(0)) if m else {}
    out = []
    for o in data.get("options") or []:
        if not isinstance(o, dict):
            continue
        title = " ".join(str(o.get("title") or "").split())[:200]
        message = " ".join(str(o.get("message") or "").split())[:1000]
        if title and message:
            out.append({"title": title, "message": message})
    return out[:3]


def _no(message, status):
    return JsonResponse({"error": message}, status=status)


@superuser_required
@require_POST
def suggest(request):
    """POST {"kind": "push" | "reminder", "about", "tone", "language", "emojis", "image", "draft_title", "draft_body"} →
    {"options": [{"title", "message"}, …], "limits": {"title": n, "message": n}}.
    {"random": true}: nothing typed is used — a random idea (random_theme), named in "theme"."""
    if not configured():
        return _no("AI isn't set up: add OPENAI_API_KEY to the server's .env.", 503)
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        body = {}
    about = str(body.get("about") or "").strip()[:600]
    draft_title = str(body.get("draft_title") or "").strip()[:200]
    draft_body = str(body.get("draft_body") or "").strip()[:600]
    theme = ""
    if body.get("random"):
        theme, idea = random_theme()
        about = f"{idea}. Make it worth opening for everyday users."
        draft_title = draft_body = ""
    elif not about and not (draft_title or draft_body):
        return _no("Say what the notification is about.", 400)
    key = f"push_ai:{request.user.pk}"
    cache.add(key, 0, 600)
    try:
        asked = cache.incr(key)
    except ValueError:  # the count just expired
        cache.set(key, 1, 600)
        asked = 1
    if asked > PER_10_MIN:
        return _no("That's a lot of suggestions — please wait a few minutes.", 429)
    with_image = bool(body.get("image"))
    try:
        text = ask_openai(prompt(about or draft_title, str(body.get("tone") or ""), str(body.get("language") or ""),
                                 bool(body.get("emojis", True)), with_image, draft_title, draft_body,
                                 "reminder" if body.get("kind") == "reminder" else "push"))
        options = parse_options(text)
    except requests.RequestException as e:
        logger.warning("OpenAI request failed: %s", e)
        return _no("Couldn't reach the AI just now. Please try again.", 502)
    except (ValueError, KeyError, IndexError, TypeError) as e:
        logger.warning("OpenAI answer not understood: %s", e)
        options = []
    if not options:
        return _no("The AI's answer wasn't usable. Please try again.", 502)
    t, m = limits(with_image)
    return JsonResponse({"options": options, "limits": {"title": t, "message": m}, "theme": theme})
