"""Retire SyncHub (AG-PROJ03), once, on the server — user, 2 Dec 2026.

SyncHub's tools came in as General links whose external_id starts with "synchub:" (Hibiscus, J6, Pocket Money,
Games). Without SyncHub they'd keep showing on every phone, so this deletes them and forgets the page tokens their
website was given. Website-token push itself stays (kept for future use); only SyncHub's host is reset.

    python manage.py retire_synchub            # shows what would go
    python manage.py retire_synchub --apply    # does it
"""
from django.core.management.base import BaseCommand

from mobileapi import site_tokens
from mobileapi.models import AppLink, AppSiteToken


class Command(BaseCommand):
    help = "Delete SyncHub's General links and its website's page tokens (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Really delete (default: only show).")

    def handle(self, *args, **opts):
        links = list(AppLink.objects.filter(account__isnull=True, external_id__startswith="synchub:"))
        hosts = sorted({site_tokens.site_host(link.url) for link in links} - {""})
        tokens = AppSiteToken.objects.filter(host__in=hosts).count()
        for link in links:
            self.stdout.write(f"  link: {link.title} — {link.url}")
        self.stdout.write(f"{len(links)} SyncHub link(s); {tokens} page token(s) for {', '.join(hosts) or 'no website'}.")
        if not opts["apply"]:
            self.stdout.write("Nothing changed. Run again with --apply to delete them.")
            return
        for link in links:
            link.delete()
        gone = sum(site_tokens.reset_host(h) for h in hosts)
        self.stdout.write(self.style.SUCCESS(f"Deleted {len(links)} link(s) and {gone} page token(s)."))
