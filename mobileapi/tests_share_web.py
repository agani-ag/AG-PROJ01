"""/share on the web (share_web.py; user, 1 Jan 2027): the page with and without a code, "Open in SyncUp" on a phone,
the relay ticket that opens file-sharing rooms and nothing else, its limits, and a file waiting with a code. The files
themselves never come here. Run: python manage.py test mobileapi.tests_share_web"""
import base64
import json
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from . import share_web
from .models import AppConfig, ShareDrop

LIVE = {"LIVE_URL": "wss://live.example.workers.dev/live", "LIVE_SECRET": "test-live-secret"}
ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/131 Mobile"


@override_settings(**LIVE)
class ShareWebCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def ticket(self, **h):
        return self.client.post("/share/api/ticket", "{}", content_type="application/json", **h)


class PageTests(ShareWebCase):
    def test_the_page_opens_for_anybody(self):
        for address in ("/share", "/share/"):
            r = self.client.get(address)
            self.assertEqual(r.status_code, 200, address)
            self.assertContains(r, 'data-code="" data-bad="0" data-on="1" data-app=""')
            for file in ("rtc/rtc.js", "rtc/qr.js", "share/p2p.js", "share/share.js", "share/share.css"):
                self.assertContains(r, file)
            self.assertContains(r, '<meta name="referrer" content="no-referrer">')   # the address may hold a code

    def test_a_code_in_the_address_joins(self):
        for typed in ("ABC234", "abc-234"):
            self.assertContains(self.client.get(f"/share/{typed}/"), 'data-code="ABC234" data-bad="0"')

    def test_a_wrong_code_says_so_and_is_never_put_in_the_page(self):
        for typed in ("ABC", "ABC10O", "%22%3E%3Cscript%3Ealert(1)"):
            r = self.client.get(f"/share/{typed}/")
            self.assertContains(r, 'data-code="" data-bad="1"')
            self.assertNotContains(r, "alert(1)")

    def test_a_phone_can_open_it_in_syncup(self):
        self.assertContains(self.client.get("/share/ABC234/", HTTP_USER_AGENT=ANDROID), 'data-app="syncup://p2p/ABC234"')
        self.assertContains(self.client.get("/share/ABC234/", HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0)"), 'data-app=""')
        self.assertContains(self.client.get("/share/", HTTP_USER_AGENT=ANDROID), 'data-app=""')

    @override_settings(LIVE_URL="", LIVE_SECRET="")
    def test_without_the_relay_it_is_off(self):
        self.assertContains(self.client.get("/share/"), 'data-on="0"')
        self.assertEqual(self.ticket().status_code, 503)


class TicketTests(ShareWebCase):
    def test_it_opens_file_rooms_only(self):
        r = self.ticket()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d["url"], LIVE["LIVE_URL"])
        body = d["ticket"].split(".")[0]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        self.assertEqual((claims["listen"], claims["join"], claims["pub"]), ([], ["room:p2p-*"], ["room:p2p-*"]))
        self.assertTrue(claims["sub"].startswith("web:"))
        self.assertLessEqual(claims["exp"] - timezone.now().timestamp(), share_web.TTL + 5)
        self.assertEqual(d["exp"], claims["exp"])
        self.assertEqual(self.client.get("/share/api/ticket").status_code, 405)

    def test_every_page_is_somebody_else(self):
        self.assertNotEqual(self.ticket().json()["ticket"], self.ticket().json()["ticket"])

    def test_one_address_cannot_ask_forever(self):
        with mock.patch.object(share_web, "TICKETS_PER_HOUR", 2):
            self.assertEqual([self.ticket().status_code for _ in range(3)], [200, 200, 429])


class WaitingFileTests(ShareWebCase):
    def waiting(self, **more):
        return ShareDrop.objects.create(**{
            "code": "ABC234", "resource_type": "image", "public_id": "syncup/drops/x/a", "name": "a.jpg", "size": 1234,
            "url": "https://res.cloudinary.com/demo/image/upload/v1/syncup/drops/x/a.jpg",
            "expires_at": timezone.now() + timedelta(hours=1), **more})

    def test_the_link_saves_the_file(self):
        self.waiting()
        self.assertEqual(self.client.get("/share/api/drop/abc-234").json(), {
            "name": "a.jpg", "size": 1234,
            "url": "https://res.cloudinary.com/demo/image/upload/fl_attachment/v1/syncup/drops/x/a.jpg"})
        self.assertEqual(ShareDrop.objects.get().downloads, 1)

    def test_other_files_are_saved_by_themselves(self):
        url = "https://res.cloudinary.com/demo/raw/upload/v1/syncup/drops/x/report.pdf"
        self.waiting(resource_type="raw", url=url)
        self.assertEqual(self.client.get("/share/api/drop/ABC234").json()["url"], url)

    def test_gone_wrong_and_too_many(self):
        self.waiting(expires_at=timezone.now() - timedelta(minutes=1))
        for code in ("ABC234", "ZZZZZZ", "nope"):
            self.assertEqual(self.client.get(f"/share/api/drop/{code}").status_code, 404)
        with mock.patch.object(share_web, "LOOKUPS_PER_HOUR", 3):
            self.assertEqual(self.client.get("/share/api/drop/ABC234").status_code, 429)


class SaveWorkerTests(ShareWebCase):
    def test_the_helper_is_served_under_share(self):
        """Its address decides what it may do: only /share/…, where big files become ordinary downloads."""
        r = self.client.get("/share/save-worker.js")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r["Content-Type"].startswith("text/javascript"))
        self.assertEqual(r["Cache-Control"], "no-cache")
        self.assertIn(b"Content-Disposition", r.content)

    def test_without_the_helper_that_address_gives_nothing(self):
        self.assertEqual(self.client.get("/share/save/abc123").status_code, 404)


class FrontPageTests(ShareWebCase):
    """The site's front page leads to Talk and Share (menu, buttons, footer), each only while it works."""
    TALK, SHARE = 'href="/talk"', 'href="/share"'

    def test_it_leads_to_both(self):
        r = self.client.get("/")
        self.assertContains(r, self.TALK, count=3)
        self.assertContains(r, self.SHARE, count=3)
        self.assertContains(r, "Open Talk")
        self.assertContains(r, "Open Share")

    def test_talk_switched_off(self):
        cfg = AppConfig.load()
        cfg.pesu_enabled = False
        cfg.save()
        r = self.client.get("/")
        self.assertNotContains(r, self.TALK)
        self.assertContains(r, self.SHARE, count=3)

    @override_settings(LIVE_URL="", LIVE_SECRET="")
    def test_without_the_relay_there_is_no_share(self):
        r = self.client.get("/")
        self.assertContains(r, self.TALK, count=3)
        self.assertNotContains(r, self.SHARE)
