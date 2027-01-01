"""Calls with SyncUp Support (support_calls.py; user, 1 Jan 2027): the person, two support agents and the admin portal —
who may call, who rings, one answer wins, declining as one of several, the line in the chat, and calls left open.
Nothing leaves the machine. Run: python manage.py test mobileapi.tests_support_calls"""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.utils import timezone

from . import support_calls
from .models import AppAccount, AppChatMessage, AppConfig, AppDevice, PesuUser, SupportCall, TalkWebLink
from .talk_web import hash_token
from .tests_chat_api import ChatApiCase

LIVE = {"LIVE_URL": "wss://live.example.workers.dev/live", "LIVE_SECRET": "test-live-secret"}


@override_settings(**LIVE)
class SupportCallCase(ChatApiCase):
    def setUp(self):
        super().setUp()
        for name, target in (("told", "mobileapi.live.publish_many"), ("said", "mobileapi.live.publish"),
                             ("silent", "mobileapi.fcm.send_silent")):
            p = mock.patch(target, return_value=True)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        self.pia = self.person("Agent Pia", agent=True)
        for a in (self.asha, self.agent, self.pia):
            self.phone(a)
        self.boss = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456")
        self.portal = Client()
        self.portal.force_login(self.boss)

    def phone(self, account, version="16", **kw):
        n = AppDevice.objects.count() + 1
        return AppDevice.objects.create(device_id=f"d{n}", fcm_token=f"tok-{account.email}-{n}", account=account, app_version=version, **kw)

    def web(self, url, body=None):
        if body is None:
            return self.portal.get("/mobile/" + url)
        return self.portal.post("/mobile/" + url, json.dumps(body), content_type="application/json")

    def ring(self, video=False):
        r = self.post(self.asha, "chat/call", {"video": video, "client": "p1"})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["call"]

    def ring_them(self, who=None, client="s1", video=False):
        r = self.post(who or self.agent, f"chat/inbox/{self.asha.id}/call", {"video": video, "client": client})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["call"]

    def act(self, who, token, action, client):
        return self.post(who, f"chat/calls/{token}/{action}", {"client": client})

    def signals(self, room):
        """What [room] heard about calls: [(state, mine)]."""
        many = [(r, d) for c in self.told.call_args_list for r, d in c.args[0]]
        one = [(c.args[0], c.args[1]) for c in self.said.call_args_list]
        return [(d["call"]["state"], d["call"]["mine"]) for r, d in many + one if r == room and d["kind"] == "call"]

    def rung(self, state="ringing"):
        """The accounts whose phones got a push saying [state]."""
        tokens = [t for c in self.silent.call_args_list if c.args[1]["state"] == state for t in c.args[0]]
        return sorted(AppDevice.objects.filter(fcm_token__in=tokens).values_list("account__name", flat=True))

    def line(self):
        return AppChatMessage.objects.filter(account=self.asha).order_by("-id").first()


class CallingSupportTests(SupportCallCase):
    def test_it_rings_every_agent_and_the_portal(self):
        c = self.ring(video=True)
        self.assertEqual((c["peer"]["name"], c["mine"], c["support"], c["by"]), ("SyncUp Support", True, True, ""))
        self.assertEqual(self.rung(), ["Agent Pia", "Support Sam"])
        self.assertEqual(self.signals("agents"), [("ringing", False)])
        self.assertEqual(self.signals(f"acct:{self.asha.id}"), [("ringing", True)])
        push = self.silent.call_args.args[1]
        self.assertEqual((push["type"], push["support"], push["call"]), ("talk_call", "1", c["id"]))
        self.assertNotIn("Asha", json.dumps(push))  # no name goes through Firebase
        for d in (self.get(self.agent, "chat/calls/now").json(), self.web("chat/calls/now").json()):
            self.assertEqual((d["call"]["id"], d["call"]["peer"]["name"], d["call"]["mine"]), (c["id"], "Asha", False))

    def test_the_first_to_answer_has_it(self):
        c = self.ring()
        self.silent.reset_mock()
        r = self.web(f"chat/calls/{c['id']}/answer", {"client": "w1"})
        self.assertEqual((r.status_code, r.json()["call"]["by"]), (200, "boss"))
        self.assertEqual(self.rung("answered"), ["Agent Pia", "Support Sam"])  # their phones stop
        late = self.act(self.agent, c["id"], "answer", "s1")
        self.assertEqual((late.status_code, late.json()["error"]), (409, "Answered by boss."))
        # Only the device that has the call can end it.
        self.act(self.agent, c["id"], "end", "s1")
        self.assertEqual(SupportCall.objects.get().state, "answered")
        SupportCall.objects.update(answered_at=timezone.now() - timedelta(seconds=192))
        self.web(f"chat/calls/{c['id']}/end", {"client": "w1"})
        self.assertEqual(self.line().body, "📞 Voice call · 3:12")
        self.assertEqual((self.line().sender, self.line().read_by_admin), ("user", True))
        self.push.assert_not_called()

    def test_the_person_never_sees_which_agent_it_is(self):
        c = self.ring()
        self.act(self.agent, c["id"], "answer", "s1")
        seen = self.get(self.asha, f"chat/calls/{c['id']}").json()["call"]
        self.assertEqual(seen["state"], "answered")
        self.assertNotIn("Sam", json.dumps(seen))

    def test_one_agent_declining_leaves_it_ringing_for_the_others(self):
        c = self.ring()
        self.silent.reset_mock()
        self.act(self.agent, c["id"], "decline", "s1")
        self.assertEqual(SupportCall.objects.get().state, "ringing")
        self.assertEqual(self.rung("declined"), ["Support Sam"])           # only their own phones stop
        self.assertEqual(self.signals(f"acct:{self.agent.id}"), [("declined", False)])
        self.assertEqual(self.signals(f"acct:{self.asha.id}"), [("ringing", True)])
        self.assertIsNone(self.get(self.agent, "chat/calls/now").json()["call"])
        self.assertIsNotNone(self.get(self.pia, "chat/calls/now").json()["call"])
        self.act(self.agent, c["id"], "decline", "s1")                      # saying it twice counts once
        self.assertEqual(SupportCall.objects.get().state, "ringing")
        self.act(self.pia, c["id"], "decline", "s2")
        self.assertEqual((SupportCall.objects.get().state, self.line().body), ("declined", "📞 Voice call · Declined"))

    def test_with_one_agent_any_decline_tells_the_person(self):
        AppAccount.objects.filter(pk=self.pia.pk).delete()
        c = self.ring()
        self.web(f"chat/calls/{c['id']}/decline", {"client": "w1"})
        self.assertEqual(SupportCall.objects.get().state, "declined")

    def test_nobody_answered(self):
        c = self.ring()
        self.act(self.asha, c["id"], "missed", "p1")
        m = self.line()
        self.assertEqual((m.body, m.sender, m.read_by_admin, m.read_by_user), ("📞 Voice call · No answer", "user", False, True))
        self.assertEqual(self.push.call_args.args[1:3], ("New message from Asha", "📞 Voice call · No answer"))

    def test_five_unanswered_calls_are_enough(self):
        for _ in range(support_calls.UNANSWERED_PER_10_MIN):
            c = self.ring()
            self.act(self.asha, c["id"], "missed", "p1")
        r = self.post(self.asha, "chat/call", {"client": "p1"})
        self.assertEqual(r.status_code, 429)
        self.assertIn("Leave a message", r.json()["error"])

    def test_ringing_again_replaces_my_own_old_ring(self):
        self.ring()
        self.ring()
        self.assertEqual(sorted(SupportCall.objects.values_list("state", flat=True)), ["cancelled", "ringing"])


class SupportCallingTests(SupportCallCase):
    def test_an_agent_calls_a_person_who_isnt_in_talk(self):
        self.assertFalse(TalkWebLink.objects.exists())
        c = self.ring_them(video=True)
        self.assertEqual((c["peer"]["name"], c["mine"], c["by"]), ("Asha", True, "Support Sam"))
        self.assertEqual(self.rung(), ["Asha"])
        self.assertEqual(self.signals("agents"), [("ringing", True)])  # no other agent's phone rings
        self.assertEqual(self.signals(f"acct:{self.asha.id}"), [("ringing", False)])
        now = self.get(self.asha, "chat/calls/now").json()["call"]
        self.assertEqual((now["id"], now["peer"]["code"], now["by"]), (c["id"], "support", ""))
        self.assertEqual(self.act(self.asha, c["id"], "answer", "p1").status_code, 200)
        self.act(self.asha, c["id"], "end", "p1")
        m = self.line()
        self.assertEqual((m.body, m.sender, m.author, m.read_by_user), ("🎥 Video call · 0:00", "admin", self.agent, True))

    def test_the_portal_calls_anyone_even_a_support_agent(self):
        r = self.web(f"chat/inbox/{self.pia.id}/call", {"client": "w1"})
        c = r.json()["call"]
        self.assertEqual((r.status_code, self.rung()), (200, ["Agent Pia"]))
        # The agent is the person here: their answer is the person's, not support's.
        d = self.act(self.pia, c["id"], "answer", "a1").json()["call"]
        self.assertEqual((d["peer"]["name"], d["state"], d["mine"]), ("SyncUp Support", "answered", False))

    def test_missed_by_the_person(self):
        c = self.ring_them()
        self.act(self.agent, c["id"], "missed", "s1")
        m = self.line()
        self.assertEqual((m.body, m.sender, m.read_by_user, m.read_by_admin), ("📞 Voice call · No answer", "admin", False, True))
        self.assertEqual(self.push.call_args.args[1:3], ("New message from Admin", "📞 Voice call · No answer"))
        self.assertEqual(self.get(self.asha, "chat/unread").json()["count"], 1)

    def test_talk_in_their_browser_rings_and_answers(self):
        user = PesuUser.objects.filter(account=self.asha).first() or PesuUser.objects.create(code="ABCD2345", account=self.asha)
        PesuUser.objects.filter(pk=user.pk).update(adult_at=timezone.now())
        TalkWebLink.objects.create(user=user, state="linked", token_hash=hash_token("web-1"), code="AAAA2222",
                                   code_expires_at=timezone.now(), linked_at=timezone.now(), last_used_at=timezone.now())
        c = self.ring_them()
        self.assertEqual(self.signals(f"pesu:{user.code}"), [("ringing", False)])
        r = self.client.post(f"/app/v1/chat/calls/{c['id']}/answer", '{"client": "b1"}', content_type="application/json",
                             HTTP_X_TALK_WEB="web-1")
        self.assertEqual((r.status_code, SupportCall.objects.get().state), (200, "answered"))

    def test_an_agents_own_browser_never_acts_for_support(self):
        user = PesuUser.objects.filter(account=self.agent).first() or PesuUser.objects.create(code="ABCD2346", account=self.agent)
        TalkWebLink.objects.create(user=user, state="linked", token_hash=hash_token("web-2"), code="AAAA2223",
                                   code_expires_at=timezone.now(), linked_at=timezone.now(), last_used_at=timezone.now())
        c = self.ring()
        r = self.client.post(f"/app/v1/chat/calls/{c['id']}/answer", '{"client": "b1"}', content_type="application/json",
                             HTTP_X_TALK_WEB="web-2")
        self.assertEqual((r.status_code, SupportCall.objects.get().state), (404, "ringing"))

    def test_who_can_be_called(self):
        def button():
            return self.get(self.agent, f"chat/inbox/{self.asha.id}").json()["calls"]
        self.assertTrue(button()["ok"])
        AppDevice.objects.filter(account=self.asha).update(app_version="15")
        self.assertIn("older version", button()["why"])
        self.assertIn("older version", self.web(f"chat/inbox/{self.asha.id}/call", {"client": "w1"}).json()["error"])
        self.assertEqual(self.silent.call_count, 0)
        AppDevice.objects.filter(account=self.asha).update(app_version="16.1", is_tv=True)
        self.assertIn("aren't signed in", button()["why"])
        AppDevice.objects.filter(account=self.asha).update(is_tv=False)
        self.assertTrue(button()["ok"])

    def test_two_agents_dont_call_the_same_person(self):
        self.ring_them()
        r = self.post(self.pia, f"chat/inbox/{self.asha.id}/call", {"client": "s2"})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "Support Sam is calling them right now."))
        # …and a colleague can't stop the ring.
        c = SupportCall.objects.get()
        self.act(self.pia, c.token, "cancel", "s2")
        c.refresh_from_db()
        self.assertEqual(c.state, "ringing")

    def test_a_person_on_another_call_is_busy(self):
        with mock.patch("mobileapi.support_calls.on_a_call", return_value=True):
            self.assertEqual(self.ring_them()["state"], "busy")
        self.assertEqual((self.line().body, self.line().read_by_user), ("📞 Voice call · Busy", False))
        self.assertEqual(self.rung(), [])

    def test_calling_each_other_at_once_connects(self):
        mine = self.ring()
        d = self.ring_them()
        self.assertEqual((d["id"], d["state"], d["mine"]), (mine["id"], "answered", False))


class SwitchTests(SupportCallCase):
    def choose(self, value):
        cfg = AppConfig.load()
        cfg.support_calls = value
        cfg.save()

    def buttons(self):
        return (self.get(self.asha, "chat/thread").json()["calls"], self.get(self.agent, f"chat/inbox/{self.asha.id}").json()["calls"])

    def test_only_support_can_call(self):
        self.choose("support")
        person, agent = self.buttons()
        self.assertEqual((person, agent["ok"]), (None, True))
        self.assertEqual(self.post(self.asha, "chat/call", {"client": "p1"}).status_code, 403)
        self.ring_them()

    def test_off(self):
        self.choose("off")
        self.assertEqual(self.buttons(), (None, None))
        self.assertEqual(self.post(self.agent, f"chat/inbox/{self.asha.id}/call", {"client": "s1"}).status_code, 403)
        self.assertIsNone(self.web(f"chats/{self.asha.id}/messages.json").json()["calls"])

    def test_without_syncup_live_there_are_no_buttons(self):
        with override_settings(LIVE_URL="", LIVE_SECRET=""):
            self.assertEqual(self.buttons(), (None, None))

    def test_the_settings_page_has_the_choice(self):
        page = self.portal.get("/mobile/config").content.decode()
        self.assertIn('name="support_calls"', page)
        self.assertIn("Only support can call", page)


class AccessTests(SupportCallCase):
    def test_strangers_and_people_cant_use_supports_side(self):
        bob = self.person("Bob")
        c = self.ring()
        self.assertEqual(self.get(bob, f"chat/calls/{c['id']}").status_code, 404)
        self.assertEqual(self.act(bob, c["id"], "answer", "x").status_code, 404)
        self.assertEqual(self.post(bob, f"chat/inbox/{self.asha.id}/call", {}).status_code, 403)
        self.assertEqual(self.act(self.asha, c["id"], "answer", "p2").status_code, 400)  # their own call
        for url in ("chat/calls/now", f"chat/calls/{c['id']}", "call?to=1"):
            self.assertNotEqual(self.client.get("/mobile/" + url).status_code, 200)
        self.assertNotEqual(self.client.post(f"/mobile/chat/inbox/{self.asha.id}/call", "{}", content_type="application/json").status_code, 200)
        self.assertEqual(SupportCall.objects.count(), 1)

    def test_the_calls_window(self):
        page = self.portal.get(f"/mobile/call?to={self.asha.id}&video=1").content.decode()
        self.assertIn('"name": "Asha"', page)
        self.assertEqual(self.portal.get("/mobile/call?to=99999").status_code, 404)


class LeftOpenTests(SupportCallCase):
    def test_a_ring_nobody_stopped_and_a_call_nobody_reports(self):
        self.ring()
        SupportCall.objects.update(created_at=timezone.now() - timedelta(seconds=90))
        self.assertEqual(support_calls.settle(), 1)
        self.assertEqual(self.line().body, "📞 Voice call · No answer")
        c = self.ring_them()
        self.act(self.asha, c["id"], "answer", "p1")
        start = timezone.now() - timedelta(minutes=10)
        SupportCall.objects.filter(token=c["id"]).update(answered_at=start, beat_at=start + timedelta(minutes=5))
        support_calls.settle()
        self.assertEqual(self.line().body, "📞 Voice call · 5:00")  # until the last time anyone reported it
        self.assertEqual(support_calls.settle(), 0)

    def test_old_rows_go_and_the_line_stays(self):
        c = self.ring()
        self.act(self.asha, c["id"], "cancel", "p1")
        SupportCall.objects.update(created_at=timezone.now() - timedelta(days=8))
        self.assertEqual(support_calls.cleanup()["support_calls"], 1)
        self.assertIsNotNone(self.line())

    def test_an_answered_call_doesnt_hide_older_unread_messages(self):
        self.say(self.asha, "user", "are you there?")
        c = self.ring()
        self.act(self.agent, c["id"], "answer", "s1")
        self.act(self.agent, c["id"], "end", "s1")
        self.assertFalse(self.line().read_by_admin)
