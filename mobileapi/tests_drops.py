"""Share across the internet (drops.py): signed uploads by type, only real uploads into the drops folder, a code to
fetch it for a day, limits, cleanup; Pesu files; the portal's report alert. Made-up Cloudinary; nothing leaves.
Run: python manage.py test mobileapi.tests_drops"""
import json
from datetime import date, timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from . import drops, pesu
from .models import AppAccount, AppAuthToken, AppDevice, PesuChat, PesuMessage, PesuReport, PesuUser, ShareDrop
from .tests_cloud_api import CLOUD, cloudinary_result


@override_settings(**CLOUD, LIVE_URL="wss://live.example.workers.dev/live", LIVE_SECRET="s")
class DropTests(TestCase):
    def setUp(self):
        self.dev = AppDevice.objects.create(device_id="d1", fcm_token="t", device_secret="s1")
        self.h = {"HTTP_X_DEVICE_ID": "d1", "HTTP_X_DEVICE_SECRET": "s1"}
        d = mock.patch("mobileapi.drops.requests.delete")
        self.cloud_delete = d.start()
        self.addCleanup(d.stop)

    def post(self, url, body, h=None):
        return self.client.post("/app/v1/" + url, json.dumps(body), content_type="application/json", **(h or self.h))

    def upload(self, name="report.pdf", rt="raw"):
        return cloudinary_result(f"syncup/drops/abcd/{name}", resource_type=rt, bytes=12345)

    def test_sign_picks_the_type_and_keeps_a_files_name(self):
        pdf = self.post("drops/sign", {"name": "My report (final).pdf", "size": 1000, "mime": "application/pdf"}).json()
        self.assertTrue(pdf["url"].endswith("/raw/upload"))
        self.assertTrue(pdf["params"]["public_id"].startswith("syncup/drops/"))
        self.assertTrue(pdf["params"]["public_id"].endswith("/My_report_final_.pdf"))
        photo = self.post("drops/sign", {"name": "a.jpg", "size": 1000, "mime": "image/jpeg"}).json()
        self.assertEqual(photo["resource_type"], "image")
        self.assertEqual(self.post("drops/sign", {"name": "v.mp4", "size": 200 * 1024 * 1024, "mime": "video/mp4"}).status_code, 413)
        self.assertEqual(self.post("drops/sign", {"name": "a.jpg"}, h={"HTTP_X_NOBODY": "1"}).status_code, 401)

    def test_make_and_fetch_by_code(self):
        r = self.post("drops", {"result": self.upload(), "name": "report.pdf", "mime": "application/pdf"})
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d["name"], d["size"]), ("report.pdf", 12345))
        got = self.client.get(f"/app/v1/drops/{d['shown'].lower()}", **self.h).json()
        self.assertEqual(got["url"], d["url"])
        self.assertEqual(ShareDrop.objects.get().downloads, 1)
        self.assertEqual(self.client.get("/app/v1/drops/ZZZZZZ", **self.h).status_code, 404)

    def test_signed_in_works_too_and_only_real_uploads_count(self):
        a = AppAccount.objects.create(name="Asha", email="asha@example.org")
        bearer = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}
        self.assertEqual(self.post("drops", {"result": self.upload()}, h=bearer).status_code, 200)
        for bad in (cloudinary_result("syncup/chat/1/x", resource_type="raw"),          # another folder
                    {**self.upload(), "signature": "x"},
                    {**self.upload(), "secure_url": "https://evil.example/x.pdf"}):
            self.assertEqual(self.post("drops", {"result": bad}).status_code, 400)

    def test_old_drops_are_gone_and_cleaned_up(self):
        code = self.post("drops", {"result": self.upload()}).json()["code"]
        ShareDrop.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get(f"/app/v1/drops/{code}", **self.h).status_code, 404)
        stats = drops.cleanup()
        self.assertEqual(stats["drops"], 1)
        self.assertFalse(ShareDrop.objects.exists())
        self.assertIn("/resources/raw/upload", self.cloud_delete.call_args.args[0])

    def test_a_days_limit(self):
        for _ in range(drops.DROPS_PER_DAY):
            ShareDrop.objects.create(resource_type="raw", public_id="x", url="u", name="n", device=self.dev,
                                     expires_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.post("drops", {"result": self.upload()}).status_code, 429)


@override_settings(**CLOUD, LIVE_URL="wss://live.example.workers.dev/live", LIVE_SECRET="s")
class PesuFileAndAlertTests(TestCase):
    def setUp(self):
        p = mock.patch("mobileapi.pesu.fcm.send_silent", return_value=(1, 0))
        p.start()
        self.addCleanup(p.stop)
        lp = mock.patch("mobileapi.live.requests.post")
        self.live_post = lp.start()
        self.addCleanup(lp.stop)

    def person(self, name):
        a = AppAccount.objects.create(name=name, email=f"{name.lower()}@example.org", date_of_birth=date(1990, 1, 1))
        h = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}
        self.client.post("/app/v1/pesu/start", json.dumps({"terms": True}), content_type="application/json", **h)
        return PesuUser.objects.get(account=a), h

    def test_a_file_message_keeps_its_name_and_size(self):
        a, ha = self.person("Asha")
        b, _ = self.person("Bala")
        chat = PesuChat.objects.create(a=a, b=b)
        sign = self.client.post("/app/v1/pesu/media", json.dumps({"kind": "file", "name": "plan.pdf"}),
                                content_type="application/json", **ha).json()
        self.assertTrue(sign["url"].endswith("/raw/upload"))
        self.assertTrue(sign["params"]["public_id"].endswith("/plan.pdf"))
        result = cloudinary_result(f"syncup/pesu/{a.id}/abcd/plan.pdf", resource_type="raw", bytes=5000)
        r = self.client.post(f"/app/v1/pesu/chats/{chat.id}/send", json.dumps({"media": {"kind": "file", "result": result}}),
                             content_type="application/json", **ha)
        self.assertEqual(r.status_code, 200, r.content)
        media = r.json()["message"]["media"]
        self.assertEqual((media["kind"], media["name"], media["bytes"]), ("file", "plan.pdf", 5000))
        self.assertEqual(pesu._resource_type("file"), "raw")

    def test_a_report_alerts_the_portal(self):
        a, ha = self.person("Asha")
        b, _ = self.person("Bala")
        chat = PesuChat.objects.create(a=a, b=b)
        PesuMessage.objects.create(chat=chat, sender=b, text="spam")
        self.client.post(f"/app/v1/pesu/chats/{chat.id}/report", json.dumps({"reason": "spam"}),
                         content_type="application/json", **ha)
        body = json.loads(self.live_post.call_args.kwargs["data"].decode())
        self.assertEqual((body["room"], body["data"]["kind"], body["data"]["id"]), ("admin", "report", PesuReport.objects.get().id))


class GoPageTests(TestCase):
    """What a SyncUp QR code opens in any camera: the code and "Open in SyncUp"."""

    def test_go_pages(self):
        r = self.client.get("/go/decide/PBS7HK/")
        self.assertContains(r, "PBS-7HK")
        self.assertContains(r, "syncup://decide/PBS7HK")
        self.assertContains(self.client.get("/go/pesu/h3st4mdu/"), "SYNC-H3ST-4MDU")
        self.assertContains(self.client.get("/go/drop/ABCDEF/"), "A file for you")
        r = self.client.get("/go/group/abcdef/")
        self.assertContains(r, "SYNC-ABC-DEF")
        self.assertContains(r, "syncup://group/ABCDEF")
        self.assertEqual(self.client.get("/go/other/ABCDEF/").status_code, 404)
        self.assertEqual(self.client.get("/go/drop/ABC/").status_code, 404)


class AssetLinksTests(TestCase):
    """Android App Links: the app's fingerprints at /.well-known/assetlinks.json (none set = an empty list)."""

    def test_empty_without_fingerprints(self):
        with override_settings(APP_LINK_FINGERPRINTS=[]):
            self.assertEqual(self.client.get("/.well-known/assetlinks.json").json(), [])

    def test_lists_the_apps_fingerprints(self):
        fp = "AA:BB:CC"
        with override_settings(APP_LINK_FINGERPRINTS=[fp]):
            d = self.client.get("/.well-known/assetlinks.json").json()
        self.assertEqual(d[0]["target"]["package_name"], "com.agani.syncup")
        self.assertEqual(d[0]["target"]["sha256_cert_fingerprints"], [fp])
        self.assertIn("delegate_permission/common.handle_all_urls", d[0]["relation"])
