"""Talk: Forward and Search (user, 11 Dec 2026) — across 1:1 chats and People groups' chats.

  POST pesu/forward {from: {chat: id} | {group: id}, message: id, to: [{chat: id} | {group: id}] (max 5)}
       → {sent: [{chat|group, message}], failed: [{chat|group, error}]}
       A forwarded message is an ordinary new message from me: no "Forwarded" mark, no hint where it came from
       (user, 11 Dec 2026). Its upload isn't sent again — the copy shows the same Cloudinary file.
  GET  pesu/search?q=  → {chats, groups, messages} (newest first; blocked people left out; the words aren't logged)
  GET  pesu/chats/<id>/search?q=  ·  GET pesu/groups/<id>/search?q=  → {ids: matching message ids, newest first}
"""
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import pesu, talk_extras, talk_groups
from .auth import json_body
from .models import PeopleMember, PesuChat, PesuGroupMessage, PesuMessage

FORWARD_MAX = 5
SEARCH_MIN = 2
SEARCH_MAX_LEN = 100
SEARCH_RESULTS = 50
IN_CHAT_RESULTS = 500


def _target(spec):
    """("chat" | "group", id) from {chat: id} / {group: id}, or (None, None)."""
    if not isinstance(spec, dict):
        return None, None
    for kind in ("chat", "group"):
        v = pesu._int(spec.get(kind))
        if v is not None:
            return kind, v
    return None, None


@csrf_exempt
@require_http_methods(["POST"])
@pesu.pesu_api()
def forward(request):
    me_ = request.pesu
    body = json_body(request) or {}
    kind, source_id = _target(body.get("from"))
    mid = pesu._int(body.get("message"))
    if kind is None or mid is None:
        return pesu._no("Pick a message to forward.", 400)
    if kind == "chat":
        chat = PesuChat.objects.filter(Q(a=me_) | Q(b=me_), pk=source_id).first()
        msg = PesuMessage.objects.filter(chat=chat, id=mid).filter(pesu.visible_to(me_)).filter(pesu.not_cleared(chat, me_)).first() if chat else None
    else:
        g, _, _, refused = talk_groups._gate(request, source_id)
        msg = None if refused else PesuGroupMessage.objects.filter(group=g, id=mid).first()
    if msg is None:
        return pesu._no("That message isn't there any more.", 404)
    targets, seen = [], set()
    for spec in body.get("to") or []:
        t = _target(spec)
        if t[0] is not None and t not in seen:
            seen.add(t)
            targets.append(t)
    if not targets:
        return pesu._no("Pick a chat to send it to.", 400)
    if len(targets) > FORWARD_MAX:
        return pesu._no(f"You can forward to {FORWARD_MAX} chats at a time.", 400)
    copied = talk_extras.copy_fields(msg)
    sent, failed = [], []
    for t_kind, t_id in targets:
        if t_kind == "chat":
            chat = PesuChat.objects.select_related("a", "b").filter(Q(a=me_) | Q(b=me_), pk=t_id).first()
            if chat is None:
                failed.append({"chat": t_id, "error": "That chat isn't there any more."})
                continue
            if chat.state != "open":
                failed.append({"chat": t_id, "error": "They haven't accepted your request yet."})
                continue
            new, refused = pesu._post(me_, chat, {}, copied=copied)
            if refused:
                failed.append({"chat": t_id, "error": _error(refused)})
            else:
                sent.append({"chat": t_id, "message": pesu.message_dict(new, me_)})
        else:
            g, gme, on, refused = talk_groups._gate(request, t_id)
            if refused:
                failed.append({"group": t_id, "error": _error(refused)})
                continue
            new, refused = talk_groups.post(g, gme, on, me_, {}, copied=copied)
            if refused:
                failed.append({"group": t_id, "error": _error(refused)})
            else:
                names = {m.account_id: n for m, n in on}
                sent.append({"group": t_id, "message": talk_groups.message_dict(new, gme.account_id, names)})
    return JsonResponse({"sent": sent, "failed": failed})


def _error(response):
    import json
    try:
        return json.loads(response.content).get("error") or "Couldn't send."
    except ValueError:
        return "Couldn't send."


def _query(request):
    q = " ".join(str(request.GET.get("q") or "").split())[:SEARCH_MAX_LEN]
    return q if len(q) >= SEARCH_MIN else ""


def _words(q):
    return Q(text__icontains=q) | Q(media_name__icontains=q)


def _my_chats(me_, blocked):
    """The chats on my list (as Talk → Chats shows them), without people I blocked."""
    return (PesuChat.objects.select_related("a", "b")
            .filter(Q(a=me_, a_hidden=False) | Q(b=me_, b_hidden=False, state__in=("open", "request")))
            .exclude(a_id__in=blocked).exclude(b_id__in=blocked))


def _my_groups(account):
    """[(group, my member row, members on Talk)] — the group chats I can open."""
    if account is None:
        return []
    out = []
    for me in PeopleMember.objects.filter(account=account).select_related("group"):
        on = talk_groups._on_talk(me.group)
        if len(on) >= talk_groups.MIN_ON_TALK and any(m.account_id == account.id for m, _ in on):
            out.append((me.group, me, on))
    return out


@require_http_methods(["GET"])
@pesu.pesu_api()
def search(request):
    me_, account = request.pesu, request.pesu_account
    q = _query(request)
    if not q:
        return JsonResponse({"chats": [], "groups": [], "messages": []})
    blocked = pesu._blocked_ids(me_)
    chats = list(_my_chats(me_, blocked).order_by("-last_at")[:300])
    # Locked chats (talk_lock) only once they're open on that phone or browser (?locked=1).
    if request.GET.get("locked") != "1":
        chats = [c for c in chats if not (c.a_locked if c.a_id == me_.id else c.b_locked)]
    code_q = pesu.clean_code(q) or q.replace("-", "").upper()
    chat_hits = []
    for c in chats:
        peer = c.peer(me_)
        if q.lower() in (peer.name or "").lower() or (len(code_q) >= 3 and code_q in peer.code):
            chat_hits.append(pesu.chat_dict(c, me_, None, 0, blocked))
    groups = _my_groups(account)
    group_hits = [{"id": g.id, "name": g.name, "icon": g.icon, "colour": g.colour, "on_talk": len(on)}
                  for g, _, on in groups if q.lower() in g.name.lower()]
    found = []
    by_chat = {c.id: c for c in chats}
    for m in (PesuMessage.objects.filter(chat_id__in=list(by_chat)).filter(_words(q)).filter(pesu.visible_to(me_))
              .order_by("-id")[:SEARCH_RESULTS]):
        c = by_chat[m.chat_id]
        if m.id <= getattr(c, f"{c.side(me_)}_cleared"):
            continue  # cleared from my side
        peer = c.peer(me_)
        found.append({"chat": c.id, "group": None, "title": peer.name or peer.shown_code, "id": m.id, "text": m.text,
                      "kind": m.media_kind, "name": m.media_name, "mine": m.sender_id == me_.id,
                      "from_name": "" if m.sender_id == me_.id else (peer.name or ""), "at_ms": pesu._ms(m.created_at)})
    by_group = {g.id: (g, on) for g, _, on in groups}
    if by_group:
        for m in (PesuGroupMessage.objects.filter(group_id__in=list(by_group)).filter(_words(q))
                  .exclude(sender_id__in=blocked).select_related("sender").order_by("-id")[:SEARCH_RESULTS]):
            g, on = by_group[m.group_id]
            names = {mm.account_id: n for mm, n in on}
            mine = account is not None and m.sender.account_id == account.id
            found.append({"chat": None, "group": g.id, "title": g.name, "id": m.id, "text": m.text,
                          "kind": m.media_kind, "name": m.media_name, "mine": mine,
                          "from_name": "" if mine else names.get(m.sender.account_id, ""),
                          "at_ms": pesu._ms(m.created_at)})
    found.sort(key=lambda r: -r["at_ms"])
    return JsonResponse({"chats": chat_hits, "groups": group_hits, "messages": found[:SEARCH_RESULTS]})


@require_http_methods(["GET"])
@pesu.pesu_api()
def chat_search(request, chat_id):
    chat = pesu._my_chat(request, chat_id)
    q = _query(request)
    if not q:
        return JsonResponse({"ids": []})
    ids = list(PesuMessage.objects.filter(chat=chat).filter(_words(q)).filter(pesu.visible_to(request.pesu))
               .filter(pesu.not_cleared(chat, request.pesu)).order_by("-id")
               .values_list("id", flat=True)[:IN_CHAT_RESULTS])
    return JsonResponse({"ids": ids})


@require_http_methods(["GET"])
@pesu.pesu_api()
def group_search(request, group_id):
    g, _, _, refused = talk_groups._gate(request, group_id)
    if refused:
        return refused
    q = _query(request)
    if not q:
        return JsonResponse({"ids": []})
    blocked = pesu._blocked_ids(request.pesu)
    ids = list(PesuGroupMessage.objects.filter(group=g).filter(_words(q)).exclude(sender_id__in=blocked)
               .order_by("-id").values_list("id", flat=True)[:IN_CHAT_RESULTS])
    return JsonResponse({"ids": ids})
