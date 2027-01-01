"""Console → Pesu: the switch, a few counts, and the reports. The admin reads ONLY reported chats (user, 2 Dec 2026):
a report's snapshot (its last messages when reported) and, while the chat still exists, that chat's latest messages.
Actions: dismiss, ban the reported person (their ID and their phone), lift a ban, delete the chat."""
from datetime import datetime, timedelta

from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import pesu
from .admin_views import superuser_required
from .models import AppConfig, PesuChat, PesuMessage, PesuReport, PesuUser


@superuser_required
def home(request):
    now = timezone.now()
    day = now - timedelta(days=1)
    counts = PesuUser.objects.aggregate(
        people=Count("id"), signed_in=Count("id", filter=Q(account__isnull=False)),
        active=Count("id", filter=Q(last_seen__gte=day)), banned=Count("id", filter=Q(banned_at__isnull=False)),
    )
    counts["chats"] = PesuChat.objects.count()
    counts["messages_day"] = PesuMessage.objects.filter(created_at__gte=day).count()
    open_reports = list(PesuReport.objects.filter(status="open").order_by("created_at")[:200])
    handled = list(PesuReport.objects.exclude(status="open").order_by("-handled_at")[:50])
    return render(request, "mobileapi/pesu.html", {
        "cfg": AppConfig.load(), "counts": counts, "open_reports": open_reports, "handled": handled,
    })


@superuser_required
@require_POST
def save(request):
    cfg = AppConfig.load()
    cfg.pesu_enabled = request.POST.get("pesu_enabled") == "on"
    cfg.talk_calls_enabled = request.POST.get("talk_calls_enabled") == "on"
    cfg.save(update_fields=["pesu_enabled", "talk_calls_enabled", "updated_at"])
    from . import live
    live.config_changed()  # open apps show or hide Pesu at once
    messages.success(request, "Talk is on." if cfg.pesu_enabled else "Talk is off.")
    return redirect("mobile_pesu")


def _row(m, report):
    try:
        at = datetime.fromisoformat(m.get("at") or "")
    except ValueError:
        at = None
    return {"from_reported": m.get("from") == report.who_code, "text": m.get("text") or "", "kind": m.get("kind") or "",
            "url": m.get("url") or "", "at": at}


@superuser_required
def report_detail(request, report_id):
    report = get_object_or_404(PesuReport, pk=report_id)
    live = []
    if report.chat_id:
        live = [_row(m, report) for m in pesu.snapshot(report.chat, limit=100)]
    who = report.who
    others = PesuReport.objects.filter(who_code=report.who_code).exclude(pk=report.pk).count() if report.who_code else 0
    return render(request, "mobileapi/pesu_report.html", {
        "report": report, "who": who, "others": others,
        "snapshot": [_row(m, report) for m in report.snapshot or []], "live": live,
        "shown_who": f"{report.who_code[:4]}-{report.who_code[4:]}" if report.who_code else "—",
        "shown_by": f"{report.by_code[:4]}-{report.by_code[4:]}" if report.by_code else "—",
    })


@superuser_required
@require_POST
def report_action(request, report_id):
    report = get_object_or_404(PesuReport, pk=report_id)
    action = request.POST.get("action")
    who = report.who
    now = timezone.now()
    handler = request.user.get_username()
    if action == "dismiss":
        report.status, report.handled_at, report.handled_by = "dismissed", now, handler
        report.save(update_fields=["status", "handled_at", "handled_by"])
        messages.success(request, "Report dismissed.")
    elif action == "ban":
        if who is not None:
            reason = (request.POST.get("reason") or report.get_reason_display())[:200]
            PesuUser.objects.filter(pk=who.pk).update(banned_at=now, ban_reason=reason)
        # Every open report about this person is settled by the ban.
        PesuReport.objects.filter(who_code=report.who_code, status="open").update(
            status="banned", handled_at=now, handled_by=handler)
        messages.success(request, "Banned. Their ID can't send or start chats, on this phone or a new ID.")
    elif action == "unban":
        if who is not None:
            PesuUser.objects.filter(pk=who.pk).update(banned_at=None, ban_reason="")
        messages.success(request, "Ban lifted.")
    elif action == "delete_chat":
        if report.chat_id:
            chat = report.chat
            report.chat = None
            report.save(update_fields=["chat"])
            pesu.delete_media(PesuMessage.objects.filter(chat=chat))
            chat.delete()
            messages.success(request, "Chat deleted. The report keeps its snapshot.")
    return redirect("mobile_pesu_report", report_id=report.pk)
