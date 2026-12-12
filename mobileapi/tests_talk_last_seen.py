"""Talk "Last seen" (user, 12 Dec 2026): only the person using Talk — or SyncUp open on their phone (its heartbeat) —
moves it. What the phone does by itself in the background doesn't: the list and notification fetch when a message
arrives, battery reports, the Talk tile's count. No push or relay leaves the machine.
Run: python manage.py test mobileapi.tests_talk_last_seen"""
import json
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from .models import AppConfig, AppDevice, PesuUser
from .pesu import NOTICE_BEFORE
from .tests_pesu import PesuCase


class LastSeenTests(PesuCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        lv = mock.patch("mobileapi.talk_battery.live.publish_many", return_value=True)
        lv.start()
        self.addCleanup(lv.stop)
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, self.acc_b = self.signed_in("Bala")
        self.chat_id = self.start_chat(self.ha, self.b, "hi").json()["chat"]["id"]
        self.long_ago()

    def long_ago(self):
        """Bala last used Talk an hour ago."""
        self.hour_ago = timezone.now() - timedelta(hours=1)
        PesuUser.objects.filter(pk=self.b.pk).update(last_seen=self.hour_ago)

    def seen(self):
        return PesuUser.objects.get(pk=self.b.pk).last_seen

    def assertNotMoved(self):
        self.assertEqual(self.seen(), self.hour_ago)

    def assertMoved(self):
        self.assertGreater(self.seen(), timezone.now() - timedelta(seconds=30))

    def beat(self, dev, open_):
        return self.client.post("/app/v1/device/beat", json.dumps({"device_id": dev.device_id, "device_secret": dev.device_secret,
                                                                  "open": open_}), content_type="application/json")

    # ---- the phone in the pocket
    def test_a_message_arriving_doesnt_make_them_seen(self):
        self.call("post", f"pesu/chats/{self.chat_id}/send", {"text": "are you there?"}, self.ha)
        self.long_ago()
        # What Bala's phone does by itself: the list, then the chat's last few for the notification.
        self.assertEqual(self.call("get", "pesu/chats", None, self.hb).status_code, 200)
        r = self.call("get", f"pesu/chats/{self.chat_id}", {"before": NOTICE_BEFORE, "limit": 7}, self.hb)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertNotMoved()

    def test_battery_reports_and_the_talk_tile_dont_either(self):
        self.assertEqual(self.call("post", "pesu/battery", {"level": 50}, self.hb).status_code, 200)
        self.assertEqual(self.call("get", "pesu/me", None, self.hb).status_code, 200)
        self.assertEqual(self.call("get", "pesu/groups", None, self.hb).status_code, 200)
        self.assertNotMoved()

    def test_someone_opening_their_chat_doesnt_make_them_seen(self):
        with mock.patch("mobileapi.talk_battery.fcm.send_silent") as ping:
            self.call("get", f"pesu/chats/{self.chat_id}", None, self.ha)
        self.assertNotMoved()
        ping.assert_called_once()  # their phone was asked for its battery — and its answer doesn't count either
        self.call("post", "pesu/battery", {"level": 40}, self.hb)
        self.assertNotMoved()

    def test_the_heartbeat_of_a_closed_app_doesnt(self):
        dev = AppDevice.objects.get(account=self.acc_b)
        self.assertEqual(self.beat(dev, False).status_code, 200)
        self.assertNotMoved()

    # ---- the person using it
    def test_opening_the_chat_makes_them_seen(self):
        self.call("get", f"pesu/chats/{self.chat_id}", None, self.hb)
        self.assertMoved()

    def test_sending_makes_them_seen(self):
        self.call("post", f"pesu/chats/{self.chat_id}/send", {"text": "here"}, self.hb)
        self.assertMoved()

    def test_changing_their_settings_makes_them_seen(self):
        self.call("post", "pesu/me", {"battery_share": "on"}, self.hb)
        self.assertMoved()

    def test_syncup_open_on_their_phone_makes_them_seen(self):
        dev = AppDevice.objects.get(account=self.acc_b)
        self.assertEqual(self.beat(dev, True).status_code, 200)
        self.assertMoved()
        self.assertEqual(PesuUser.objects.get(pk=self.a.pk).last_seen <= timezone.now(), True)

    def test_syncup_open_on_a_signed_out_phone_moves_only_its_own_talk_id(self):
        h, user, dev = self.anon("Kavi")
        PesuUser.objects.filter(pk=user.pk).update(last_seen=self.hour_ago)
        self.beat(dev, True)
        self.assertGreater(PesuUser.objects.get(pk=user.pk).last_seen, timezone.now() - timedelta(seconds=30))
        self.assertNotMoved()  # Bala's untouched

    def test_the_heartbeat_writes_at_most_once_a_minute(self):
        dev = AppDevice.objects.get(account=self.acc_b)
        just = timezone.now() - timedelta(seconds=20)
        PesuUser.objects.filter(pk=self.b.pk).update(last_seen=just)
        self.beat(dev, True)
        self.assertEqual(self.seen(), just)
