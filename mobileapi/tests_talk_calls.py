"""Talk calls (talk_calls.py; user, 1 Jan 2027): who may ring whom, ringing and answering on several devices, the line
left in the chat, missed calls, calls left open by a phone that went away, and the web's ticket. No push or relay
leaves the machine. Run: python manage.py test mobileapi.tests_talk_calls"""
import base64
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from . import talk_calls
from .models import AppConfig, AppDevice, PeopleConnection, PesuBlock, PesuChat, PesuMessage, PesuUser, SupportCall, TalkCall, TalkWebLink
from .tests_pesu import PesuCase

LIVE = {"LIVE_URL": "wss://live.example.workers.dev/live", "LIVE_SECRET": "test-live-secret"}


@override_settings(**LIVE)
class CallCase(PesuCase):
    def setUp(self):
        super().setUp()
        p = mock.patch("mobileapi.live.publish_many", return_value=True)
        self.told = p.start()
        self.addCleanup(p.stop)
        q = mock.patch("mobileapi.live.publish", return_value=True)
        q.start()
        self.addCleanup(q.stop)
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, self.acc_b = self.signed_in("Bala")
        AppDevice.objects.update(app_version="16")  # calls came with SyncUp 16
        self.chat = self.start_chat(self.ha, self.b).json()["chat"]["id"]
        self.call("post", f"pesu/chats/{self.chat}/send", {"text": "hello"}, self.hb)
        self.push.reset_mock()
        self.told.reset_mock()

    def ring(self, h=None, video=False, relay=True, client="a1"):
        return self.call("post", f"pesu/chats/{self.chat}/call", {"video": video, "relay": relay, "client": client}, h or self.ha)

    def act(self, token, action, h, client):
        return self.call("post", f"pesu/calls/{token}/{action}", {"client": client}, h)

    def call_signals(self, user):
        """The call states told to [user]'s open devices, in order."""
        return [data["call"]["state"] for c in self.told.call_args_list for room, data in c.args[0]
                if room == f"pesu:{user.code}" and data["kind"] == "call"]

    def call_pushes(self):
        return [c.args[1] for c in self.push.call_args_list if c.args[1]["type"] == "talk_call"]

    def last(self):
        return PesuMessage.objects.filter(chat_id=self.chat).order_by("-id").first()

    def unread(self, h):
        return self.call("get", "pesu/chats", None, h).json()["chats"][0]["unread"]

    def connect_people(self):
        PeopleConnection.objects.create(a=self.acc_a, b=self.acc_b, state="open")


class WhoMayRingTests(CallCase):
    def why(self, h=None, **kw):
        r = self.ring(h, **kw)
        self.assertNotEqual(r.status_code, 200)
        return r.json()["error"]

    def button(self, h):
        return self.call("get", f"pesu/chats/{self.chat}", None, h).json()["chat"]["call"]

    def test_someone_who_never_wrote_back_cant_be_rung(self):
        hc, c, _ = self.signed_in("Chitra")
        AppDevice.objects.update(app_version="16")
        chat = self.start_chat(hc, self.b).json()["chat"]["id"]
        r = self.call("post", f"pesu/chats/{chat}/call", {"relay": True}, hc)
        self.assertEqual(r.status_code, 403)
        self.assertIn("write back", r.json()["error"])
        # The other way round is fine: Chitra started that chat.
        self.assertEqual(self.call("post", f"pesu/chats/{chat}/call", {"relay": True}, self.hb).status_code, 200)
        # …and a call says "you may call me" as much as a message does.
        self.assertTrue(PesuChat.objects.get(pk=chat).b_wrote)

    def test_a_phone_with_an_older_syncup_is_never_rung(self):
        """SyncUp 15 shows an empty notification for a push it doesn't know."""
        AppDevice.objects.filter(account=self.acc_b).update(app_version="15")
        self.assertIn("older version", self.why())
        self.assertIn("older version", self.button(self.ha)["why"])
        self.assertEqual(self.call_pushes(), [])
        # Talk in their browser can ring, so they can be called; still nothing goes to the old phone.
        TalkWebLink.objects.create(user=self.b, state="linked", token_hash="x" * 64, code="AAAA2222", code_expires_at=timezone.now())
        self.assertEqual(self.ring().status_code, 200)
        self.assertEqual([c.args[0] for c in self.push.call_args_list if c.args[1]["type"] == "talk_call" and c.args[0]], [])

    def test_talking_to_support_is_busy(self):
        SupportCall.objects.create(token="s1", account=self.acc_b, from_support=True, state="answered", answered_at=timezone.now(),
                                   beat_at=timezone.now())
        self.assertEqual(self.ring().json()["call"]["state"], "busy")

    def test_a_reply_counts_even_after_old_messages_are_cleared(self):
        PesuMessage.objects.filter(chat_id=self.chat).delete()
        self.assertEqual(self.ring().status_code, 200)

    def test_a_chat_from_before_calls_looks_at_its_messages(self):
        PesuChat.objects.filter(pk=self.chat).update(b_wrote=False)
        self.assertTrue(self.button(self.ha)["ok"])
        self.assertTrue(PesuChat.objects.get(pk=self.chat).b_wrote)

    def test_a_request_must_be_accepted_first(self):
        PesuUser.objects.filter(pk=self.b.pk).update(requests_first=True)
        hc, _, _ = self.signed_in("Chitra")
        chat = self.start_chat(hc, self.b).json()["chat"]["id"]
        url = f"pesu/chats/{chat}/call"
        self.assertIn("accept", self.call("post", url, {"relay": True}, hc).json()["error"])
        self.call("post", f"pesu/chats/{chat}/accept", {}, self.hb)
        self.assertEqual(self.call("post", url, {"relay": True}, hc).status_code, 200)

    def test_blocks_and_their_own_setting(self):
        PesuBlock.objects.create(by=self.a, who=self.b)
        self.assertIn("Unblock", self.why())
        PesuBlock.objects.all().delete()
        PesuBlock.objects.create(by=self.b, who=self.a)
        self.assertIn("aren't taking calls", self.why())
        PesuBlock.objects.all().delete()
        for v, words in (("off", "aren't taking calls"), ("people", "People connections")):
            r = self.call("post", "pesu/me", {"calls_from": v}, self.hb)
            self.assertEqual(r.json()["me"]["calls_from"], v)
            self.assertIn(words, self.why())
            self.assertIn(words, self.button(self.ha)["why"])
        self.connect_people()
        self.assertEqual(self.ring().status_code, 200)
        self.call("post", "pesu/me", {"calls_from": "nonsense"}, self.hb)
        self.assertEqual(PesuUser.objects.get(pk=self.b.pk).calls_from, "people")

    def test_the_admin_switch(self):
        cfg = AppConfig.load()
        self.assertTrue(self.call("get", "pesu/me", None, self.ha).json()["me"]["calls"])
        cfg.talk_calls_enabled = False
        cfg.save()
        self.assertFalse(self.call("get", "pesu/me", None, self.ha).json()["me"]["calls"])
        self.assertIn("switched off", self.why())

    def test_only_people_connections_connect_directly_others_need_the_relay(self):
        self.assertIn("call relay", self.why(relay=False))
        call = self.ring().json()["call"]
        self.assertFalse(call["direct"])
        self.act(call["id"], "cancel", self.ha, "a1")
        self.connect_people()
        self.assertTrue(self.button(self.ha)["direct"])
        self.assertTrue(self.ring(relay=False).json()["call"]["direct"])

    def test_not_my_chat_not_my_call(self):
        hc, _, _ = self.signed_in("Chitra")
        self.assertEqual(self.call("post", f"pesu/chats/{self.chat}/call", {"relay": True}, hc).status_code, 404)
        token = self.ring().json()["call"]["id"]
        self.assertEqual(self.call("get", f"pesu/calls/{token}", None, hc).status_code, 404)
        self.assertEqual(self.act(token, "answer", hc, "c").status_code, 404)

    def test_ringing_someone_again_and_again_stops(self):
        for _ in range(talk_calls.UNANSWERED_PER_10_MIN):
            r = self.ring()
            self.assertEqual(r.status_code, 200)
            self.act(r.json()["call"]["id"], "missed", self.ha, "a1")
        self.assertIn("aren't answering", self.why())


class CallTests(CallCase):
    def test_ring_answer_talk_end(self):
        r = self.ring(video=True)
        call = r.json()["call"]
        self.assertEqual((call["state"], call["mine"], call["video"], call["peer"]["name"]), ("ringing", True, True, "Bala"))
        self.assertEqual(call["room"], f"room:call-{call['id']}")
        self.assertEqual(self.call_signals(self.b), ["ringing"])
        (p,) = self.call_pushes()
        self.assertEqual((p["call"], p["state"]), (call["id"], "ringing"))
        self.assertNotIn("Asha", json.dumps(p))  # no name goes through Firebase
        self.assertEqual(self.push.call_args.kwargs["ttl"], 45)
        # The phone woken by the push asks who it is.
        seen = self.call("get", f"pesu/calls/{call['id']}", None, self.hb).json()["call"]
        self.assertEqual((seen["peer"]["name"], seen["mine"], seen["caller_client"]), ("Asha", False, "a1"))
        r = self.act(call["id"], "answer", self.hb, "b1")
        self.assertEqual((r.status_code, r.json()["call"]["callee_client"]), (200, "b1"))
        TalkCall.objects.update(answered_at=timezone.now() - timedelta(seconds=192))
        r = self.act(call["id"], "end", self.ha, "a1")
        self.assertEqual(r.json()["call"]["state"], "ended")
        self.assertEqual(self.call_signals(self.b), ["ringing", "answered", "ended"])
        self.assertEqual(self.last().text, "🎥 Video call · 3:12")
        self.assertEqual(self.last().sender, self.a)
        self.assertEqual((self.unread(self.ha), self.unread(self.hb)), (0, 0))
        # Ending it again changes nothing.
        self.act(call["id"], "end", self.hb, "b1")
        self.assertEqual(PesuMessage.objects.filter(chat_id=self.chat, text__startswith="🎥").count(), 1)

    def test_the_first_device_to_answer_has_it(self):
        token = self.ring().json()["call"]["id"]
        self.assertEqual(self.act(token, "answer", self.hb, "phone").status_code, 200)
        self.assertEqual(self.act(token, "answer", self.hb, "phone").status_code, 200)  # asked twice: still mine
        r = self.act(token, "answer", self.hb, "web")
        self.assertEqual((r.status_code, r.json()["error"]), (409, "Answered on another device."))
        # The device that only rang can't hang it up.
        self.assertEqual(self.act(token, "decline", self.hb, "web").json()["call"]["state"], "answered")
        self.assertEqual(self.act(token, "end", self.hb, "web").json()["call"]["state"], "answered")
        self.assertEqual(self.act(token, "end", self.hb, "phone").json()["call"]["state"], "ended")

    def test_my_own_call_cant_be_answered_by_me(self):
        token = self.ring().json()["call"]["id"]
        self.assertEqual(self.act(token, "answer", self.ha, "a2").status_code, 400)

    def test_declined(self):
        token = self.ring().json()["call"]["id"]
        self.assertEqual(self.act(token, "decline", self.hb, "b1").json()["call"]["state"], "declined")
        self.assertEqual(self.last().text, "📞 Voice call · Declined")
        self.assertEqual(self.unread(self.hb), 0)
        self.assertEqual(self.act(token, "answer", self.hb, "b1").status_code, 410)

    def test_missed_and_cancelled_stay_unread_and_tell_their_phone(self):
        for action, state in (("missed", "missed"), ("cancel", "cancelled")):
            self.push.reset_mock()
            token = self.ring().json()["call"]["id"]
            self.assertEqual(self.act(token, action, self.ha, "a1").json()["call"]["state"], state)
            self.assertEqual(self.last().text, "📞 Voice call · No answer")
            self.assertEqual([p["state"] for p in self.call_pushes()], ["ringing", state])  # stops ringing at once
            self.assertIn({"type": "pesu", "chat": str(self.chat), "what": "message"},
                          [c.args[1] for c in self.push.call_args_list])
        self.assertEqual(self.unread(self.hb), 2)
        self.assertEqual(self.unread(self.ha), 0)

    def test_an_answered_call_doesnt_mark_older_messages_read(self):
        self.call("post", f"pesu/chats/{self.chat}/send", {"text": "did you see this?"}, self.ha)
        token = self.ring().json()["call"]["id"]
        self.act(token, "answer", self.hb, "b1")
        self.act(token, "end", self.hb, "b1")
        self.assertEqual(self.unread(self.hb), 2)

    def test_busy(self):
        self.act(self.ring().json()["call"]["id"], "answer", self.hb, "b1")
        hc, _, _ = self.signed_in("Chitra")
        chat = self.start_chat(hc, self.b).json()["chat"]["id"]
        self.call("post", f"pesu/chats/{chat}/send", {"text": "hi"}, self.hb)
        self.push.reset_mock()
        r = self.call("post", f"pesu/chats/{chat}/call", {"relay": True}, hc)
        self.assertEqual(r.json()["call"]["state"], "busy")
        self.assertEqual(self.call_pushes(), [])  # the phone in a call doesn't ring
        self.assertEqual(PesuMessage.objects.filter(chat_id=chat).order_by("-id").first().text, "📞 Voice call · Busy")

    def test_ringing_again_after_a_phone_died_mid_call(self):
        one = self.ring().json()["call"]["id"]
        self.act(one, "answer", self.hb, "b1")
        r = self.ring(client="a2")
        self.assertEqual(r.json()["call"]["state"], "ringing")
        self.assertEqual(TalkCall.objects.get(token=one).state, "ended")

    def test_both_ring_each_other_at_once(self):
        token = self.ring().json()["call"]["id"]
        r = self.ring(self.hb, client="b1")
        self.assertEqual((r.json()["call"]["id"], r.json()["call"]["state"], r.json()["call"]["mine"]), (token, "answered", False))

    def test_ringing_again_replaces_my_ring(self):
        one = self.ring().json()["call"]["id"]
        two = self.ring().json()["call"]["id"]
        self.assertEqual(TalkCall.objects.get(token=one).state, "cancelled")
        self.assertEqual(self.call("get", "pesu/calls/now", None, self.hb).json()["call"]["id"], two)

    def test_an_app_that_opens_while_it_rings(self):
        self.assertIsNone(self.call("get", "pesu/calls/now", None, self.hb).json()["call"])
        token = self.ring().json()["call"]["id"]
        self.assertEqual(self.call("get", "pesu/calls/now", None, self.hb).json()["call"]["id"], token)
        self.assertIsNone(self.call("get", "pesu/calls/now", None, self.ha).json()["call"])
        TalkCall.objects.update(created_at=timezone.now() - timedelta(seconds=50))
        self.assertIsNone(self.call("get", "pesu/calls/now", None, self.hb).json()["call"])

    def test_a_locked_chat_rings_without_saying_who(self):
        PesuChat.objects.filter(pk=self.chat).update(b_locked=True)
        self.ring()
        data = [d for c in self.told.call_args_list for room, d in c.args[0] if room == f"pesu:{self.b.code}"][0]
        self.assertTrue(data["call"]["locked"])

    def test_calls_left_open_are_closed(self):
        self.ring()
        TalkCall.objects.update(created_at=timezone.now() - timedelta(seconds=70))
        talk_calls.settle()
        self.assertEqual(TalkCall.objects.get().state, "missed")
        self.assertEqual(self.last().text, "📞 Voice call · No answer")
        token = self.ring().json()["call"]["id"]
        self.act(token, "answer", self.hb, "b1")
        now = timezone.now()
        TalkCall.objects.filter(token=token).update(answered_at=now - timedelta(seconds=600), beat_at=now - timedelta(seconds=300))
        talk_calls.cleanup()
        self.assertEqual(self.last().text, "📞 Voice call · 5:00")
        # A call that still reports goes on.
        token = self.ring().json()["call"]["id"]
        self.act(token, "answer", self.hb, "b1")
        TalkCall.objects.filter(token=token).update(beat_at=now - timedelta(seconds=300))
        self.act(token, "beat", self.ha, "a1")
        self.assertEqual(talk_calls.settle(), 0)

    def test_old_rows_go(self):
        self.act(self.ring().json()["call"]["id"], "cancel", self.ha, "a1")
        TalkCall.objects.update(created_at=timezone.now() - timedelta(days=8))
        self.assertEqual(talk_calls.cleanup()["talk_calls"], 1)

    def test_spoken_lengths(self):
        self.assertEqual([talk_calls.spoken(s) for s in (0, 7, 65, 3723)], ["0:00", "0:07", "1:05", "1:02:03"])


class WebCallTests(CallCase):
    def test_a_linked_browser_may_use_call_rooms_only(self):
        p = self.client.post("/talk/api/pair", "{}", content_type="application/json").json()
        link = self.call("post", "pesu/web/find", {"code": p["code"]}, self.ha).json()["link"]["id"]
        self.call("post", f"pesu/web/{link}/answer", {"approve": True}, self.ha)
        web = {"HTTP_X_TALK_WEB": p["token"]}
        t = self.call("get", "live/ticket", None, web).json()["ticket"].split(".")[0]
        claims = json.loads(base64.urlsafe_b64decode(t + "=" * (-len(t) % 4)))
        self.assertEqual(claims["join"], ["room:call-*"])
        self.assertIn("room:call-*", claims["pub"])
        self.assertEqual(self.ring(web).status_code, 200)
