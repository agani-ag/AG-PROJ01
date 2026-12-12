"""Locked chats (talk_lock.py): Talk's own PIN, locking a chat, notices without names or words, the browser,
search, and "Forgot PIN" unlocking everything. Run: python manage.py test mobileapi.tests_talk_lock"""
from unittest import mock

from django.core.cache import cache

from .models import PesuChat
from .tests_pesu import PesuCase


class LockTests(PesuCase):
    def setUp(self):
        super().setUp()
        lv = mock.patch("mobileapi.pesu.live.publish_many", return_value=True)
        self.live = lv.start()
        self.addCleanup(lv.stop)
        self.ha, self.a, _ = self.signed_in("Asha")
        self.hb, self.b, _ = self.signed_in("Bala")
        self.chat_id = self.start_chat(self.ha, self.b, "hi").json()["chat"]["id"]

    def lock(self, h, on=True):
        return self.call("post", f"pesu/chats/{self.chat_id}/lock", {"locked": on}, h)

    def test_a_pin_first_then_lock_and_the_list_says_locked(self):
        r = self.lock(self.hb)
        self.assertEqual((r.status_code, r.json().get("no_pin")), (400, True))
        self.assertEqual(self.call("post", "pesu/lock/pin", {"pin": "12a4"}, self.hb).status_code, 400)
        # Always exactly 4 numbers, like SyncUp's own PIN.
        self.assertEqual(self.call("post", "pesu/lock/pin", {"pin": "123"}, self.hb).status_code, 400)
        self.assertEqual(self.call("post", "pesu/lock/pin", {"pin": "12345"}, self.hb).status_code, 400)
        r = self.call("post", "pesu/lock/pin", {"pin": "2468"}, self.hb)
        self.assertEqual((r.status_code, r.json()["me"]["lock_pin"]), (200, True))
        self.assertEqual(self.lock(self.hb).status_code, 200)
        mine = self.call("get", "pesu/chats", headers=self.hb).json()["chats"]
        self.assertEqual([c["locked"] for c in mine], [True])
        theirs = self.call("get", "pesu/chats", headers=self.ha).json()["chats"]
        self.assertEqual([c["locked"] for c in theirs], [False])  # only my side

    def test_notice_for_a_locked_chat_says_locked(self):
        self.call("post", "pesu/lock/pin", {"pin": "2468"}, self.hb)
        self.lock(self.hb)
        self.push.reset_mock()
        self.call("post", f"pesu/chats/{self.chat_id}/send", {"text": "secret words"}, self.ha)
        tokens, data = self.push.call_args.args
        self.assertEqual(data.get("locked"), "1")
        self.assertNotIn("secret", str(data))
        sent = [d for room, d in self.live.call_args.args[0] if room == f"pesu:{self.b.code}"]
        self.assertTrue(sent and sent[0]["locked"])

    def test_check_change_and_too_many_tries(self):
        cache.clear()
        self.call("post", "pesu/lock/pin", {"pin": "2468"}, self.hb)
        self.assertEqual(self.call("post", "pesu/lock/check", {"pin": "2468"}, self.hb).status_code, 200)
        self.assertEqual(self.call("post", "pesu/lock/pin", {"pin": "1357", "old_pin": "0000"}, self.hb).status_code, 403)
        self.assertEqual(self.call("post", "pesu/lock/pin", {"pin": "1357", "old_pin": "2468"}, self.hb).status_code, 200)
        for _ in range(4):
            self.assertEqual(self.call("post", "pesu/lock/check", {"pin": "0000"}, self.hb).status_code, 403)
        self.assertEqual(self.call("post", "pesu/lock/check", {"pin": "1357"}, self.hb).status_code, 200)  # right: the count starts again
        for _ in range(5):
            self.call("post", "pesu/lock/check", {"pin": "0000"}, self.hb)
        self.assertEqual(self.call("post", "pesu/lock/check", {"pin": "1357"}, self.hb).status_code, 429)

    def test_search_leaves_locked_chats_out_unless_asked(self):
        self.call("post", "pesu/lock/pin", {"pin": "2468"}, self.hb)
        self.lock(self.hb)
        self.call("post", f"pesu/chats/{self.chat_id}/send", {"text": "mango"}, self.ha)
        self.assertEqual(self.call("get", "pesu/search", {"q": "mango"}, self.hb).json()["messages"], [])
        self.assertEqual(len(self.call("get", "pesu/search", {"q": "mango", "locked": "1"}, self.hb).json()["messages"]), 1)

    def test_forgot_pin_unlocks_everything(self):
        self.call("post", "pesu/lock/pin", {"pin": "2468"}, self.hb)
        self.lock(self.hb)
        r = self.call("post", "pesu/lock/reset", {}, self.hb)
        self.assertEqual((r.status_code, r.json()["me"]["lock_pin"]), (200, False))
        self.assertFalse(PesuChat.objects.get(pk=self.chat_id).b_locked)
        self.assertEqual(self.call("post", "pesu/lock/check", {"pin": "2468"}, self.hb).status_code, 400)
