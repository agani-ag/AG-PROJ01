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
        self.assertEqual(c["listen"], [f"acct:{a.id}", "all"])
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
        self.assertEqual(c["listen"], [f"dev:{dev.id}", "pesu:ABCD2345", "all"])
        self.assertEqual((c["sub"], c["dev"]), (f"dev:{dev.id}", dev.id))
        self.assertIn("pesu:*", c["pub"])
        self.assertNotIn("agents", c["pub"])
        # Banned, or Pesu switched off: no Pesu rooms.
        PesuUser.objects.filter(pk=user.pk).update(banned_at=timezone.now())
        c = decode(self.get({"HTTP_X_PESU_KEY": "ABCD2345.k", "HTTP_X_DEVICE_ID": "d1", "HTTP_X_DEVICE_SECRET": "s1"}).json()["ticket"])
        self.assertEqual(c["listen"], [f"dev:{dev.id}", "all"])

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
        self.assertEqual((c["sub"], c["listen"]), ("admin:boss", ["agents", "admin"]))
        self.assertIn("acct:*", c["pub"])
        self.assertIn("all", c["pub"])  # "who" on all: who's online
        self.assertEqual(c["join"], ["room:call-*"])  # a call's own room (support_calls.py), nothing else

    def test_a_forged_ticket_fails_the_check(self):
        t, _ = live.make_ticket("acct:1", ["acct:1"], secret="someone-else")
        with self.assertRaises(AssertionError):
            decode(t)


@override_settings(LIVE_URL="", LIVE_SECRET="")
class NotSetUpTests(TestCase):
    def test_no_relay(self):
        self.assertEqual(self.client.get("/app/v1/live/ticket").status_code, 503)
        self.assertEqual(self.client.get("/app/v1/config").json()["live_url"], "")


@override_settings(**LIVE)
class PublishTests(TestCase):
    """The server sends signals itself (settings changed, banners, report alerts) — signed like the Worker checks."""

    def setUp(self):
        from unittest import mock
        p = mock.patch("mobileapi.live.requests.post")
        self.post = p.start()
        self.addCleanup(p.stop)

    def sent(self):
        args, kwargs = self.post.call_args
        body = kwargs["data"].decode()
        expected = hmac.new(b"test-live-secret", body.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(kwargs["headers"]["X-Live-Signature"], expected)
        self.assertEqual(args[0], "https://live.example.workers.dev/publish")
        return json.loads(body)

    def test_publish_is_signed_and_best_effort(self):
        self.assertTrue(live.publish("all", {"kind": "config"}))
        m = self.sent()
        self.assertEqual((m["room"], m["data"]), ("all", {"kind": "config"}))
        self.assertAlmostEqual(m["ts"], time.time(), delta=5)
        self.post.side_effect = OSError("down")
        self.assertFalse(live.publish("all", {}))

    def admin(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456"))

    def test_admin_switches_tell_open_apps(self):
        self.admin()
        self.client.post("/mobile/pesu/save", {})
        self.assertEqual(self.sent()["data"], {"kind": "config"})
        self.post.reset_mock()
        self.client.post("/mobile/radio/save", {"radio_enabled": "on", "heartbeat": "15", "stale": "45"})
        self.assertEqual(self.sent()["data"], {"kind": "config"})

    def test_banner(self):
        self.admin()
        r = self.client.post("/mobile/live/banner", json.dumps({"title": "Hi", "text": "New things", "link": "https://x.example"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        m = self.sent()
        self.assertEqual((m["room"], m["data"]["kind"], m["data"]["title"]), ("all", "banner", "Hi"))
        self.assertEqual((m["data"]["style"], m["data"]["seconds"]), ("small", 5))  # the defaults
        self.client.post("/mobile/live/banner", json.dumps({"title": "Big", "style": "full", "seconds": 60}),
                         content_type="application/json")
        self.assertEqual((self.sent()["data"]["style"], self.sent()["data"]["seconds"]), ("full", 60))
        too_long = self.client.post("/mobile/live/banner", json.dumps({"title": "x", "seconds": 61}), content_type="application/json")
        self.assertEqual(too_long.status_code, 400)
        # A picture for the full-screen banner (https only; a small banner carries none).
        pic = "https://res.cloudinary.com/x/image/upload/banner.jpg"
        self.client.post("/mobile/live/banner", json.dumps({"title": "Pic", "style": "full", "image": pic}), content_type="application/json")
        self.assertEqual(self.sent()["data"]["image"], pic)
        self.client.post("/mobile/live/banner", json.dumps({"title": "Small", "image": pic}), content_type="application/json")
        self.assertEqual(self.sent()["data"]["image"], "")
        bad_pic = self.client.post("/mobile/live/banner", json.dumps({"title": "x", "style": "full", "image": "http://x/y.jpg"}),
                                   content_type="application/json")
        self.assertEqual(bad_pic.status_code, 400)
        bad = self.client.post("/mobile/live/banner", json.dumps({"title": "x", "link": "javascript:alert(1)"}),
                               content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.post("/mobile/live/banner", "{}", content_type="application/json").status_code, 400)

    def test_live_page_and_labels(self):
        self.admin()
        self.assertContains(self.client.get("/mobile/live"), "Banner, right now")
        a = AppAccount.objects.create(name="Asha", email="asha@example.org")
        d = AppDevice.objects.create(device_id="d1", fcm_token="t", device_model="Pixel 9", app_version="11")
        PesuUser.objects.create(code="ABCD2345", name="Kavi", adult_at=timezone.now())
        r = self.client.post("/mobile/live/labels", json.dumps({"people": [
            {"sub": f"acct:{a.id}", "dev": d.id}, {"sub": "pesu:ABCD2345", "dev": None}, {"sub": "dev:999", "dev": 999},
        ]}), content_type="application/json").json()
        rows = r["rows"]
        self.assertEqual(rows[0], {"who": "Asha", "account_id": a.id, "device": "Pixel 9", "version": "11", "device_id": d.id})
        self.assertEqual([x["who"] for x in rows[1:]], ["Signed out", "Talk ABCD-2345 · Kavi"])


@override_settings(**LIVE)
class ChatLiveTests(TestCase):
    """Chats over SyncUp Live (3 Dec 2026): the server sends each new message itself and read receipts, signed."""

    def setUp(self):
        from unittest import mock
        p = mock.patch("mobileapi.live.requests.post")
        self.post = p.start()
        self.post.return_value.status_code = 200
        self.addCleanup(p.stop)

    def bodies(self):
        return [json.loads(c.kwargs["data"].decode()) for c in self.post.call_args_list]

    def test_publish_many_is_one_call_and_falls_back_for_an_old_relay(self):
        self.assertTrue(live.publish_many([("acct:1", {"a": 1}), (None, {"skip": 1}), ("agents", {"b": 2})]))
        (m,) = self.bodies()
        self.assertEqual(m["items"], [{"room": "acct:1", "data": {"a": 1}}, {"room": "agents", "data": {"b": 2}}])
        self.post.reset_mock()
        self.post.return_value.status_code = 400  # a relay from before batches
        live.publish_many([("acct:1", {"a": 1}), ("agents", {"b": 2})])
        self.assertEqual([b.get("room") for b in self.bodies()], [None, "acct:1", "agents"])

    def test_a_huge_message_goes_without_itself(self):
        live.publish_many([("acct:1", {"kind": "chat", "msg": {"body": "x" * 70_000}})])
        self.assertEqual(self.bodies()[0]["items"][0]["data"], {"kind": "chat"})

    def test_new_chat_message_and_read_receipts(self):
        from .chat_views import mark_user_read
        from .models import AppChatMessage
        person = AppAccount.objects.create(name="Asha", email="asha@example.org")
        with self.captureOnCommitCallbacks(execute=True):
            msg = AppChatMessage.objects.create(account=person, sender="user", body="Hello", read_by_user=True)
        (m,) = self.bodies()
        rooms = {i["room"]: i["data"] for i in m["items"]}
        self.assertEqual(rooms[f"acct:{person.id}"]["msg"]["body"], "Hello")
        self.assertEqual((rooms["agents"]["account"], rooms["agents"]["msg"]["id"]), (person.id, msg.id))
        self.post.reset_mock()
        mark_user_read(person)  # support opened it: ✓✓ on the person's phone
        m = self.bodies()[0]
        self.assertEqual((m["room"], m["data"]), (f"acct:{person.id}", {"kind": "chat", "read": msg.id}))
        self.post.reset_mock()
        mark_user_read(person)  # nothing new read: nothing sent
        self.assertEqual(self.bodies(), [])

    def test_pesu_message_goes_to_both_sides_with_itself(self):
        from . import pesu
        from .models import PesuChat
        me_ = PesuUser.objects.create(adult_at=timezone.now(), name="Me")
        peer = PesuUser.objects.create(adult_at=timezone.now(), name="Peer")
        chat = PesuChat.objects.create(a=me_, b=peer)
        msg, refused = pesu._post(me_, chat, {"text": "vanakkam"})
        self.assertIsNone(refused)
        m = self.bodies()[0]
        rooms = {i["room"]: i["data"] for i in m["items"]}
        self.assertEqual((rooms[f"pesu:{peer.code}"]["msg"]["text"], rooms[f"pesu:{peer.code}"]["msg"]["mine"]), ("vanakkam", False))
        self.assertEqual((rooms[f"pesu:{me_.code}"]["what"], rooms[f"pesu:{me_.code}"]["msg"]["mine"]), ("sent", True))

    def test_chat_pushes_are_data_only_and_still_logged(self):
        from unittest import mock

        from . import fcm
        with mock.patch.object(fcm, "is_configured", return_value=True), \
                mock.patch.object(fcm, "send_silent", return_value=(1, 0)) as silent, \
                mock.patch.object(fcm, "send") as shown:
            r = fcm.push(["tok"], "New message from Admin", "Hello", source="chat", data={"type": "chat"}, silent=True)
        shown.assert_not_called()
        data = silent.call_args.args[1]
        self.assertEqual((data["type"], data["title"], data["body"]), ("chat", "New message from Admin", "Hello"))
        self.assertEqual(silent.call_args.kwargs["priority"], "high")
        self.assertEqual((r.status, r.log.source), ("sent", "chat"))  # still in the Push Log


@override_settings(**LIVE)
class AccountAboutLiveTests(TestCase):
    """The admin changes someone's date of birth (or gender): their open apps are told at once."""

    def setUp(self):
        from unittest import mock
        p = mock.patch("mobileapi.live.requests.post")
        self.post = p.start()
        self.post.return_value.status_code = 200
        self.addCleanup(p.stop)

    def test_date_of_birth_change_tells_the_accounts_phones(self):
        a = AppAccount.objects.create(name="Asha", email="asha@example.org")
        self.post.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            a.date_of_birth = date(1990, 1, 2)
            a.save()
        m = json.loads(self.post.call_args.kwargs["data"].decode())
        self.assertEqual((m["room"], m["data"]), (f"acct:{a.id}", {"kind": "sync", "what": "account"}))
        self.post.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            a.name = "Asha K"  # something else: nothing sent
            a.save()
        self.post.assert_not_called()
