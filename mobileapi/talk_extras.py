"""Talk extras (user, 11 Dec 2026): replies, reactions, GIFs and the shared-upload check — the parts both chat kinds
use: 1:1 chats (PesuMessage) and People groups' chats (PesuGroupMessage). The views are in talk_more.py (forward,
search), pesu.py and talk_groups.py.

  * a reply keeps the id of the message it answers (reply_id). The quote is built when the reply is shown, so an
    edited original shows its new words; a deleted original says "deleted" (reply_gone), one removed by the
    clean-up says "unavailable";
  * a reaction is one emoji per person per message ("who" lists the reacting Talk IDs — the phone knows its own);
  * a forwarded message is an ordinary new message: no "Forwarded" mark (user, 11 Dec 2026). Its photo / video /
    voice / file is the same Cloudinary upload, so an upload is only deleted once no message uses it any more.
"""
from .models import PesuGroupMessage, PesuGroupReaction, PesuMessage, PesuReaction

QUOTE_TEXT = 160
MAX_EMOJI_BYTES = 32


def reaction_model(message_model):
    return PesuGroupReaction if message_model is PesuGroupMessage else PesuReaction


def clean_emoji(raw):
    """One emoji (it may be several code points: skin tones, flags, families, keycaps), or None."""
    e = str(raw or "").strip()
    if not e or len(e) > 16 or len(e.encode()) > MAX_EMOJI_BYTES:
        return None
    if all(c.isascii() for c in e):
        return None
    if any(c.isascii() and (c.isalpha() or c.isspace() or c in "<>&\"'`\\/") for c in e):
        return None
    return e


def reactions_for(message_model, ids):
    """{message id: [{"emoji", "who": [Talk IDs]}]} — emojis in the order they were first used."""
    out = {}
    ids = [i for i in ids if i]
    if not ids:
        return out
    rows = (reaction_model(message_model).objects.filter(message_id__in=ids).order_by("created_at", "id")
            .values_list("message_id", "emoji", "user__code"))
    for mid, emoji, code in rows:
        lst = out.setdefault(mid, [])
        for r in lst:
            if r["emoji"] == emoji:
                r["who"].append(code)
                break
        else:
            lst.append({"emoji": emoji, "who": [code]})
    return out


def originals_for(message_model, rows, **scope):
    """{reply_id: the original message} for the replies in [rows], within the same chat / group ([scope])."""
    ids = {m.reply_id for m in rows if getattr(m, "reply_id", None)}
    if not ids:
        return {}
    return {o.id: o for o in message_model.objects.filter(id__in=ids, **scope).select_related("sender")}


def context(message_model, rows, **scope):
    """What message_dict needs to show [rows]' quotes and reactions, in two queries."""
    return originals_for(message_model, rows, **scope), reactions_for(message_model, [m.id for m in rows])


def quote_dict(m, originals, viewer_id, name_of):
    """The quote shown in reply [m]: who wrote the original and one line of it — or {"gone"}."""
    if not m.reply_id:
        return None
    o = originals.get(m.reply_id)
    if o is None:
        return {"id": m.reply_id, "gone": m.reply_gone or "unavailable"}
    d = {"id": o.id, "mine": viewer_id is not None and o.sender_id == viewer_id, "code": o.sender.code,
         "name": name_of(o.sender), "text": o.text[:QUOTE_TEXT], "kind": o.media_kind, "gif": o.media_gif}
    if o.media_kind in ("image", "video"):
        d["url"] = o.media_url
    if o.media_kind == "file":
        d["file"] = o.media_name
    if o.media_kind in ("audio", "video") and o.media_seconds:
        d["seconds"] = o.media_seconds
    return d


def media_dict(m):
    if not m.media_url:
        return None
    return {"kind": m.media_kind, "url": m.media_url, "width": m.media_width, "height": m.media_height,
            "seconds": m.media_seconds, "name": m.media_name, "bytes": m.media_bytes, "gif": m.media_gif}


def copy_fields(m):
    """A message's words and upload, to send again (Forward): an ordinary new message, no mark."""
    return {"text": m.text, "media_kind": m.media_kind, "media_url": m.media_url, "media_public_id": m.media_public_id,
            "media_width": m.media_width, "media_height": m.media_height, "media_seconds": m.media_seconds,
            "media_name": m.media_name, "media_bytes": m.media_bytes, "media_gif": m.media_gif}


def still_used(public_ids, leaving_qs):
    """The uploads among [public_ids] that a message outside [leaving_qs] still shows (a forwarded copy)."""
    used = set()
    ids = list(public_ids)
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        for model in (PesuMessage, PesuGroupMessage):
            qs = model.objects.filter(media_public_id__in=chunk)
            if model is leaving_qs.model:
                qs = qs.exclude(pk__in=leaving_qs.values("pk"))
            used |= set(qs.values_list("media_public_id", flat=True))
    return used


def mark_reply_gone(message_model, message_id, **scope):
    """The original was deleted: its replies' quotes say so."""
    message_model.objects.filter(reply_id=message_id, **scope).update(reply_gone="deleted")
