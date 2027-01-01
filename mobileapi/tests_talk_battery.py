"""Talk battery sharing (talk_battery.py; user, 12 Dec 2026): ON for everyone by default (they can turn it off), seen by
the people they have an open chat with — no "who can see" choice and no fair swap; an old one goes with its time; live changes to
those people; the "send a fresh one" push when someone opens the chat. No push or relay leaves the machine.
Run: python manage.py test mobileapi.tests_talk_battery"""
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from .models import AppConfig, PesuChat, PesuUser
from .tests_pesu import PesuCase


class BatteryCase(PesuCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        lv = mock.patch("mobileapi.talk_battery.live.publish_many", return_value=True)
        self.live = lv.start()
        self.addCleanup(lv.stop)
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, self.acc_b = self.signed_in("Bala")
        r = self.start_chat(self.ha, self.b, "hi")
        self.chat_id = r.json()["chat"]["id"]
        self.assertEqual(PesuChat.objects.get(pk=self.chat_id).state, "open")

    def share(self, h, who):
        r = self.call("post", "pesu/me", {"battery_share": who}, h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["me"]

    def report(self, h, level, charging=False):
        r = self.call("post", "pesu/battery", {"level": level, "charging": charging}, h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def seen_by(self, h, **params):
        """The peer's battery as the chat's header gets it."""
        r = self.call("get", f"pesu/chats/{self.chat_id}", params, h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["chat"]["peer_battery"]


class SharingTests(BatteryCase):
    def test_on_by_default_for_everyone_and_seen_by_the_people_i_chat_with(self):
        self.assertEqual(self.call("get", "pesu/me", None, self.ha).json()["me"]["battery_share"], "on")
        self.share(self.hb, "off")  # Bala's own choice doesn't matter for seeing Asha's (no fair swap)
        self.report(self.ha, 76, charging=True)
        got = self.seen_by(self.hb)
        self.assertEqual((got["level"], got["charging"]), (76, True))
        self.assertGreater(got["at_ms"], 0)

    def test_signed_out_talk_ids_share_too(self):
        h, user, _ = self.anon("Kavi")
        self.assertEqual(self.call("get", "pesu/me", None, h).json()["me"]["battery_share"], "on")

    def test_a_request_not_yet_accepted_isnt_a_chat_for_battery(self):
        hc, c, _ = self.signed_in("Chitra")
        PesuUser.objects.filter(pk=c.pk).update(requests_first=True)
        chat = self.start_chat(self.ha, c, "hello").json()["chat"]
        self.report(self.ha, 50)
        r = self.call("get", f"pesu/chats/{chat['id']}", None, hc).json()
        self.assertIsNone(r["chat"]["peer_battery"])

    def test_an_old_level_is_sent_with_its_time(self):
        """The apps grey one older than 2 hours and say how old it is (release 15 and older show nothing)."""
        self.report(self.ha, 23)
        at = timezone.now() - timedelta(days=5)
        PesuUser.objects.filter(pk=self.a.pk).update(battery_at=at)
        got = self.seen_by(self.hb)
        self.assertEqual((got["level"], got["at_ms"]), (23, int(at.timestamp() * 1000)))

    def test_turning_it_off_forgets_the_level_and_keeps_nothing_new(self):
        self.report(self.ha, 90)
        self.assertEqual(self.share(self.ha, "off")["battery_share"], "off")
        a = PesuUser.objects.get(pk=self.a.pk)
        self.assertEqual((a.battery_level, a.battery_at), (None, None))
        self.assertIsNone(self.seen_by(self.hb))
        self.assertEqual(self.report(self.ha, 80), {"ok": True, "kept": False})
        self.assertEqual(self.share(self.ha, "on")["battery_share"], "on")

    def test_bad_levels_are_refused(self):
        for bad in (101, -1, "lots", None):
            r = self.call("post", "pesu/battery", {"level": bad}, self.ha)
            self.assertEqual(r.status_code, 400, bad)


class LiveAndPingTests(BatteryCase):
    def test_a_change_goes_live_to_the_people_who_can_see_it_only(self):
        hc, c, _ = self.signed_in("Chitra")
        PesuUser.objects.filter(pk=c.pk).update(requests_first=True)
        self.start_chat(self.ha, c, "hey")  # a request Chitra hasn't accepted: not a chat for battery
        self.report(self.ha, 70)
        rooms = [room for room, _ in self.live.call_args[0][0]]
        self.assertEqual(rooms, [f"pesu:{self.b.code}"])
        data = self.live.call_args[0][0][0][1]
        self.assertEqual((data["what"], data["chat"], data["battery"]["level"]), ("battery", self.chat_id, 70))
        self.live.reset_mock()
        self.report(self.ha, 70)  # the same again: kept fresh, nobody told
        self.live.assert_not_called()

    def test_opening_the_chat_asks_their_phone_for_a_fresh_one_at_most_every_10_minutes(self):
        self.report(self.ha, 60)
        PesuUser.objects.filter(pk=self.a.pk).update(battery_at=timezone.now() - timedelta(minutes=11))
        self.push.reset_mock()
        self.seen_by(self.hb)
        pings = [c for c in self.push.call_args_list if c[0][1] == {"type": "battery"}]
        self.assertEqual(len(pings), 1)
        self.seen_by(self.hb)  # again at once: no second push
        self.seen_by(self.hb, after=0)  # a poll isn't opening the chat
        pings = [c for c in self.push.call_args_list if c[0][1] == {"type": "battery"}]
        self.assertEqual(len(pings), 1)

    def test_a_fresh_level_needs_no_push(self):
        self.report(self.ha, 60)
        self.push.reset_mock()
        self.seen_by(self.hb)
        self.assertFalse([c for c in self.push.call_args_list if c[0][1] == {"type": "battery"}])
