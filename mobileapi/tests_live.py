"""SyncUp Live tickets (live.py): signed so the Cloudflare relay can check them alone, with the rooms each kind of
caller gets. Run: python manage.py test mobileapi.tests_live"""
import base64
import hashlib
import hmac
import json
import time
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from . import live
from .models import AppAccount, AppAuthToken, AppConfig, AppDevice, PesuUser
from django.utils import timezone

LIVE = dict(LIVE_URL="wss://live.example.workers.dev/live", LIVE_SECRET="test-live-secret")


def decode(ticket, secret="test-live-secret"):
    """What the Worker does: check the signature, read the claims."""
    body, sig = ticket.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    assert hmac.compare_digest(base64.urlsafe_b64decode(pad(sig)), expected), "bad signature"
    return json.loads(base64.urlsafe_b64decode(pad(body)))


@override_settings(**LIVE)
class TicketTests(TestCase):
    def account(self, name, agent=False):
        a = AppAccount.objects.create(name=name, email=f"{name.lower()}@example.org", admin_chat_mode=agent,
                                      date_of_birth=date(1990, 1, 1))
        return a, {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}

    def get(self, headers):
        return self.client.get("/app/v1/live/ticket", **headers)

    def test_signed_in_person(self):
        a, h = self.account("Asha")
        d = self.get(h).json()
        self.assertEqual(d["url"], LIVE["LIVE_URL"])
        c = decode(d["ticket"])
        self.assertEqual(c["sub"], f"acct:{a.id}")
        self.assertEqual(c["listen"], [f"acct:{a.id}"])
        self.assertEqual(sorted(c["pub"]), sorted(["room:*", f"acct:{a.id}", "agents"]))
        self.assertEqual(c["join"], ["room:*"])
        self.assertAlmostEqual(c["exp"], time.time() + live.TTL, delta=5)

    def test_agent_hears_agents_and_can_nudge_anyone(self):
        a, h = self.account("Sam", agent=True)
        c = decode(self.get(h).json()["ticket"])
        self.assertIn("agents", c["listen"])
        self.assertIn("acct:*", c["pub"])

    def test_pesu_and_device(self):
        dev = AppDevice.objects.create(device_id="d1", fcm_token="t", device_secret="s1")
        user = PesuUser.objects.create(code="ABCD2345", key_hash=PesuUser.hash_key("k"), adult_at=timezone.now())
        c = decode(self.get({"HTTP_X_PESU_KEY": "ABCD2345.k", "HTTP_X_DEVICE_ID": "d1", "HTTP_X_DEVICE_SECRET": "s1"}).json()["ticket"])
        self.assertEqual(c["listen"], ["pesu:ABCD2345", f"dev:{dev.id}"])
        self.assertIn("pesu:*", c["pub"])
        self.assertNotIn("agents", c["pub"])
        # Banned, or Pesu switched off: no Pesu rooms.
        PesuUser.objects.filter(pk=user.pk).update(banned_at=timezone.now())
        c = decode(self.get({"HTTP_X_PESU_KEY": "ABCD2345.k", "HTTP_X_DEVICE_ID": "d1", "HTTP_X_DEVICE_SECRET": "s1"}).json()["ticket"])
        self.assertEqual(c["listen"], [f"dev:{dev.id}"])

    def test_nobody_or_a_wrong_device_secret(self):
        AppDevice.objects.create(device_id="d1", fcm_token="t", device_secret="s1")
        self.assertEqual(self.get({}).status_code, 401)
        self.assertEqual(self.get({"HTTP_X_DEVICE_ID": "d1", "HTTP_X_DEVICE_SECRET": "nope"}).status_code, 401)

    def test_chat_switched_off_leaves_out_the_agents_room(self):
        cfg = AppConfig.load()
        cfg.chat_enabled = False
        cfg.save()
        _, h = self.account("Sam", agent=True)
        c = decode(self.get(h).json()["ticket"])
        self.assertNotIn("agents", c["listen"] + c["pub"])

    def test_config_tells_the_app_where(self):
        self.assertEqual(self.client.get("/app/v1/config").json()["live_url"], LIVE["LIVE_URL"])

    def test_console_ticket_for_admins_only(self):
        self.assertNotEqual(self.client.get("/mobile/live/ticket").status_code, 200)
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456"))
        c = decode(self.client.get("/mobile/live/ticket").json()["ticket"])
        self.assertEqual((c["sub"], c["listen"]), ("admin:boss", ["agents"]))
        self.assertIn("acct:*", c["pub"])

    def test_a_forged_ticket_fails_the_check(self):
        t, _ = live.make_ticket("acct:1", ["acct:1"], secret="someone-else")
        with self.assertRaises(AssertionError):
            decode(t)


@override_settings(LIVE_URL="", LIVE_SECRET="")
class NotSetUpTests(TestCase):
    def test_no_relay(self):
        self.assertEqual(self.client.get("/app/v1/live/ticket").status_code, 503)
        self.assertEqual(self.client.get("/app/v1/config").json()["live_url"], "")
