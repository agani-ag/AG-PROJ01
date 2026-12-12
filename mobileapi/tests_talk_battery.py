"""Talk battery sharing (talk_battery.py; user, 12 Dec 2026): off until turned on, who can see it (People connections /
everyone I chat with), the fair swap, too old = not shown, live changes to the people who can see it, and the
"send a fresh one" push when someone opens the chat. No push or relay leaves the machine.
Run: python manage.py test mobileapi.tests_talk_battery"""
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from .models import AppConfig, PeopleConnection, PesuChat, PesuUser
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
    def test_off_by_default_and_nothing_is_kept_while_off(self):
        self.assertEqual(self.call("get", "pesu/me", None, self.ha).json()["me"]["battery_share"], "")
        self.assertEqual(self.report(self.ha, 76), {"ok": True, "kept": False})
        self.assertIsNone(PesuUser.objects.get(pk=self.a.pk).battery_level)

    def test_everyone_i_chat_with_sees_it_only_while_sharing_their_own(self):
        self.share(self.ha, "chats")
        self.report(self.ha, 76, charging=True)
        # Fair swap: Bala doesn't share — only the invite, never the level.
        self.assertEqual(self.seen_by(self.hb), {"hint": True})
        self.share(self.hb, "chats")
        got = self.seen_by(self.hb)
        self.assertEqual((got["level"], got["charging"]), (76, True))
        self.assertGreater(got["at_ms"], 0)

    def test_not_sharing_shows_nothing_at_all_not_even_the_invite(self):
        self.share(self.hb, "chats")
        self.assertIsNone(self.seen_by(self.hb))

    def test_a_request_not_yet_accepted_isnt_a_chat_for_battery(self):
        hc, c, _ = self.signed_in("Chitra")
        PesuUser.objects.filter(pk=c.pk).update(requests_first=True)
        chat = self.start_chat(self.ha, c, "hello").json()["chat"]
        self.share(self.ha, "chats")
        self.report(self.ha, 50)
        self.share(hc, "chats")
        r = self.call("get", f"pesu/chats/{chat['id']}", None, hc).json()
        self.assertIsNone(r["chat"]["peer_battery"])

    def test_people_connections_only(self):
        self.share(self.ha, "people")
        self.share(self.hb, "chats")
        self.report(self.ha, 40)
        self.assertIsNone(self.seen_by(self.hb))  # a Talk chat, but not connected in People
        PeopleConnection.objects.create(a=self.acc_b, b=self.acc_a, state="open", accepted_at=timezone.now())
        self.assertEqual(self.seen_by(self.hb)["level"], 40)

    def test_signed_out_cant_pick_people_connections(self):
        h, user, _ = self.anon("Kavi")
        self.assertEqual(self.share(h, "people")["battery_share"], "chats")

    def test_older_than_two_hours_isnt_shown(self):
        self.share(self.ha, "chats")
        self.share(self.hb, "chats")
        self.report(self.ha, 23)
        PesuUser.objects.filter(pk=self.a.pk).update(battery_at=timezone.now() - timedelta(hours=2, minutes=1))
        self.assertIsNone(self.seen_by(self.hb))

    def test_turning_it_off_forgets_the_level_at_once(self):
        self.share(self.ha, "chats")
        self.share(self.hb, "chats")
        self.report(self.ha, 90)
        self.share(self.ha, "")
        a = PesuUser.objects.get(pk=self.a.pk)
        self.assertEqual((a.battery_level, a.battery_at), (None, None))
        self.assertIsNone(self.seen_by(self.hb))

    def test_bad_levels_are_refused(self):
        self.share(self.ha, "chats")
        for bad in (101, -1, "lots", None):
            r = self.call("post", "pesu/battery", {"level": bad}, self.ha)
            self.assertEqual(r.status_code, 400, bad)


class LiveAndPingTests(BatteryCase):
    def test_a_change_goes_live_to_the_people_who_can_see_it_only(self):
        hc, c, _ = self.signed_in("Chitra")
        self.start_chat(self.ha, c, "hey")  # Chitra chats with Asha but doesn't share
        self.share(self.ha, "chats")
        self.share(self.hb, "chats")
        self.report(self.ha, 70)
        rooms = [room for room, _ in self.live.call_args[0][0]]
        self.assertEqual(rooms, [f"pesu:{self.b.code}"])
        data = self.live.call_args[0][0][0][1]
        self.assertEqual((data["what"], data["chat"], data["battery"]["level"]), ("battery", self.chat_id, 70))
        self.live.reset_mock()
        self.report(self.ha, 70)  # the same again: kept fresh, nobody told
        self.live.assert_not_called()

    def test_opening_the_chat_asks_their_phone_for_a_fresh_one_at_most_every_10_minutes(self):
        self.share(self.ha, "chats")
        self.share(self.hb, "chats")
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
        self.share(self.ha, "chats")
        self.share(self.hb, "chats")
        self.report(self.ha, 60)
        self.push.reset_mock()
        self.seen_by(self.hb)
        self.assertFalse([c for c in self.push.call_args_list if c[0][1] == {"type": "battery"}])
